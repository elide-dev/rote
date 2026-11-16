"""TypeScript round 3, producer side: peer slots and dependency-swap variants.

A release R whose publish-time tree leaves a package import unresolved (an
undeclared or peer dependency P: `import ... from "@octokit/types"` with no
`@octokit/types` in R's dependencies) has facts that depend on P. The
registry produces R again with P installed, once per release of P it holds
(here: every release of P that experiment 00 produced, i.e. has a publish-time
plan and a shard). Versions of P with equal published interface class collapse
to one variant.

The same machinery builds TypeScript **pairwise tables**: R produced with one
dependency D swapped for another release D@w (D@w's root placed in D's slot,
its own publish-time dependencies added where the tree has no package).

Each variant is a complete producer profile set (00's extractor, 00's
`write_profile`, imported read-only, so the facts have 00's exact form),
written under `build/ts/produce/<R>/<variant>/`:

* `release.json`: the variant record (`peers` or `swap`: package -> release,
  status, CPU per profile);
* `<pid>.json.zst`, `<pid>.manifest.json`: as in 00's producer store.

The install tree is laid out under `build/ts/produce/trees/` by copying from
00's unpacked, integrity-verified tarball store; nothing is fetched and
nothing under experiment 00 is written. The extractor runs with the
allowlisted environment (`ts.tool_env`, HOME under build/), offline, niced by
the caller. Resumable: a variant with a `release.json` is skipped.
"""

import json
import os
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

from . import common, ts

PRODUCE = ts.OUT / "produce"
TREES = PRODUCE / "trees"
_LOCAL = threading.local()
_IDS = iter(range(10**6))
_LOCK = threading.Lock()


def _rotets():
    """00's TypeScript producer modules, imported read-only (no bytecode written)."""
    sys.dont_write_bytecode = True
    for p in (common.EXP00, common.EXP00 / "ts"):
        if str(p) not in sys.path:
            sys.path.insert(0, str(p))
    from rotets import manifest, produce, registry  # noqa: F401
    return manifest, produce, registry


def _plan():
    return json.loads((ts.ROOT / "producer" / "plan.json").read_text())


def variant_dir(rid, variant):
    return PRODUCE / ts.safe(rid) / variant


def variant_name(kind, mapping):
    """`peer-<P@v>[+...]` or `swap-<D@w>`; '/' encoded as in shard names."""
    return kind + "-" + "+".join(ts.safe(v) for _, v in sorted(mapping.items()))


# ------------------------------------------------------------------ what to produce

def _manifests(rid):
    rec_path = ts.ROOT / "producer" / "out" / ts.safe(rid) / "release.json"
    if not rec_path.is_file():
        return {}
    rec = json.loads(rec_path.read_text())
    out = {}
    for pid in rec.get("profiles") or ():
        mp = rec_path.parent / f"{pid}.manifest.json"
        if mp.is_file():
            out[pid] = json.loads(mp.read_text())
    return out


def peer_jobs(plan):
    """[(R, "peer", {P: P@v})]: one job per (release, held release of an unresolved package).

    Only single-peer variants are built; a release with several unresolved
    packages gets one variant per (package, release) and binds only where one
    package is unresolved in the consumer's program as well.
    """
    by_name = {}
    for rid in plan["releases"]:
        if (ts.ROOT / "producer" / "out" / ts.safe(rid) / "release.json").is_file():
            by_name.setdefault(ts.split_release(rid)[0], []).append(rid)
    jobs = []
    for rid in sorted(plan["releases"]):
        mans = _manifests(rid)
        if not mans:
            continue
        peers = set()
        for m in mans.values():
            for spec in m.get("unresolved_specs") or ():
                if not spec.startswith("module:"):
                    continue
                s = spec[len("module:"):]
                if s.startswith(".") or s.startswith("/") or (m.get("ambient_sites") or {}).get(spec):
                    continue  # relative, or resolved by an ambient module in the producer program
                pkg = ts._package_of(s)
                if pkg != ts.split_release(rid)[0] and pkg in by_name:
                    peers.add(pkg)
        for p in sorted(peers):
            for prid in sorted(by_name[p]):
                jobs.append((rid, "peer", {p: prid}))
    return jobs


def swap_demand(log=print):
    """[(R, "swap", {D: D@w})]: pairwise tables this corpus needs.

    Registry side, from the published shards, merge tables and client inputs
    (as JVM's pairwise tables): every (release R, dependency release D@w) for
    which a client's dependency witness fails, i.e. the consumer binds R's slot
    D to D@w, and R's facts name declarations of D whose witness does not hold
    in D@w. Only releases D@w that 00 produced (a publish-time plan) are built.
    Also returns the consumer-independent enumeration: for every produced
    release R and dependency package D its facts name, the other produced
    releases of D.
    """
    plan = _plan()
    need = {}

    class Recorder(ts.Binder):
        def witness(self, name, version, rest):
            ok = super().witness(name, version, rest)
            if not ok:
                key = (self._cur, f"{name}@{version}")
                need[key] = need.get(key, 0) + 1
            return ok

        def bind_unit(self, u):
            self._cur = f"{u['name']}@{u['version']}"
            return super().bind_unit(u)

    for f in ts.client_files():
        Recorder(common.zload(f)).bind_all()
    jobs = [(r, "swap", {ts.split_release(d)[0]: d}) for r, d in sorted(need)
            if d in plan["releases"] and r in plan["releases"]]
    by_name = {}
    for rid in plan["releases"]:
        by_name.setdefault(ts.split_release(rid)[0], set()).add(rid)
    enum = 0
    for p in ts.SHARDS.glob("*.json.zst"):
        sh = common.zload(p)
        deps = {ts.split_release(i) for pid, prof in sh["profiles"].items() if "+" not in pid
                for i in prof["bindings"]}
        for name, ver in deps:
            if name != ts.split_release(sh["release"])[0]:
                enum += len(by_name.get(name, ())) - (f"{name}@{ver}" in by_name.get(name, ()))
    log(f"ts pairwise tables: {len(jobs)} needed by this corpus "
        f"({sum(need.values())} witness failures), {enum} in the consumer-independent "
        "enumeration (release x dependency x other produced release)")
    return jobs, {"needed": len(jobs), "witness_failures": sum(need.values()),
                  "enumeration": enum}


# ------------------------------------------------------------------ one variant

def _worker():
    if not hasattr(_LOCAL, "id"):
        with _LOCK:
            _LOCAL.id = next(_IDS)
    return _LOCAL.id


def merged_plan(plan, rid, extra, nest=False):
    """R's publish-time tree plus each extra release's publish-time tree.

    R's own slots are kept. For each extra release X, X is placed at
    `node_modules/<X>`; for a swap (`nest`), every slot of R's tree holding a
    release of X's package is replaced by X. X's own dependencies are added
    where the tree has no package at that slot. A dependency that conflicts
    with R's tree is kept from R's tree for a peer; for a swap it is nested
    under X (`node_modules/X/node_modules/...`, as an installer would), except
    `@types/*` releases (a second copy would duplicate global declarations)
    and R itself.
    """
    base = plan["releases"][rid]
    pkgs = dict(base["packages"])
    notes = []
    rname = ts.split_release(rid)[0]
    for name, xrid in sorted(extra.items()):
        xp = plan["releases"][xrid]["packages"]
        root = f"node_modules/{name}"
        if nest:
            for slot in [s_ for s_, p_ in pkgs.items() if p_["name"] == name]:
                for sub in [s_ for s_ in pkgs if s_.startswith(slot + "/node_modules/")]:
                    del pkgs[sub]
                pkgs[slot] = xp[root]
        pkgs[root] = xp[root]
        for slot, pkg in sorted(xp.items()):
            if slot == root:
                continue
            if slot in pkgs and (pkgs[slot]["name"], pkgs[slot]["version"]) != \
                    (pkg["name"], pkg["version"]):
                if nest and not pkg["name"].startswith("@types/") and pkg["name"] != rname:
                    pkgs.setdefault(f"{root}/{slot}", pkg)
                    notes.append(f"nested {slot} under {root}")
                else:
                    notes.append(f"kept {slot} from {rid}'s tree")
                continue
            pkgs.setdefault(slot, pkg)
    return dict(base, packages=pkgs), notes


def layout(registry, tree, plan):
    """00's layout, with copies instead of hard links (nothing under 00 is shared)."""
    if tree.exists():
        shutil.rmtree(tree)
    tree.mkdir(parents=True)
    (tree / "package.json").write_text('{"name": "rote-producer-root", "private": true}\n')
    for slot in sorted(plan["packages"], key=lambda s: (s.count("node_modules/"), s)):
        pkg = plan["packages"][slot]
        src = registry.unpacked_dir(registry.sri_of(pkg))
        shutil.copytree(src, tree / slot, dirs_exist_ok=True)


def run_extractor(request_path, cwd):
    cmd = [ts.node_bin(), "--max-old-space-size=8192",
           str(ts.TOOLS / "extract.cjs"), str(request_path)]
    with open(request_path.with_suffix(".log"), "w") as log:
        proc = subprocess.Popen(cmd, cwd=cwd, env=ts.tool_env(), stdout=log,
                                stderr=subprocess.STDOUT)
        _, status, ru = os.wait4(proc.pid, 0)
    return os.waitstatus_to_exitcode(status), ru.ru_utime + ru.ru_stime


def produce_variant(rid, kind, mapping, plan, profiles):
    manifest, produce, registry = _rotets()
    variant = variant_name(kind, mapping)
    out = variant_dir(rid, variant)
    if (out / "release.json").is_file():
        return json.loads((out / "release.json").read_text())
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    vplan, notes = merged_plan(plan, rid, mapping, nest=(kind == "swap"))
    name = ts.split_release(rid)[0]
    root_slot = f"node_modules/{name}"
    w = _worker()
    tree, work = TREES / f"w{w}", TREES / f"w{w}-out"
    layout(registry, tree, vplan)
    pkgs = [{"path": s, "name": p["name"], "version": p["version"], "kind": "registry"}
            for s, p in sorted(vplan["packages"].items())]
    record = {"release": rid, "variant": variant, kind: mapping, "notes": notes,
              "tree_packages": len(pkgs), "profiles": {}}
    for pid, prof in profiles.items():
        if work.exists():
            shutil.rmtree(work)
        work.mkdir(parents=True)
        req = {"root": str(tree), "tools": str(ts.TOOLS), "typescript": prof["typescript"],
               "options": prof["options"], "packages": pkgs, "direct": {name: root_slot},
               "out": str(work), "only": [root_slot]}
        (work / "request.json").write_text(json.dumps(req))
        code, cpu = run_extractor(work / "request.json", PRODUCE)
        row = {"exit": code, "cpu_s": cpu}
        if code == 0:
            row.update(produce.write_profile(out, rid, pid, prof, vplan, work, root_slot))
        else:
            row["status"] = "failed"
            row["log_tail"] = (work / "request.log").read_text()[-400:]
        record["profiles"][pid] = row
    shutil.rmtree(work, ignore_errors=True)
    shutil.rmtree(tree, ignore_errors=True)
    record["status"] = "produced"
    record["cpu_s"] = sum(r["cpu_s"] for r in record["profiles"].values())
    (out / "release.json").write_text(json.dumps(record, indent=1, sort_keys=True))
    return record


def produce_all(jobs, workers, log=print):
    """Run variant jobs [(R, kind, {name: release})] at most `workers` at a time."""
    manifest, _, _ = _rotets()
    profiles = manifest.load_evaluation_v2()["producer"]["profiles"]
    plan = _plan()
    PRODUCE.mkdir(parents=True, exist_ok=True)
    done, cpu, failed = 0, 0.0, 0
    t0 = time.time()
    with ThreadPoolExecutor(max(1, min(workers, 4))) as pool:
        futs = [pool.submit(produce_variant, rid, kind, m, plan, profiles)
                for rid, kind, m in jobs]
        for fut in as_completed(futs):
            rec = fut.result()
            done += 1
            cpu += rec.get("cpu_s", 0.0)
            failed += any(r.get("exit") for r in rec["profiles"].values())
            if done % 10 == 0 or done == len(jobs):
                log(f"ts variants {done}/{len(jobs)} ({failed} with a failed profile), "
                    f"{time.time() - t0:.0f} s wall")
    return {"variants": len(jobs), "failed": failed}


def variants_of(rid):
    """[(variant record, dir)] produced for release `rid`."""
    base = PRODUCE / ts.safe(rid)
    out = []
    if base.is_dir():
        for d in sorted(base.iterdir()):
            p = d / "release.json"
            if p.is_file():
                out.append((json.loads(p.read_text()), d))
    return out


def stats():
    """Producer cost of every variant on disk: count, extractor CPU, fact bytes."""
    by_kind = {}
    for p in PRODUCE.glob("*/*/release.json"):
        rec = json.loads(p.read_text())
        kind = "peer" if "peer" in rec else "swap"
        k = by_kind.setdefault(kind, {"variants": 0, "cpu_s": 0.0, "facts_zst_bytes": 0})
        k["variants"] += 1
        for r in rec["profiles"].values():
            k["cpu_s"] += r.get("cpu_s", 0.0)
            k["facts_zst_bytes"] += r.get("facts_zst_bytes") or 0
    return by_kind
