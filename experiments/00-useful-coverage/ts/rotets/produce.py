"""Producer backfill (run stage, offline): facts for every corpus release, once
per producer profile, without seeing any consumer.

For each registry release R in the corpus closures (build/producer/plan.json):

  1. probe: R is typed if its tarball ships a declaration or TypeScript source
     file. An untyped release is recorded as refused (unsupported facet:
     `any` for every consumer) and no compiler runs;
  2. tree: the plan's install tree (policy publish-time-max-v1, canonical
     @types/node) is laid out by hard-linking the admitted, unpacked tarballs;
  3. for every producer profile (config/evaluation-v2.toml [producer.profiles])
     tools/extract.cjs builds one program whose only direct dependency is R and
     extracts R's facts (other units are loaded but not extracted);
  4. R's facts are canonicalized with every unit named by release identity
     (`name@version`) instead of a consumer key, compressed, and written with
     a manifest: the producer key (`npm-producer-v1`), R's entry resolution,
     reached files, dependency edges by identity, unresolved specifiers, the
     release identities its facts observe and the edge path to each, the
     global names its facts depend on with the sites that declare them in the
     producer program, ambient-module and augmentation sites, and R's own
     global-scope contributions (what a client needs to check applicability
     for its own program, rotets/backfill.py).

CPU per profile is the node process's own rusage (os.wait4: startup, compiler
load, planning, program, checker, R's extraction). Tree layout and Python
post-processing are timed per release with the worker thread's CPU clock.
"""

import concurrent.futures
import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from compression import zstd

from . import facts as factsmod
from . import manifest, paths, registry, toolenv

SCHEME = "npm-producer-v1"
TYPED_SUFFIXES = (".d.ts", ".d.mts", ".d.cts", ".ts", ".mts", ".cts", ".tsx")
WORKERS = int(os.environ.get("ROTE_PRODUCE_WORKERS", "4"))
_LOCAL = threading.local()
_IDS = iter(range(10**6))
_IDS_LOCK = threading.Lock()


def worker_id():
    """A tree directory per worker thread, so no two tasks share one."""
    if not hasattr(_LOCAL, "id"):
        with _IDS_LOCK:
            _LOCAL.id = next(_IDS)
    return _LOCAL.id


def rid_dir(rid):
    return paths.PRODUCED / registry.encode(rid)


def identity(pkg):
    return f"{pkg['name']}@{pkg['version']}"


def probe_typed(root):
    pj = root / "package.json"
    try:
        man = json.loads(pj.read_text())
    except (OSError, ValueError):
        man = {}
    if man.get("types") or man.get("typings"):
        return True
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d != "node_modules"]
        for f in filenames:
            if f.endswith(TYPED_SUFFIXES):
                return True
    return False


def producer_key(release, integrity, profile_id, profile, plan_packages, policy, canonical):
    """npm-producer-v1: what determines a producer's facts for one release.

    Release identity (name, version, packument integrity), the profile (compiler
    version and exact compiler options), the resolution policy and canonical
    environment names, and the resolved install tree as (slot, identity,
    integrity) rows. Every row is a deterministic function of the release, the
    policy and the registry at publish time, so equal inputs give equal keys.
    """
    rows = sorted([slot, identity(p), p.get("integrity") or p.get("shasum")]
                  for slot, p in plan_packages.items())
    material = {"scheme": SCHEME, "release": release, "integrity": integrity,
                "profile": {"id": profile_id, "typescript": profile["typescript_version"],
                            "options": profile["options"]},
                "policy": policy, "canonical_env": canonical, "tree": rows}
    return hashlib.sha256(factsmod.keys.canonical(material)).hexdigest(), material


# ------------------------------------------------------------------ fact helpers

def split_targets(joined):
    return [t for t in (joined or "").split(" & ") if t]


def all_targets(f):
    for d in f["declarations"].values():
        for _, joined in d["links"]:
            yield from split_targets(joined)
    for e in f["exports"].values():
        yield from split_targets(e["target"])
    for o in f["references"] or ():
        yield from split_targets(o["target"])


def owner_of(target):
    return target.split("|", 1)[0]


def head_of(target, global_decl=None):
    """Global-scope name a target depends on, or None.

    Lib targets, `declare global` members, declarations in script files
    (`global_decl`: {(identity, file, name)}) and unresolved names are global.
    Module-scoped declarations, locals and ambient-module members are not:
    a global declared elsewhere cannot change what they resolve to.
    """
    owner, _, rest = target.partition("|")
    if owner == "other":
        return rest.split(":", 1)[1] if rest.startswith("unresolved:") else None
    if rest.startswith("src:") or "::" not in rest:
        return None
    file, chain = rest.split("::", 1)
    explicit = chain.startswith("global.")
    if explicit:
        chain = chain[len("global."):]
    head = chain.split(".", 1)[0]
    if not head or head.startswith('"'):
        return None
    if owner == "toolchain" or explicit:
        return head
    if global_decl is not None and (owner, file, head) in global_decl:
        return head
    return None


def is_ident(owner):
    return owner not in ("toolchain", "other") and not owner.startswith("unproduced:")


def observed_and_heads(f, self_ident, global_decl=None):
    observed, heads = set(), set()
    for t in all_targets(f):
        o = owner_of(t)
        if is_ident(o) and o != self_ident:
            observed.add(o)
        h = head_of(t, global_decl)
        if h:
            heads.add(h)
    return sorted(observed), sorted(heads)


def global_declarations(view):
    return {(view["ident_of"](p), file, n) for p, u in view["rows"].items()
            for n, file in (u.get("globals") or {}).get("names", ())}


def package_of_spec(spec):
    parts = spec.split("/")
    return "/".join(parts[:2]) if spec.startswith("@") else parts[0]


def ambient_match(pattern, spec):
    if "*" not in pattern:
        return pattern == spec
    pre, _, post = pattern.partition("*")
    return spec.startswith(pre) and spec.endswith(post) and len(spec) >= len(pre) + len(post)


def program_view(ex, ident_of):
    """Identity-space view of one extractor program (producer or consumer)."""
    rows = {u["unit"]: u for u in ex["units"]}

    def norm_file(f):
        m = f and factsmod.PLACEHOLDER.match(f)
        if m:
            return ident_of(m.group(1)) + f[m.end():]
        return f

    def edges(u):
        out = [(label, t) for label, ts in u["externs"] for t in ts if t != u["unit"]]
        for e in u["entries"]:
            m = e["file"] and factsmod.PLACEHOLDER.match(e["file"])
            if m and m.group(1) != u["unit"]:
                out.append((f"entry:{e['subpath']}", m.group(1)))
        return sorted(set(out))

    graph = {p: edges(u) for p, u in rows.items()}
    env = {p for p, u in rows.items() if u["ambient"]}
    return {"rows": rows, "graph": graph, "env": env, "norm_file": norm_file,
            "lib_files": ex["lib_files"], "lib_globals": ex.get("lib_globals") or {},
            "typescript": ex["typescript"], "module_resolution": ex["module_resolution"],
            "modes": ex["modes"], "ident_of": ident_of}


def unit_view(view, path):
    """What the applicability check compares for one unit (identity space)."""
    u = view["rows"][path]
    ident_of, norm = view["ident_of"], view["norm_file"]
    return {
        "entries": sorted([e["subpath"], e["mode"], norm(e["file"]), e["extension"]]
                          for e in u["entries"]),
        "files": sorted(f["file"] for f in u["files"] if f["entry_reachable"]),
        "edges": sorted([label, ident_of(t), t in view["env"]] for label, t in view["graph"][path]),
        "unresolved_specs": u.get("unresolved_specs") or [],
    }


def global_sites(view, name):
    sites = [f"lib:{f}" for f in view["lib_files"] if name in view["lib_globals"].get(f, ())]
    for p, u in view["rows"].items():
        for n, file in (u.get("globals") or {}).get("names", ()):
            if n == name:
                sites.append(f"{view['ident_of'](p)}:{file}")
    return sorted(set(sites))


def ambient_sites(view, spec):
    out = []
    for p, u in view["rows"].items():
        for pat, file in (u.get("globals") or {}).get("ambient_modules", ()):
            if ambient_match(pat, spec):
                out.append(f"{view['ident_of'](p)}:{file}:{pat}")
    return sorted(set(out))


def augment_sites(view, package):
    out = []
    for p, u in view["rows"].items():
        own = u.get("globals") or {}
        for spec, file in own.get("augmentations", ()):
            target = (view["rows"][p]["unit"].rsplit("node_modules/", 1)[-1]
                      if spec.startswith(".") else package_of_spec(spec))
            if target == package:
                out.append(f"{view['ident_of'](p)}:{file}:{spec}")
    return sorted(set(out))


def bindings(view, start, observed):
    """Shortest edge-label path from `start` to an instance of each observed identity."""
    ident_of = view["ident_of"]
    found, seen, frontier = {}, {start}, [(start, [])]
    while frontier:
        nxt = []
        for p, labels in frontier:
            for label, t in view["graph"].get(p, ()):
                if t in seen:
                    continue
                seen.add(t)
                path = labels + [label]
                found.setdefault(ident_of(t), path)
                nxt.append((t, path))
        frontier = nxt
    env_idents = {ident_of(p) for p in view["env"]}
    out = {}
    for o in observed:
        if o in found:
            out[o] = found[o]
        elif o in env_idents:
            out[o] = ["<env>"]
        else:
            out[o] = ["<unreached>"]
    return out


def follow(view, start, labels):
    """Identities reached from `start` by following `labels` (all branches)."""
    if labels == ["<env>"]:
        return sorted({view["ident_of"](p) for p in view["env"]})
    if labels == ["<unreached>"]:
        return []
    cur = {start}
    for label in labels:
        cur = {t for p in cur for lab, t in view["graph"].get(p, ()) if lab == label}
    return sorted({view["ident_of"](p) for p in cur})


def env_dependence(view, path, observed, heads, unresolved_specs, self_name):
    names = {o.rsplit("@", 1)[0] for o in observed} | {self_name}
    return {
        "global_sites": {h: global_sites(view, h) for h in heads},
        "ambient_sites": {s: ambient_sites(view, s.split(":", 1)[1])
                          for s in unresolved_specs if s.startswith("module:")},
        "augment_sites": {n: augment_sites(view, n) for n in sorted(names)},
    }


def applicability_view(view, path, f, self_name):
    """What a producer publishes about one unit's context dependence (identity space)."""
    me = view["ident_of"](path)
    observed, heads = observed_and_heads(f, me, global_declarations(view))
    uv = unit_view(view, path)
    return dict(uv, env=sorted({view["ident_of"](p) for p in view["env"]}),
                observed=observed, bindings=bindings(view, path, observed), heads=heads,
                **env_dependence(view, path, observed, heads, uv["unresolved_specs"],
                                 self_name))


# ------------------------------------------------------------------ one release

def run_extractor(request_path):
    node = toolenv.which("node")
    cmd = [node, "--max-old-space-size=8192", str(paths.TOOLS / "extract.cjs"), str(request_path)]
    t0 = time.time()
    with open(request_path.with_suffix(".log"), "w") as log:
        proc = subprocess.Popen(cmd, cwd=paths.HERE, env=toolenv.env(), stdout=log,
                                stderr=subprocess.STDOUT)
        _, status, ru = os.wait4(proc.pid, 0)
        proc.returncode = os.waitstatus_to_exitcode(status)
    return proc.returncode, ru.ru_utime + ru.ru_stime, time.time() - t0, ru.ru_maxrss


def layout(tree, plan):
    if tree.exists():
        shutil.rmtree(tree)
    tree.mkdir(parents=True)
    (tree / "package.json").write_text('{"name": "rote-producer-root", "private": true}\n')
    for slot in sorted(plan["packages"], key=lambda s: (s.count("node_modules/"), s)):
        pkg = plan["packages"][slot]
        src = registry.unpacked_dir(registry.sri_of(pkg))
        shutil.copytree(src, tree / slot, copy_function=os.link, dirs_exist_ok=True)


def produce_release(rid, plan, profiles):
    worker = worker_id()
    out = rid_dir(rid)
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    root_slot = f"node_modules/{rid.rsplit('@', 1)[0]}"
    root_pkg = plan["packages"][root_slot]
    t_thread = time.thread_time()
    typed = probe_typed(registry.unpacked_dir(registry.sri_of(root_pkg)))
    record = {"release": rid, "typed": typed, "profiles": {},
              "integrity": registry.sri_of(root_pkg), "tree_packages": len(plan["packages"]),
              "tree_tarball_bytes": None, "canonical_types": plan["canonical_types"],
              "identity": plan.get("identity")}
    if not typed:
        record["status"] = "untyped"
        record["probe_cpu_s"] = time.thread_time() - t_thread
        (out / "release.json").write_text(json.dumps(record, indent=1, sort_keys=True))
        return record
    record["probe_cpu_s"] = time.thread_time() - t_thread
    tree = paths.TREES / f"w{worker}"
    t0 = time.thread_time()
    layout(tree, plan)
    record["layout_cpu_s"] = time.thread_time() - t0
    pkgs = [{"path": s, "name": p["name"], "version": p["version"], "kind": "registry"}
            for s, p in sorted(plan["packages"].items())]
    record["tree_tarball_bytes"] = sum(
        registry.fetch.tarball_path(registry.sri_of(p)).stat().st_size
        for p in plan["packages"].values())
    work = paths.TREES / f"w{worker}-out"
    for pid, prof in profiles.items():
        if work.exists():
            shutil.rmtree(work)
        work.mkdir(parents=True)
        req = {"root": str(tree), "tools": str(paths.TOOLS), "typescript": prof["typescript"],
               "options": prof["options"], "packages": pkgs,
               "direct": {root_pkg["name"]: root_slot}, "out": str(work), "only": [root_slot]}
        (work / "request.json").write_text(json.dumps(req))
        code, cpu, wall, rss = run_extractor(work / "request.json")
        t1 = time.thread_time()
        row = {"exit": code, "cpu_s": cpu, "wall_s": wall, "maxrss_bytes": rss}
        if code == 0:
            row.update(write_profile(out, rid, pid, prof, plan, work, root_slot))
        else:
            row["status"] = "failed"
            row["log_tail"] = (work / "request.log").read_text()[-400:]
        row["post_cpu_s"] = time.thread_time() - t1
        record["profiles"][pid] = row
    shutil.rmtree(work, ignore_errors=True)
    shutil.rmtree(tree, ignore_errors=True)
    record["status"] = "produced"
    (out / "release.json").write_text(json.dumps(record, indent=1, sort_keys=True))
    return record


def write_profile(out, rid, pid, prof, plan, work, root_slot):
    ex = json.loads((work / "extract.json").read_text())
    loaded = {u["unit"] for u in ex["units"]}

    def ident_of(p):
        if p in loaded and p in plan["packages"]:
            return identity(plan["packages"][p])
        return "unproduced:" + p.rsplit("node_modules/", 1)[-1]

    row = next((u for u in ex["units"] if u["unit"] == root_slot), None)
    stats = {"plan_cpu_s": ex["plan"]["cpu_s"], "program": ex["program"],
             "lib_files": len(ex["lib_files"]), "units_loaded": len(ex["units"]),
             "facts_cpu_s": ex["facts_cpu_s"]}
    if row is None:
        return dict(stats, status="no declarations under this profile")
    raw = json.loads((work / "units" / f"{row['index']}.json").read_text())
    f = factsmod.canonical_facts(raw, ident_of)
    blob = factsmod.canonical_bytes(f)
    zst = zstd.compress(blob, level=19)
    (out / f"{pid}.json.zst").write_bytes(zst)
    view = program_view(ex, ident_of)
    key, material = producer_key(rid, registry.sri_of(plan["packages"][root_slot]), pid, prof,
                                 plan["packages"], registry.POLICY, registry.CANONICAL_TYPES)
    man = {"scheme": SCHEME, "key": key, "key_material": material, "release": rid,
           "profile": pid, "typescript": ex["typescript"],
           "module_resolution": ex["module_resolution"], "modes": ex["modes"],
           "lib_files": ex["lib_files"],
           **applicability_view(view, root_slot, f, plan["packages"][root_slot]["name"]),
           "globals": row.get("globals") or {},
           "ambient": row["ambient"],
           "facts_bytes": len(blob), "facts_zst_bytes": len(zst),
           "facts_digest": hashlib.sha256(blob).hexdigest(),
           "part_digests": {k: factsmod.digest(v) for k, v in f.items()},
           "decl_cpu_s": row["decl_cpu_s"], "refs_cpu_s": row["refs_cpu_s"]}
    text = json.dumps(man, sort_keys=True)
    (out / f"{pid}.manifest.json").write_text(text)
    # What a client fetches to check applicability (key material and digests are
    # needed; producer cost bookkeeping is not).
    published = {k: v for k, v in man.items() if k not in ("decl_cpu_s", "refs_cpu_s",
                                                            "key_material")}
    pub_bytes = len(zstd.compress(json.dumps(published, sort_keys=True).encode(), level=19))
    return dict(stats, status="ok", key=key, facts_zst_bytes=len(zst), facts_bytes=len(blob),
                manifest_zst_bytes=pub_bytes, decl_cpu_s=row["decl_cpu_s"],
                refs_cpu_s=row["refs_cpu_s"])


def main(only=None):
    plan = json.loads((paths.PRODUCER / "plan.json").read_text())
    profiles = manifest.load_evaluation_v2()["producer"]["profiles"]
    releases = sorted(plan["releases"].items())
    if only:
        releases = [(r, p) for r, p in releases if r in only or r.rsplit("@", 1)[0] in only]
    paths.PRODUCED.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    done = failed = untyped = 0
    with concurrent.futures.ThreadPoolExecutor(WORKERS) as pool:
        futs = {}
        for rid, p in releases:
            futs[pool.submit(produce_release, rid, p, profiles)] = rid
        for fut in concurrent.futures.as_completed(futs):
            rec = fut.result()
            done += 1
            untyped += rec["status"] == "untyped"
            failed += any(r.get("exit") for r in rec["profiles"].values())
            if done % 50 == 0 or done == len(releases):
                print(f"produce: {done}/{len(releases)} releases ({untyped} untyped, "
                      f"{failed} with a failed profile); {time.time() - t0:.0f}s wall",
                      flush=True)
    if failed:
        print(f"produce: {failed} release(s) had a failed profile", file=sys.stderr)
