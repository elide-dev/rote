"""Producer backfill (jvm-producer-v1): facts for every release, extracted without any consumer.

A registry-side job sees one published release at a time: its jar, its sources
jar and its own published POM. It never sees a consumer. For each release in
the campaign inventory (corpus/producer/inventory-<revision>.json: every jar in
the closures of the corpus revision's configurations, named by its Maven Central
coordinates and sha256) the producer:

  1. resolves the release's own dependency closure with Maven 3.9.16, the
     release as the sole dependency of an otherwise empty module (POM
     nearest-wins, compile and runtime scopes, optional dependencies excluded,
     dependencyManagement and BOM imports as published). All releases are one
     Maven reactor build with one module per release, so each module resolves
     an independent graph and the JVM start is paid once (amortized per release);
  2. extracts facts once per *producer variant*, with exactly the commands of
     the consumer baseline (extract.run_classfacts / run_source_tools):
       - ClassFacts once per distinct multi-release selection over the profile
         releases (8, 11, 17, 21, 25, restricted to releases at or above the
         jar's own class-file level);
       - for releases with Java sources: the doclet and javac+RoteIndex once per
         profile release; for releases with Kotlin sources and class files:
         kotlinc+RoteKotlinIndex once per profile release; classpath = the
         release's jar followed by its own resolved closure in the same order
         rule the consumer uses.
     The variant list is fixed by the profile and the artifact, never by a
     consumer.

Each variant is keyed by `jvm-producer-v1` (see content_key): the
jvm-context-v1 material with resolver-local labels (coordinates, artifact file
name) replaced by content identity. Producer facts name defining units by
content identity, `rel:<jar sha256>`, instead of a consumer key.

Modes: `lock` (maintainer, network) writes the inventory and
corpus/producer/maven-lock.json; `fetch` (make build, network: Maven Central)
downloads and verifies against the lock, and fetches maven-metadata.xml for
the ecosystem-scale estimate; `run` (make run, offline) resolves again
(measured) and extracts.
"""

import concurrent.futures as cf
import hashlib
import json
import os
import shutil
import sys
import threading
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from collections import defaultdict
from compression import zstd
from datetime import datetime, timezone

from . import extract, facts as factsmod, manifest, paths, resolve, toolenv, tools

PROFILE = "jvm-producer-v1"
PRODUCER = paths.BUILD / "producer"
REACTOR = PRODUCER / "resolve"
PRUNS = PRODUCER / "runs"
PFACTS = PRODUCER / "facts"
CENTRAL_DIR = PRODUCER / "central"
LOCK_DIR = paths.CORPUS / "producer"
# The inventory and producer lock are revision-selected (paths.producer_inventory() and
# paths.producer_lock(): inventory-<rev>.json and maven-lock-<rev>.json).
CENTRAL = "https://repo1.maven.org/maven2/"
UNPACK = threading.Lock()  # sources jars shared between concurrent releases unpack once
SEARCH = "https://search.maven.org/solrsearch/select?q=*:*&rows=0&wt=json&core="

MODULE_POM = """<project xmlns="http://maven.apache.org/POM/4.0.0">
  <modelVersion>4.0.0</modelVersion>
  <groupId>rote.producer</groupId><artifactId>{aid}</artifactId><version>0</version>
  <dependencies>
    <dependency><groupId>{group}</groupId><artifactId>{module}</artifactId><version>{version}</version>{classifier}</dependency>
  </dependencies>
  <build><plugins><plugin>
    <groupId>org.apache.maven.plugins</groupId><artifactId>maven-dependency-plugin</artifactId>
    <version>{plugin}</version>
    <executions>
      <execution><id>tree</id><phase>validate</phase><goals><goal>tree</goal></goals>
        <configuration><outputType>json</outputType><outputFile>{out}/tree.json</outputFile></configuration></execution>
      <execution><id>tree-verbose</id><phase>validate</phase><goals><goal>tree</goal></goals>
        <configuration><outputType>json</outputType><verbose>true</verbose>
          <outputFile>{out}/tree-verbose.json</outputFile></configuration></execution>
      <execution><id>resolve</id><phase>validate</phase><goals><goal>resolve</goal></goals></execution>
      <execution><id>sources</id><phase>validate</phase><goals><goal>sources</goal></goals></execution>
    </executions>
  </plugin></plugins></build>
</project>
"""
AGGREGATOR = """<project xmlns="http://maven.apache.org/POM/4.0.0">
  <modelVersion>4.0.0</modelVersion>
  <groupId>rote.producer</groupId><artifactId>campaign</artifactId><version>0</version>
  <packaging>pom</packaging>
  <modules>
{modules}
  </modules>
</project>
"""


def evaluation_v2():
    return manifest.load_evaluation(manifest.EVALUATION_V2)


# ------------------------------------------------------------------ inventory

def central_path_of(file_path, group, module, version, name):
    """Maven Central path of a resolved file, as `g/r/o/u/p/module/version/file`.

    Maven's and Elide's local repositories both mirror Central's layout."""
    for repo in (paths.M2, paths.ELIDE_M2):
        root = os.path.realpath(repo) + "/"
        real = os.path.realpath(file_path)
        if real.startswith(root):
            return real[len(root):]
    return f"{group.replace('.', '/')}/{module}/{version}/{name}"


def coordinates_of(central_path):
    """(group, artifactId, version, classifier) of a Central path."""
    parts = central_path.split("/")
    group, aid, version, fname = ".".join(parts[:-3]), parts[-3], parts[-2], parts[-1]
    stem = f"{aid}-{version}"
    if not fname.startswith(stem) or not fname.endswith(".jar"):
        raise SystemExit(f"cannot read coordinates from {central_path}")
    classifier = fname[len(stem):-4].lstrip("-") or None
    return group, aid, version, classifier


def release_id(group, aid, version, classifier):
    return f"{group}:{aid}:{version}" + (f":{classifier}" if classifier else "")


def build_inventory(corpus):
    """Every dependency jar of the build-time (lock-verified) resolutions, by Central identity."""
    releases = {}
    for project, config in corpus.runs():
        path = resolve.work_dir(project, config).with_name(config.id + ".out") / "resolution.json"
        if not path.is_file():
            continue
        res = json.loads(path.read_text())
        for cid, c in sorted(res["components"].items()):
            if project.is_private(f"{c['group']}:{c['module']}"):
                continue
            for a in c["artifacts"]:
                cpath = central_path_of(a["file"], c["group"], c["module"], c["version"], a["name"])
                rid = release_id(*coordinates_of(cpath))
                r = releases.setdefault(rid, {"release": rid, "central_path": cpath, "jar_sha256": a["sha256"],
                                              "consumer_units": [], "consumer_sources_sha256": []})
                if r["jar_sha256"] != a["sha256"]:
                    raise SystemExit(f"{rid}: two different jars resolved for one Central file")
                r["consumer_units"].append(f"{project.id}/{config.id}/{cid}::{a['name']}")
                s = (c["sources"] or {}).get("sha256")
                if s not in r["consumer_sources_sha256"]:
                    r["consumer_sources_sha256"].append(s)
    return {"profile": PROFILE, "corpus": corpus.revision,
            "selection": "bounded dependency expansion: every non-private jar in the build-time closures "
                         f"of {corpus.revision}'s {len(corpus.runs())} configurations, by exact Central identity "
                         "(BACKFILL-1, BACKFILL-4)",
            "releases": [releases[k] for k in sorted(releases)]}


# ------------------------------------------------------------------ resolution

def module_name(i):
    return f"p{i:03d}"


def write_reactor(inventory, root=None):
    REACTOR_ = root or REACTOR
    if REACTOR_.exists():
        shutil.rmtree(REACTOR_)
    REACTOR_.mkdir(parents=True)
    names = []
    for i, r in enumerate(inventory["releases"]):
        g, a, v, cl = coordinates_of(r["central_path"])
        d = REACTOR_ / module_name(i)
        d.mkdir()
        d.joinpath("pom.xml").write_text(MODULE_POM.format(
            aid=module_name(i), group=g, module=a, version=v, out=d, plugin=resolve.MAVEN_DEPENDENCY_PLUGIN,
            classifier=f"<classifier>{cl}</classifier>" if cl else ""))
        names.append(f"    <module>{module_name(i)}</module>")
    REACTOR_.joinpath("pom.xml").write_text(AGGREGATOR.format(modules="\n".join(names)))
    REACTOR_.joinpath("settings.xml").write_text("<settings/>\n")


def run_reactor(tc, offline, root=None):
    REACTOR_ = root or REACTOR
    for tree in REACTOR_.glob("p*/tree*.json"):
        tree.unlink()
    settings = REACTOR_ / "settings.xml"
    cmd = [tc.mvn, "-B", "-C", "-ntp", "-fae", "-f", str(REACTOR_ / "pom.xml"), "-s", str(settings),
           "-gs", str(settings), f"-Dmaven.repo.local={paths.M2}", "validate"]
    if offline:
        cmd.insert(1, "-o")
    result = toolenv.measure(cmd, toolenv.tool_env(tc), cwd=REACTOR_)
    (REACTOR_.parent / "resolver.log").write_text(result.stdout + "\n--- stderr ---\n" + result.stderr)
    return result


def module_resolutions(inventory, root=None):
    """release id -> normalized resolution (components with sha256), or None when it failed."""
    REACTOR_ = root or REACTOR
    out = {}
    for i, r in enumerate(inventory["releases"]):
        d = REACTOR_ / module_name(i)
        if not (d / "tree.json").is_file() or not (d / "tree-verbose.json").is_file():
            out[r["release"]] = None
            continue
        raw = {"tree": json.loads((d / "tree.json").read_text()),
               "verbose": json.loads((d / "tree-verbose.json").read_text())}
        comps, root_deps = resolve._normalize_maven(raw)
        missing = [a["file"] for c in comps.values() for a in c["artifacts"] if not os.path.isfile(a["file"])]
        if missing:
            out[r["release"]] = None
            continue
        resolve._attach_checksums(comps)
        out[r["release"]] = {"components": comps, "root_deps": root_deps}
    return out


def admit(lock, rid, comps):
    want = lock.get(rid) or {}
    for cid, c in comps.items():
        for a in c["artifacts"] + ([c["sources"]] if c["sources"] else []):
            exp = want.get(cid, {}).get(a["name"])
            a["admitted"] = exp is not None and exp == a["sha256"]
            a["locked_sha256"] = exp


def lock_main():
    """Maintainer only (network): write the inventory and the producer lock."""
    tc = toolenv.require()
    corpus = manifest.load_corpus()
    inventory = build_inventory(corpus)
    LOCK_DIR.mkdir(parents=True, exist_ok=True)
    write_reactor(inventory)
    result = run_reactor(tc, offline=False)
    resolutions = module_resolutions(inventory)
    lock = {rid: (resolve.lock_entries(res["components"]) if res else None)
            for rid, res in sorted(resolutions.items())}
    paths.producer_inventory().write_text(json.dumps(inventory, indent=1, sort_keys=True) + "\n")
    paths.producer_lock().write_text(json.dumps({"profile": PROFILE, "maven": "3.9.16", "plugin": resolve.MAVEN_DEPENDENCY_PLUGIN,
                                "releases": lock}, indent=1, sort_keys=True) + "\n")
    failed = [rid for rid, v in lock.items() if v is None]
    print(f"producer lock: {len(lock)} releases, {len(failed)} failed to resolve (maven exit {result.exit})")


def fetch_main():
    """make build (network: Maven Central): fetch and verify producer closures; Central metadata."""
    tc = toolenv.require()
    corpus = manifest.load_corpus()
    inventory = json.loads(paths.producer_inventory().read_text())
    current = build_inventory(corpus)
    if [r["release"] for r in current["releases"]] != [r["release"] for r in inventory["releases"]]:
        raise SystemExit("producer inventory differs from the build-time closures; run `make lock-producer`")
    lock = json.loads(paths.producer_lock().read_text())["releases"]
    PRODUCER.mkdir(parents=True, exist_ok=True)
    write_reactor(inventory)
    result = run_reactor(tc, offline=False)
    resolutions = module_resolutions(inventory)
    problems = []
    for r in inventory["releases"]:
        rid, res = r["release"], resolutions[r["release"]]
        if (res is None) != (lock.get(rid) is None):
            problems.append(f"{rid}: resolution {'failed' if res is None else 'succeeded'} unlike the lock")
            continue
        if res is None:
            continue
        if resolve.lock_entries(res["components"]) != lock[rid]:
            problems.append(f"{rid}: closure differs from {paths.producer_lock().name}")
    if problems:
        raise SystemExit("producer lock verification failed (maven exit %d):\n  " % result.exit
                         + "\n  ".join(problems))
    ok = sum(1 for v in resolutions.values() if v)
    print(f"producer fetch: {ok}/{len(resolutions)} release closures resolved and match the lock "
          f"({result.wall_s:.1f}s)")
    fetch_central_metadata(inventory, corpus)


def fetch_central_metadata(inventory, corpus):
    """maven-metadata.xml for every module in the closures; Central's GAV count when obtainable."""
    modules = set()
    for project, config in corpus.runs():
        path = resolve.work_dir(project, config).with_name(config.id + ".out") / "resolution.json"
        if path.is_file():
            for c in json.loads(path.read_text())["components"].values():
                if not project.is_private(f"{c['group']}:{c['module']}") and c["artifacts"]:
                    modules.add((c["group"], c["module"]))
    for r in inventory["releases"]:
        g, a, _, _ = coordinates_of(r["central_path"])
        modules.add((g, a))
    out = {"fetched_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "modules": {}}
    for g, a in sorted(modules):
        url = f"{CENTRAL}{g.replace('.', '/')}/{a}/maven-metadata.xml"
        target = CENTRAL_DIR / "metadata" / g / a / "maven-metadata.xml"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": tools.USER_AGENT})
            with urllib.request.urlopen(req, timeout=60) as resp:
                data = resp.read()
        except (urllib.error.URLError, TimeoutError) as e:
            out["modules"][f"{g}:{a}"] = {"error": str(e)}
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        versions = [v.text for v in ET.fromstring(data).iterfind("./versioning/versions/version")]
        out["modules"][f"{g}:{a}"] = {"versions": versions, "sha256": hashlib.sha256(data).hexdigest()}
    # Broader scale: Central's own search index (search.maven.org, Sonatype's Central
    # search). Counts every group:artifact:version it indexes, of any packaging.
    scale = {}
    for core in ("ga", "gav"):
        try:
            req = urllib.request.Request(SEARCH + core, headers={"User-Agent": tools.USER_AGENT})
            with urllib.request.urlopen(req, timeout=60) as resp:
                scale[core] = json.loads(resp.read())["response"]["numFound"]
        except Exception as e:  # noqa: BLE001 - any failure leaves the figure unmeasured
            scale[core] = None
            scale[f"{core}_error"] = f"{type(e).__name__}: {e}"[:300]
    out["central_search"] = {"url": SEARCH + "<core>", **scale}
    CENTRAL_DIR.mkdir(parents=True, exist_ok=True)
    (CENTRAL_DIR / "metadata.json").write_text(json.dumps(out, indent=1, sort_keys=True))
    print(f"central metadata: {len(out['modules'])} modules; search index ga={scale.get('ga')} "
          f"gav={scale.get('gav')}")


# ------------------------------------------------------------------ keys

def min_release(jar):
    """The jar's own class-file level as a Java release (base entries, module-info excluded), at least 8."""
    import struct
    import zipfile
    best = 0
    with zipfile.ZipFile(jar) as z:
        for n in z.namelist():
            if not n.endswith(".class") or n.startswith("META-INF/") or n.endswith("module-info.class"):
                continue
            head = z.open(n).read(8)
            if len(head) == 8 and head[:4] == b"\xca\xfe\xba\xbe":
                best = max(best, struct.unpack(">H", head[6:8])[0])
    return max(8, best - 44) if best else 8


def content_base(u, release_observed, toolchain_digest):
    """A unit's own extraction inputs by content: jvm-context-v1's base material
    without the resolver-local labels (coordinates, file name)."""
    return {"artifact_sha256": u["artifact"]["sha256"],
            "sources_sha256": u["sources"]["sha256"] if u["sources"] else None,
            "release": release_observed, "mr_selected": u.get("mr_selected"),
            "toolchain": toolchain_digest}


def content_keys(units, jvm, toolchain):
    """jvm-producer-v1 key of every non-private unit of one resolved closure at release `jvm`.

    Same structure as facts.compute_keys (jvm-context-v1): release only when
    Java sources were indexed, classpath (each closure entry's own base, in
    classpath order) only then. Used for producer variants and, identically,
    for every consumer unit, so equality means equal extraction inputs.
    """
    tdig = factsmod.digest(toolchain)
    base = {}
    for uid, u in units.items():
        if u["kind"] == "private":
            continue
        base[uid] = content_base(u, jvm if extract.indexed(u) else None, tdig)
    keys = {}
    for uid, u in units.items():
        if u["kind"] == "private":
            continue
        m = dict(base[uid])
        if extract.indexed(u):
            m["classpath"] = [factsmod.digest(base[d]) if d in base else f"private:{units[d]['component']}"
                              for d in u["closure"]]
        else:
            m["classpath"] = None
        keys[uid] = factsmod.digest({"profile": PROFILE, **m})
    return keys


def identity_target(target, key_to_rel):
    """Rewrite a reference target's defining-unit key to `rel:<jar sha256>`."""
    head, sep, rest = target.partition("|")
    rel = key_to_rel.get(head)
    return f"{rel}{sep}{rest}" if rel else target


def identity_refs(refs, key_to_rel):
    if refs is None:
        return None
    out = [{**o, "target": identity_target(o["target"], key_to_rel)} for o in refs]
    out.sort(key=lambda r: (r["file"], r["line"], r["col"], r["len"], r["target"]))
    return out


# ------------------------------------------------------------------ extraction

def releases_for(minimum, profile_releases):
    return [r for r in profile_releases if r >= minimum]


def produce_release(tc, tool_ident, evaluation, ev2, entry, res, lock):
    """Extract every producer variant of one release. Returns its record."""
    rid = entry["release"]
    rec = {"release": rid, "jar_sha256": entry["jar_sha256"], "status": "ok", "variants": []}
    if res is None:
        rec["status"] = "unresolved"
        return rec
    comps = res["components"]
    admit(lock, rid, comps)

    class P:
        def is_private(self, ga):
            return False
    units = extract.build_units(P(), None, {"components": comps})
    root = [uid for uid, u in units.items() if u["component"] in res["root_deps"]
            and u["artifact"]["sha256"] == entry["jar_sha256"]]
    if len(root) != 1:
        rec["status"] = "release jar not in its own resolution"
        return rec
    uid = root[0]
    x = units[uid]
    if any(u["kind"] == "refused" for u in units.values()):
        rec["status"] = "refused"
        rec["refused"] = sorted(u["id"] for u in units.values() if u["kind"] == "refused")
        return rec
    rec["sources_sha256"] = x["sources"]["sha256"] if x["sources"] else None
    rec["closure"] = [units[d]["component"] for d in x["closure"]]
    # Inputs every variant needs: layout of each closure jar, Java-file counts (not timed, like
    # the consumer's unpack).
    for u in units.values():
        mr, versions, n = extract.jar_layout(u["artifact"]["file"])
        u["multi_release"], u["mr_versions"], u["class_entries"] = mr, versions, n
        u["java_files"] = 0
        u["kotlin_files"] = 0
        if u["sources"]:
            with UNPACK:
                src = extract.unpack_sources(u["sources"])
            u["java_files"] = len(extract.java_files(src))
            u["kotlin_files"] = extract.kotlin_file_count(src)
    minimum = min_release(x["artifact"]["file"])
    rels = releases_for(minimum, ev2["producer"]["releases"])
    rec.update({"min_release": minimum, "releases": rels, "java_files": x["java_files"],
                "kotlin_files": x["kotlin_files"], "multi_release": x["multi_release"],
                "jar_bytes": os.path.getsize(x["artifact"]["file"]),
                "sources_bytes": os.path.getsize(x["sources"]["file"]) if x["sources"] else None})
    if not rels:
        rec["status"] = "unsupported: class files newer than the producer JDK"
        return rec
    run_dir = PRUNS / extract.safe_id(rid)
    if run_dir.exists():
        shutil.rmtree(run_dir)
    run_dir.mkdir(parents=True)
    norm = extract.Normalizer(tc, run_dir)
    env = toolenv.tool_env(tc)
    toolchain = factsmod.toolchain_identity({"toolchain": tc.identity(), "tools": tool_ident}, evaluation)
    jar = x["artifact"]["file"]
    cf_runs = {}
    for r in rels:
        sel = extract.mr_selection(x["multi_release"], x["mr_versions"], r)
        if sel not in cf_runs:
            out = run_dir / f"classfacts-mr{sel}"
            out.mkdir()
            cf_runs[sel] = (out, extract.run_classfacts(tc, evaluation, out, jar, r, x["multi_release"], norm, env))
    out_dir = PFACTS / extract.safe_id(rid)
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True)
    rel_of = {u["artifact"]["file"]: f"rel:{u['artifact']['sha256']}" for u in units.values()}
    _produce_variants(tc, evaluation, rec, units, x, rels, run_dir, out_dir, norm, env, toolchain,
                      cf_runs, rel_of, uid)
    # ClassFacts runs shared by variants are charged once.
    rec["cpu_s"] = (sum(c[1]["user_s"] + c[1]["sys_s"] for c in cf_runs.values())
                    + sum(v["doclet_cpu_s"] + v["refs_cpu_s"] + v["retry_cpu_s"] for v in rec["variants"]))
    rec["classfacts_runs"] = len(cf_runs)
    rec["facts_zst_bytes"] = sum(v.get("iface_zst_bytes", 0) + v.get("refs_zst_bytes", 0) for v in rec["variants"])
    # Raw tool output is large (javac index JSON); only facts and records are kept.
    shutil.rmtree(run_dir, ignore_errors=True)
    return rec



def _produce_variants(tc, evaluation, rec, units, x, rels, run_dir, out_dir, norm, env, toolchain,
                      cf_runs, rel_of, uid):
    """Every producer variant of the release's jar `x` with its own sources jar."""
    jar = x["artifact"]["file"]
    indexed = extract.indexed(x)
    variant_releases = rels if indexed else sorted({extract.mr_selection(x["multi_release"], x["mr_versions"], r):
                                                     r for r in rels}.values())
    for r in variant_releases:
        for u in units.values():
            u["mr_selected"] = extract.mr_selection(u["multi_release"], u["mr_versions"], r)
        key = content_keys(units, r, toolchain)[uid]
        sel = x["mr_selected"]
        vdir = run_dir / f"r{r}"
        vdir.mkdir()
        os.link(cf_runs[sel][0] / "classfacts.json", vdir / "classfacts.json")
        inv = {}
        if indexed:
            with UNPACK:
                src = extract.unpack_sources(x["sources"])
            files = extract.java_files(src)
            kt = extract.kotlin_files(src)
            cp = [jar] + [units[d]["artifact"]["file"] for d in x["closure"]]
            if files:
                inv = extract.run_source_tools(tc, evaluation, vdir, cp, r, src, files, norm, env)
            if kt and extract.kotlin_indexable(x):
                inv["kindex"] = extract.run_kotlin_index(tc, evaluation, vdir, cp, r, src, kt, files, norm, env)
        f, counts = factsmod.unit_facts(vdir, x, f"rel:{x['artifact']['sha256']}", rel_of)
        v = {"key": key, "release": r if indexed else None, "profile_release": r, "mr_selected": sel,
             "classfacts_cpu_s": cf_runs[sel][1]["user_s"] + cf_runs[sel][1]["sys_s"],
             "doclet_cpu_s": (inv["doclet"]["user_s"] + inv["doclet"]["sys_s"]) if "doclet" in inv else 0.0,
             "refs_cpu_s": sum(inv[n]["user_s"] + inv[n]["sys_s"] for n in ("index", "kindex") if n in inv),
             "kotlin_refs_cpu_s": (inv["kindex"]["user_s"] + inv["kindex"]["sys_s"]) if "kindex" in inv else 0.0,
             "retry_cpu_s": sum(i.get("retry_cpu_s", 0.0) for i in inv.values()),
             "doclet_exit": inv["doclet"]["exit"] if "doclet" in inv else None,
             "refs_exit": inv["index"]["exit"] if "index" in inv else None,
             "refs_errors": inv["index"]["errors"] if "index" in inv else None,
             "kotlin_refs_exit": inv["kindex"]["exit"] if "kindex" in inv else None,
             "kotlin_refs_errors": inv["kindex"]["errors"] if "kindex" in inv else None,
             "classpath": [units[d]["component"] for d in x["closure"]] if indexed else None}
        if f is None:
            v["facts"] = None
            v["facts_error"] = counts["error"]
        else:
            iface = {k: f[k] for k in ("declarations", "exports", "unresolved_exports", "jvm_names")}
            ib = factsmod.canonical_bytes(iface)
            (out_dir / f"{key}.iface.json.zst").write_bytes(zstd.compress(ib, level=19))
            v["iface"] = f"{key}.iface.json.zst"
            v["iface_bytes"] = len(ib)
            v["iface_zst_bytes"] = (out_dir / v["iface"]).stat().st_size
            if f["references"] is not None:
                rb = factsmod.canonical_bytes({"references": f["references"]})
                (out_dir / f"{key}.refs.json.zst").write_bytes(zstd.compress(rb, level=19))
                v["refs"] = f"{key}.refs.json.zst"
                v["refs_bytes"] = len(rb)
                v["refs_zst_bytes"] = (out_dir / v["refs"]).stat().st_size
            v["part_digests"] = {k: factsmod.digest(val) for k, val in f.items()}
            v["language"] = factsmod.language(x)
            v["counts"] = counts
        rec["variants"].append(v)


def run_main():
    """make run (offline): measured producer resolution, then every variant of every release."""
    tc = toolenv.require()
    tool_ident = tools.identity()
    evaluation = manifest.load_evaluation()
    ev2 = evaluation_v2()
    inventory = json.loads(paths.producer_inventory().read_text())
    lock = json.loads(paths.producer_lock().read_text())["releases"]
    for d in (PRUNS, PFACTS):
        if d.exists():
            shutil.rmtree(d)
    PFACTS.mkdir(parents=True)
    write_reactor(inventory)
    result = run_reactor(tc, offline=True)
    resolutions = module_resolutions(inventory)
    context = {"mode": "offline", "resolver": "maven-reactor", **result.record(),
               "releases": len(inventory["releases"]),
               "resolved": sum(1 for v in resolutions.values() if v)}
    print(f"producer resolve: {context['resolved']}/{context['releases']} closures; "
          f"{result.user_s + result.sys_s:.1f} CPU s ({result.wall_s:.1f}s wall)", flush=True)
    t0 = time.perf_counter()
    workers = ev2["producer"]["workers"]
    with cf.ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(produce_release, tc, tool_ident, evaluation, ev2, e, resolutions[e["release"]],
                               lock): e["release"]
                   for e in inventory["releases"]}
        records = []
        for fut in cf.as_completed(futures):
            rec = fut.result()
            records.append(rec)
            print(f"producer {rec['release']}: {rec['status']}, {len(rec['variants'])} variants, "
                  f"{rec.get('cpu_s', 0):.1f} CPU s", flush=True)
    records.sort(key=lambda r: r["release"])
    out = {"profile": PROFILE, "context": context, "wall_s": time.perf_counter() - t0, "workers": workers,
           "toolchain": tc.identity(), "tools": tool_ident, "corpus": paths.corpus_revision(),
           "releases": records}
    (PFACTS / "producer.json").write_text(json.dumps(out, indent=1, sort_keys=True))
    total = sum(r.get("cpu_s", 0) for r in records)
    print(f"producer: {sum(1 for r in records if r['status'] == 'ok')}/{len(records)} releases, "
          f"{sum(len(r['variants']) for r in records)} variants, {total:.1f} CPU s extraction", flush=True)
    tables_main(workers)
    sys.stdout.flush()


TABLES = PFACTS / "tables"


def _classpath_table(tc, evaluation, releases, sha, cid, jar):
    """ClassFacts over one classpath jar at every multi-release selection the producer's
    --release values use; declarations reduced to the interface fields (no docs, no spans)."""
    mr, versions, _ = extract.jar_layout(jar)
    by_sel = {}
    for r in releases:
        by_sel.setdefault(extract.mr_selection(mr, versions, r), []).append(r)
    run_dir = PRUNS / "tables" / sha
    if run_dir.exists():
        shutil.rmtree(run_dir)
    run_dir.mkdir(parents=True)
    norm = extract.Normalizer(tc, run_dir)
    env = toolenv.tool_env(tc)
    rec = {"coords": cid, "sha": sha, "variants": {}, "iface": {}, "cpu_s": 0.0, "status": "ok"}
    for sel, rs in sorted(by_sel.items(), key=lambda kv: str(kv[0])):
        out = run_dir / f"mr{sel}"
        out.mkdir()
        inv = extract.run_classfacts(tc, evaluation, out, jar, rs[0], mr, norm, env)
        rec["cpu_s"] += inv["user_s"] + inv["sys_s"]
        cf_path = out / "classfacts.json"
        if inv["exit"] != 0 or not cf_path.is_file():
            rec["status"] = f"ClassFacts exit {inv['exit']}"
            continue
        classfacts = json.loads(cf_path.read_text())
        rec["iface"][str(sel)] = {
            "declarations": {k: {"kind": d["kind"], "signature": d["signature"], "attrs": d["attrs"],
                                 "deprecation": bool(d["deprecated"])}
                             for k, d in classfacts["declarations"].items()},
            "jvm_names": classfacts.get("jvm_names") or {}}
        for r in rs:
            rec["variants"][str(r)] = str(sel)
    shutil.rmtree(run_dir, ignore_errors=True)
    b = factsmod.canonical_bytes(rec)
    (TABLES / f"{sha}.json.zst").write_bytes(zstd.compress(b, level=19))
    return {"coords": cid, "sha": sha, "status": rec["status"], "cpu_s": rec["cpu_s"],
            "selections": len(rec["iface"]), "bytes": len(b),
            "zst_bytes": (TABLES / f"{sha}.json.zst").stat().st_size}


def tables_main(workers=None):
    """Interface tables (classes, members) for every jar on any producer classpath that is not
    itself a produced release: the producer compiled against it, so a consumer's binder needs
    its class and member lists to compare classpaths (11's javadoc-join and name witnesses).
    Offline; reads the producer reactor's resolutions."""
    tc = toolenv.require()
    evaluation = manifest.load_evaluation()
    ev2 = evaluation_v2()
    inventory = json.loads(paths.producer_inventory().read_text())
    lock = json.loads(paths.producer_lock().read_text())["releases"]
    prod = load_producer()
    produced = {r["jar_sha256"] for r in prod["releases"] if r["status"] == "ok"}
    jars = {}
    for rid, res in module_resolutions(inventory).items():
        if res is None:
            continue
        admit(lock, rid, res["components"])
        for cid, c in res["components"].items():
            for a in c["artifacts"]:
                if a["file"].endswith(".jar") and a["admitted"] and a["sha256"] not in produced:
                    jars.setdefault(a["sha256"], (cid, a["file"]))
    if TABLES.exists():
        shutil.rmtree(TABLES)
    TABLES.mkdir(parents=True)
    t0 = time.perf_counter()
    workers = workers or ev2["producer"]["workers"]
    with cf.ThreadPoolExecutor(max_workers=workers) as pool:
        recs = list(pool.map(lambda kv: _classpath_table(tc, evaluation, ev2["producer"]["releases"],
                                                         kv[0], *kv[1]), sorted(jars.items())))
    out = {"profile": "jvm-classpath-table-v1", "wall_s": time.perf_counter() - t0, "workers": workers,
           "tables": {r["sha"]: r for r in recs}}
    (TABLES / "index.json").write_text(json.dumps(out, indent=1, sort_keys=True))
    print(f"producer tables: {len(recs)} classpath jars without a produced release, "
          f"{sum(1 for r in recs if r['status'] == 'ok')} ok, {sum(r['cpu_s'] for r in recs):.1f} CPU s, "
          f"{sum(r['zst_bytes'] for r in recs)} bytes zst", flush=True)


def load_producer():
    path = PFACTS / "producer.json"
    return json.loads(path.read_text()) if path.is_file() else None


def load_part(release, name):
    return json.loads(zstd.decompress((PFACTS / extract.safe_id(release) / name).read_bytes()))


def by_sha(producer):
    out = defaultdict(list)
    for r in producer["releases"]:
        out[r["jar_sha256"]].append(r)
    return out
