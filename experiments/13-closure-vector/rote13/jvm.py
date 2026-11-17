"""JVM lock-only context establishment from a Maven or Elide lock.

Client files (build/clients/jvm/<project>__<config>/): the consumer's own lock
plus the request from its own build file (target JVM, its own coordinates).
Maven has no native lockfile: 00 resolved once and committed the result
(`maven-lock.json`), which is what "resolution once, cached by build-file
digest" produces. Elide configurations commit Elide's own binary lockfile
(`elide.lock.v2.bin`, resolution state and sha256 pins) and `elide-lock.json`,
the same component table in maven-lock.json's form; establishment reads the
JSON (the binary lock has no published format). The one-time resolution cost
is 00's measured resolution, reported separately, never charged to lock-only
establishment. Gradle was removed from the experiments by decision
(2026-11-16).

Published table (build/tables/jvm/releases.json.zst), per release coordinates:
jar and sources sha256, the release's direct dependency modules (compile and
runtime scope, not optional, from the producer's Maven tree of that release:
its own POM after its own exclusions) and its multi-release versions.

Lock-only configuration per unit (one jar): coordinates, jar sha256 (from the
lock, checked against the published table), sources
sha256, `--release`, multi-release selection, and the unit's closure: the
transitive walk over published direct dependency modules, each module mapped
to the version the lock selected (dropped when the lock has no such module),
each step reading the table row of that locked release.
"""

import glob
import json
import shutil
import tomllib

from . import common

ROOT = common.EXP00 / "jvm"
OUT = common.TABLES / "jvm"


def revision():
    """The corpus revision 00's JVM build tree holds (`make build CORPUS=...`; v1 by default)."""
    rec = ROOT / "build" / "corpus-revision"
    return rec.read_text().strip() if rec.is_file() else "v3"


def locks_dir():
    return ROOT / "corpus" / f"locks-{revision()}"


def require():
    common.require([ROOT / "build" / "facts", ROOT / "build" / "producer" / "facts" / "producer.json",
                    locks_dir()], common.MAKE_00["jvm"])


def corpus():
    return tomllib.loads((ROOT / "corpus" / f"projects-{revision()}.toml").read_text())


# ------------------------------------------------------------------ parsing (client side)

def main_artifacts(arts):
    """(jar sha256, sources sha256) of one component's artifacts.

    The main jar is the one `.jar` that is not a sources or javadoc jar; a
    component with none (POM/BOM) has no classes. More than one candidate is reported as ambiguous (None).
    """
    jars = [n for n in arts if n.endswith(".jar") and not n.endswith(("-sources.jar", "-javadoc.jar"))]
    srcs = [n for n in arts if n.endswith("-sources.jar")]
    jar = arts[jars[0]] if len(jars) == 1 else None
    src = arts[srcs[0]] if len(srcs) == 1 else None
    return jar, src


def lock_components(files):
    """{coords: (jar sha256 or None, sources sha256 or None)} from the client's lock files."""
    name = "maven-lock.json" if "maven-lock.json" in files else "elide-lock.json"
    comps = json.loads(files[name])["components"]
    return {coords: main_artifacts(arts) for coords, arts in comps.items()}


def mr_select(rec, jvm):
    """javac --release N reads META-INF/versions/k for the largest k <= N (0 = base)."""
    if not rec["multi_release"]:
        return None
    ok = [v for v in rec["mr_versions"] if v <= jvm]
    return max(ok) if ok else 0


def closure_of(coords, table, by_module, comps):
    """Transitive closure over published direct dependency modules, at locked versions."""
    seen, stack, miss = set(), [coords], 0
    while stack:
        c = stack.pop()
        rec = table.get(c)
        if rec is None:
            miss += 1
            continue
        # A code-free release's linkage target is an edge too (00 adds the same one).
        target = [rec["linkage_target"].rsplit(":", 1)[0]] if rec.get("linkage_target") else []
        for m in [*rec["direct_modules"], *target]:
            d = by_module.get(m)
            if d is None or d in seen or d == coords:
                continue
            seen.add(d)
            stack.append(d)
    return sorted(d for d in seen if comps[d][0] is not None), miss


def establish(client, table):
    comps = lock_components(client["files"])
    jvm = client["request"]["jvm"]
    own = set(client["request"]["private"])
    by_module = {c.rsplit(":", 1)[0]: c for c in comps}
    by_sha = {r["jar_sha256"]: r for r in table.values()}
    units, counts = [], {"lock_components": len(comps), "jar_units": 0, "table_misses": 0,
                         "sha_mismatches": 0, "mr_unknown": 0, "linkage_added": 0}
    # Linkage facts (00's producer, linkage-v1): a code-free release in the lock (a Kotlin
    # Multiplatform root, a relocation) leads to its code-bearing target; the target's closure
    # enters unless the lock already has that module. Table lookups only.
    queue = sorted(c for c in comps if (table.get(c) or {}).get("linkage_target"))
    while queue:
        c = queue.pop(0)
        for t in table[c]["linkage_closure"]:
            m = t.rsplit(":", 1)[0]
            if m in by_module or t not in table:
                continue
            comps[t] = (table[t]["jar_sha256"], table[t].get("sources_sha256"))
            by_module[m] = t
            counts["linkage_added"] += 1
            if table[t].get("linkage_target"):
                queue.append(t)
    for coords, (jar, src) in sorted(comps.items()):
        if jar is None:
            continue  # platform / BOM / KMP root module: metadata only, no classes
        counts["jar_units"] += 1
        ga = coords.rsplit(":", 1)[0]
        u = {"coords": coords, "identity": coords, "sha": jar, "sources": src, "release": jvm,
             "kind": "private" if ga in own else "registry"}
        rec = table.get(coords)
        if rec is not None and rec["jar_sha256"] != jar:
            counts["sha_mismatches"] += 1
            rec = by_sha.get(jar)
        if rec is None:
            u["closure"] = None
            u["direct"] = []
            u["mr_selected"] = None
            if u["kind"] == "registry":
                counts["table_misses"] += 1
        else:
            u["identity"] = rec["release"]  # the published release this jar is (by sha256)
            u["mr_selected"] = mr_select(rec, jvm) if u["kind"] == "registry" else None
            u["direct"] = sorted({by_module[m] for m in rec["direct_modules"]
                                  if m in by_module and comps[by_module[m]][0] is not None}
                                 - {coords})
            u["closure"], miss = closure_of(coords, table, by_module, comps)
            counts["table_misses_in_closure"] = counts.get("table_misses_in_closure", 0) + miss
        units.append(u)
    return {"jvm": jvm, "units": units, "counts": counts}


# ------------------------------------------------------------------ build side

def direct_modules():
    """release -> direct dependency modules from the producer's own Maven tree of that release."""
    out = {}
    for f in sorted(glob.glob(str(ROOT / "build" / "producer" / "resolve" / "p*" / "tree-verbose.json"))):
        t = json.loads(open(f).read())
        for r in t.get("children") or ():
            rid = f"{r['groupId']}:{r['artifactId']}:{r['version']}"
            out[rid] = sorted({f"{c['groupId']}:{c['artifactId']}" for c in r.get("children") or ()
                               if c.get("scope") in ("compile", "runtime")
                               and c.get("optional") != "true"})
    return out


def build_tables(log=print):
    require()
    prod = json.loads((ROOT / "build" / "producer" / "facts" / "producer.json").read_text())
    lp = ROOT / "corpus" / "producer" / f"linkage-{revision()}.json"
    linkage = json.loads(lp.read_text()) if lp.is_file() else {"releases": {}, "targets": {}}
    direct = direct_modules()
    table, no_tree = {}, []
    for r in prod["releases"]:
        if r.get("status") != "ok":
            continue
        if r["release"] not in direct:
            no_tree.append(r["release"])
        mr = sorted({v["mr_selected"] for v in r.get("variants") or () if v.get("mr_selected")})
        table[r["release"]] = {
            "release": r["release"], "jar_sha256": r["jar_sha256"], "sources_sha256": r.get("sources_sha256"),
            "direct_modules": direct.get(r["release"], []),
            "multi_release": bool(r.get("multi_release")), "mr_versions": mr}
        fact = linkage["releases"].get(r["release"]) or {}
        if fact.get("target"):
            table[r["release"]]["linkage_target"] = fact["target"]
            table[r["release"]]["linkage_closure"] = sorted(linkage["targets"][fact["target"]]["components"])
    n = common.zsave(OUT / "releases.json.zst", table)
    log(f"jvm tables: {len(table)} releases ({len(no_tree)} without a producer tree), {n} bytes")
    return {"releases": len(table), "no_producer_tree": no_tree, "bytes": n}


def baselines():
    res = sorted(glob.glob(str(ROOT / "results" / "*" / "v2-summary.json")))
    if not res:
        return {}
    d = json.loads(open(res[-1]).read())
    out = {}
    for r in d["runs"]:
        w = r.get("work")
        if not w:
            continue
        out[r["run"]] = {"source": common.rel(res[-1]), "status": r.get("status"),
                         "baseline_cpu_s": w["declaration"]["base_cpu_s"],
                         "baseline_references_cpu_s": w["references"]["base_cpu_s"],
                         "context_establishment_cpu_s": w["context_establishment_cpu_s"],
                         "context_establishment_wall_s": w.get("context_establishment_wall_s")}
    return out


def build_clients_and_truth(log=print):
    base = baselines()
    n = 0
    # Configurations of an earlier corpus revision (e.g. gradle-*) must not survive a rebuild.
    for d in (common.CLIENTS / "jvm", common.TRUTH / "jvm"):
        if d.is_dir():
            shutil.rmtree(d)
    for p in corpus()["project"]:
        pid = p["root"].rsplit(":", 1)
        pid = f"{p['name']}-{pid[1]}"
        for c in p["config"]:
            facts = ROOT / "build" / "facts" / pid / c["id"] / "units.json"
            if not facts.is_file():
                continue
            d = json.loads(facts.read_text())
            if d.get("status") != "ok":
                continue
            cid = f"{pid}__{c['id']}"
            cdir = common.CLIENTS / "jvm" / cid
            cdir.mkdir(parents=True, exist_ok=True)
            ldir = locks_dir() / pid / c["id"]
            # The JSON lock is what establishment reads; Elide's binary lock is not needed.
            files = sorted(x.name for x in ldir.iterdir() if x.suffix == ".json")
            for f in files:
                shutil.copyfile(ldir / f, cdir / f)
            common.save_json(cdir / "request.json", {"jvm": c["jvm"], "private": p["private"],
                                                     "resolver": c["resolver"], "files": files})
            by_key = {u["key"]: u for u in d["units"]}

            def coords(u):
                return f"{u['package']['name']}:{u['package']['version']}"
            units = []
            for u in d["units"]:
                m = u.get("material") or {}
                units.append({"coords": coords(u), "sha": u["package"]["checksum"],
                              "kind": u["package"]["kind"],
                              "sources": m.get("sources_sha256") if u["package"]["kind"] != "private"
                              else None,
                              "release": m.get("release") if m.get("release") is not None
                              else d.get("jvm"),
                              "mr_selected": m.get("mr_selected"),
                              "closure": sorted(coords(by_key[k]) for k in u.get("closure_keys") or ()
                                                if k in by_key)})
            common.save_json(common.TRUTH / "jvm" / f"{cid}.json",
                             {"config": f"{pid}/{c['id']}", "jvm": d.get("jvm"), "units": units,
                              "resolver": c["resolver"],
                              "baseline": base.get(f"{pid}/{c['id']}")})
            n += 1
    log(f"jvm clients: {n} configurations")
    return n


def load_tables():
    return common.zload(OUT / "releases.json.zst")


def load_client(cdir):
    req = json.loads((cdir / "request.json").read_text())
    return {"request": req, "files": {f: (cdir / f).read_text() for f in req["files"]}}
