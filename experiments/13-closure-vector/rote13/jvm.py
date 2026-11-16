"""JVM lock-only context establishment: Gradle lockfile + verification metadata, or a resolved lock.

Client files (build/clients/jvm/<project>__<config>/): the consumer's own
`gradle.lockfile` and `verification-metadata.xml` (Gradle dependency locking
and verification), or `maven-lock.json` for Maven configurations, plus the
request from its own build file (target JVM, its own coordinates). Maven has
no native lockfile: 00 resolved once and committed the result
(`maven-lock.json`), which is what "resolution once, cached by build-file
digest" produces. Its one-time cost is 00's measured resolution, reported
separately, never charged to lock-only establishment.

Published table (build/tables/jvm/releases.json.zst), per release coordinates:
jar and sources sha256, the release's direct dependency modules (compile and
runtime scope, not optional, from the producer's Maven tree of that release:
its own POM after its own exclusions) and its multi-release versions.

Lock-only configuration per unit (one jar): coordinates, jar sha256 (from the
verification metadata, checked against the published table), sources
sha256, `--release`, multi-release selection, and the unit's closure: the
transitive walk over published direct dependency modules, each module mapped
to the version the lock selected (dropped when the lock has no such module),
each step reading the table row of that locked release.
"""

import glob
import json
import shutil
import tomllib
import xml.etree.ElementTree as ET

from . import common

ROOT = common.EXP00 / "jvm"
OUT = common.TABLES / "jvm"


def revision():
    """The corpus revision 00's JVM build tree holds (`make build CORPUS=...`; v1 by default)."""
    rec = ROOT / "build" / "corpus-revision"
    return rec.read_text().strip() if rec.is_file() else "v1"


def locks_dir():
    rev = revision()
    return ROOT / "corpus" / ("locks" if rev == "v1" else f"locks-{rev}")


def require():
    common.require([ROOT / "build" / "facts", ROOT / "build" / "producer" / "facts" / "producer.json",
                    locks_dir()], common.MAKE_00["jvm"])


def corpus():
    return tomllib.loads((ROOT / "corpus" / f"projects-{revision()}.toml").read_text())


# ------------------------------------------------------------------ parsing (client side)

def parse_gradle_lock(text):
    """gradle.lockfile -> sorted list of 'group:module:version'."""
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or line.startswith("empty="):
            continue
        coords, _, _ = line.partition("=")
        if coords.count(":") == 2:
            out.append(coords)
    return sorted(set(out))


NS = "{https://schema.gradle.org/dependency-verification}"


def parse_verification(text):
    """verification-metadata.xml -> {coords: {artifact file name: sha256}}."""
    root = ET.fromstring(text)
    out = {}
    for comp in root.iter(f"{NS}component"):
        coords = f"{comp.get('group')}:{comp.get('name')}:{comp.get('version')}"
        arts = {}
        for a in comp.iter(f"{NS}artifact"):
            s = a.find(f"{NS}sha256")
            if s is not None:
                arts[a.get("name")] = s.get("value")
        out[coords] = arts
    return out


def main_artifacts(arts):
    """(jar sha256, sources sha256) of one component's artifacts.

    Gradle module metadata may name files without the version
    (`clikt-jvm.jar`), so the main jar is the one `.jar` that is not a
    sources or javadoc jar; a component with none (POM/BOM/KMP root) has no
    classes. More than one candidate is reported as ambiguous (None).
    """
    jars = [n for n in arts if n.endswith(".jar") and not n.endswith(("-sources.jar", "-javadoc.jar"))]
    srcs = [n for n in arts if n.endswith("-sources.jar")]
    jar = arts[jars[0]] if len(jars) == 1 else None
    src = arts[srcs[0]] if len(srcs) == 1 else None
    return jar, src


def lock_components(files):
    """{coords: (jar sha256 or None, sources sha256 or None)} from the client's lock files."""
    if "maven-lock.json" in files:
        comps = json.loads(files["maven-lock.json"])["components"]
        return {coords: main_artifacts(arts) for coords, arts in comps.items()}
    coords = parse_gradle_lock(files["gradle.lockfile"])
    ver = parse_verification(files["verification-metadata.xml"])
    return {c: main_artifacts(ver.get(c, {})) for c in coords}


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
        for m in rec["direct_modules"]:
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
                         "sha_mismatches": 0, "mr_unknown": 0}
    for coords, (jar, src) in sorted(comps.items()):
        if jar is None:
            continue  # platform / BOM / KMP root module: metadata only, no classes
        counts["jar_units"] += 1
        ga = coords.rsplit(":", 1)[0]
        u = {"coords": coords, "identity": coords, "sha": jar, "sources": src, "release": jvm,
             "kind": "private" if ga in own else "registry"}
        rec = table.get(coords)
        if rec is not None and rec["jar_sha256"] != jar:
            counts["sha_mismatches"] += 1  # e.g. Gradle's android Guava jar under -jre coordinates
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
            files = sorted(x.name for x in ldir.iterdir())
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
