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
         profile release, classpath = the release's jar followed by its own
         resolved closure in the same order rule the consumer uses.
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
# paths.producer_lock(): inventory-v1.json + maven-lock.json for corpus v1, *-v2.json for v2).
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

    Maven's local repository mirrors Central's layout. Gradle's cache names a
    file by the module metadata's `name` and stores it under the requesting
    component even when the metadata's `url` points at another release
    (Guava's android variant of 32.1.2-jre is ../32.1.2-android/...), so the
    module metadata decides.
    """
    m2 = str(paths.M2) + "/"
    if file_path.startswith(m2):
        return file_path[len(m2):]
    base = f"{group.replace('.', '/')}/{module}/{version}"
    cache = paths.GRADLE_HOME / "caches" / "modules-2" / "files-2.1" / group / module / version
    for meta in sorted(cache.glob(f"*/{module}-{version}.module")):
        data = json.loads(meta.read_text())
        for v in data.get("variants", ()):
            for f in v.get("files", ()):
                if f["name"] == name:
                    return os.path.normpath(f"{base}/{f['url']}")
    return f"{base}/{name}"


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


# ------------------------------------------------------------------ Gradle module metadata (variants)

MODULES_DIR = CENTRAL_DIR / "modules"


def module_central_path(entry):
    """Central path of a release's Gradle module metadata, or None for a classifier jar."""
    g, a, v, cl = coordinates_of(entry["central_path"])
    if cl:
        return None
    return f"{g.replace('.', '/')}/{a}/{v}/{a}-{v}.module"


def _get(url):
    req = urllib.request.Request(url, headers={"User-Agent": tools.USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.read()
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise


def modules_lock_main():
    """Maintainer only (network): sha256 of every inventory release's Gradle module metadata.

    A release publishes `<a>-<v>.module` next to its POM when it was built with Gradle. Its
    variants name the files Gradle selects; a variant whose file lives in another release's
    directory (Guava's android variants of `-jre` and vice versa) is a pairing of that jar with
    this release's sources jar. null records that no module metadata is published.
    """
    inventory = json.loads(paths.producer_inventory().read_text())
    out = {}
    for r in inventory["releases"]:
        mp = module_central_path(r)
        if mp is None:
            continue
        data = _get(CENTRAL + mp)
        out[r["release"]] = {"path": mp, "sha256": hashlib.sha256(data).hexdigest() if data else None}
    paths.producer_modules_lock().write_text(json.dumps(
        {"profile": "variant-pairing-v1", "releases": out}, indent=1, sort_keys=True) + "\n")
    print(f"producer modules lock: {sum(1 for v in out.values() if v['sha256'])} of {len(out)} releases "
          "publish Gradle module metadata")


def modules_fetch(inventory):
    """make build (network): fetch and verify every locked module metadata file."""
    lock_path = paths.producer_modules_lock()
    if not lock_path.is_file():
        raise SystemExit(f"missing {lock_path.name}; run `make lock-producer`")
    lock = json.loads(lock_path.read_text())["releases"]
    want = {r["release"]: module_central_path(r) for r in inventory["releases"] if module_central_path(r)}
    if set(want) != set(lock):
        raise SystemExit(f"{lock_path.name} does not cover the inventory; run `make lock-producer`")
    n = 0
    for rid, ent in sorted(lock.items()):
        if not ent["sha256"]:
            continue
        target = MODULES_DIR / ent["path"]
        if not (target.is_file() and hashlib.sha256(target.read_bytes()).hexdigest() == ent["sha256"]):
            data = _get(CENTRAL + ent["path"])
            if data is None or hashlib.sha256(data).hexdigest() != ent["sha256"]:
                raise SystemExit(f"{rid}: Gradle module metadata differs from {lock_path.name}")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        n += 1
    print(f"producer modules: {n} Gradle module metadata files verified")


def variant_pairings(inventory, resolutions, lock):
    """jar release -> [{sources, paired_by}] from every release's published variants (offline).

    Consumer-independent: it reads only each release's own module metadata (verified against the
    modules lock) and the declaring release's own sources jar from its producer resolution. A
    pairing whose target jar is not an inventory release, or whose declaring release has no
    admitted sources jar, is recorded and not produced.
    """
    mlock = json.loads(paths.producer_modules_lock().read_text())["releases"] \
        if paths.producer_modules_lock().is_file() else {}
    by_path = {r["central_path"]: r["release"] for r in inventory["releases"]}
    out, skipped = defaultdict(list), []
    for r in inventory["releases"]:
        ent = mlock.get(r["release"])
        if not ent or not ent["sha256"]:
            continue
        f = MODULES_DIR / ent["path"]
        if hashlib.sha256(f.read_bytes()).hexdigest() != ent["sha256"]:
            raise SystemExit(f"{r['release']}: module metadata on disk differs from the lock")
        data = json.loads(f.read_text())
        base = ent["path"].rsplit("/", 1)[0]
        targets = {}
        for var in data.get("variants", ()):
            if "available-at" in var:
                continue
            for fl in var.get("files", ()):
                if "/" not in fl["url"]:
                    continue
                tp = os.path.normpath(f"{base}/{fl['url']}")
                targets.setdefault(tp, set()).add(var["name"])
        if not targets:
            continue
        res = resolutions.get(r["release"])
        src = None
        if res is not None:
            comps = res["components"]
            admit(lock, r["release"], comps)
            for c in comps.values():
                if any(a["sha256"] == r["jar_sha256"] for a in c["artifacts"]) and c["sources"] \
                        and c["sources"].get("admitted"):
                    src = c["sources"]
        for tp, names in sorted(targets.items()):
            row = {"declared_by": r["release"], "target_path": tp, "variants": sorted(names)}
            t = by_path.get(tp)
            if t is None:
                skipped.append({**row, "reason": "target jar is not an inventory release"})
                continue
            if src is None:
                skipped.append({**row, "reason": "declaring release has no admitted sources jar"})
                continue
            out[t].append({"sources": {k: src[k] for k in ("file", "name", "sha256")},
                           "paired_by": {"release": r["release"], "variants": sorted(names),
                                         "module_sha256": ent["sha256"]}})
    return dict(out), skipped


# ------------------------------------------------------------------ resolution

def module_name(i):
    return f"p{i:03d}"


def write_reactor(inventory):
    if REACTOR.exists():
        shutil.rmtree(REACTOR)
    REACTOR.mkdir(parents=True)
    names = []
    for i, r in enumerate(inventory["releases"]):
        g, a, v, cl = coordinates_of(r["central_path"])
        d = REACTOR / module_name(i)
        d.mkdir()
        d.joinpath("pom.xml").write_text(MODULE_POM.format(
            aid=module_name(i), group=g, module=a, version=v, out=d, plugin=resolve.MAVEN_DEPENDENCY_PLUGIN,
            classifier=f"<classifier>{cl}</classifier>" if cl else ""))
        names.append(f"    <module>{module_name(i)}</module>")
    REACTOR.joinpath("pom.xml").write_text(AGGREGATOR.format(modules="\n".join(names)))
    REACTOR.joinpath("settings.xml").write_text("<settings/>\n")


def run_reactor(tc, offline):
    for tree in REACTOR.glob("p*/tree*.json"):
        tree.unlink()
    settings = REACTOR / "settings.xml"
    cmd = [tc.mvn, "-B", "-C", "-ntp", "-fae", "-f", str(REACTOR / "pom.xml"), "-s", str(settings),
           "-gs", str(settings), f"-Dmaven.repo.local={paths.M2}", "validate"]
    if offline:
        cmd.insert(1, "-o")
    result = toolenv.measure(cmd, toolenv.tool_env(tc), cwd=REACTOR)
    (PRODUCER / "resolver.log").write_text(result.stdout + "\n--- stderr ---\n" + result.stderr)
    return result


def module_resolutions(inventory):
    """release id -> normalized resolution (components with sha256), or None when it failed."""
    out = {}
    for i, r in enumerate(inventory["releases"]):
        d = REACTOR / module_name(i)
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
    modules_lock_main()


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
    modules_fetch(inventory)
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
        base[uid] = content_base(u, jvm if u.get("java_files", 0) > 0 else None, tdig)
    keys = {}
    for uid, u in units.items():
        if u["kind"] == "private":
            continue
        m = dict(base[uid])
        if u.get("java_files", 0) > 0:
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


def produce_release(tc, tool_ident, evaluation, ev2, entry, res, lock, pairings=()):
    """Extract every producer variant of one release (own sources, then each pairing). Returns its record."""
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
    own = {"sources": x["sources"], "java_files": x["java_files"], "kotlin_files": x["kotlin_files"],
           "paired_by": None}
    # Gradle variant pairings (variant-pairing-v1): another release's published module metadata
    # selects this jar for one of its variants, and Gradle pairs it with that release's own
    # sources jar (classifier lookup). Each pairing is extracted like the release's own sources:
    # same jar, same closure, other sources (see variant_pairings()).
    own_sha = x["sources"]["sha256"] if x["sources"] else None
    for pairing in [own, *[p for p in pairings if p["sources"]["sha256"] != own_sha]]:
        if pairing["paired_by"] is not None:
            x["sources"] = pairing["sources"]
            with UNPACK:
                src = extract.unpack_sources(pairing["sources"])
            x["java_files"] = len(extract.java_files(src))
            x["kotlin_files"] = extract.kotlin_file_count(src)
        _produce_variants(tc, evaluation, rec, units, x, rels, run_dir, out_dir, norm, env, toolchain,
                          cf_runs, rel_of, uid, pairing["paired_by"])
    x.update({k: own[k] for k in ("sources", "java_files", "kotlin_files")})
    rec["paired_variants"] = sum(1 for v in rec["variants"] if v.get("paired_by"))
    # ClassFacts runs shared by variants are charged once.
    rec["cpu_s"] = (sum(c[1]["user_s"] + c[1]["sys_s"] for c in cf_runs.values())
                    + sum(v["doclet_cpu_s"] + v["refs_cpu_s"] + v["retry_cpu_s"] for v in rec["variants"]))
    rec["classfacts_runs"] = len(cf_runs)
    rec["facts_zst_bytes"] = sum(v.get("iface_zst_bytes", 0) + v.get("refs_zst_bytes", 0) for v in rec["variants"])
    # Raw tool output is large (javac index JSON); only facts and records are kept.
    shutil.rmtree(run_dir, ignore_errors=True)
    return rec



def _produce_variants(tc, evaluation, rec, units, x, rels, run_dir, out_dir, norm, env, toolchain,
                      cf_runs, rel_of, uid, paired_by):
    """Every producer variant of the jar `x` with its current sources jar (own or paired)."""
    jar = x["artifact"]["file"]
    indexed = x["java_files"] > 0
    variant_releases = rels if indexed else sorted({extract.mr_selection(x["multi_release"], x["mr_versions"], r):
                                                     r for r in rels}.values())
    tag = "" if paired_by is None else f"-src{x['sources']['sha256'][:12]}"
    for r in variant_releases:
        for u in units.values():
            u["mr_selected"] = extract.mr_selection(u["multi_release"], u["mr_versions"], r)
        key = content_keys(units, r, toolchain)[uid]
        sel = x["mr_selected"]
        vdir = run_dir / f"r{r}{tag}"
        vdir.mkdir()
        os.link(cf_runs[sel][0] / "classfacts.json", vdir / "classfacts.json")
        inv = {}
        if indexed:
            with UNPACK:
                src = extract.unpack_sources(x["sources"])
            files = extract.java_files(src)
            cp = [jar] + [units[d]["artifact"]["file"] for d in x["closure"]]
            inv = extract.run_source_tools(tc, evaluation, vdir, cp, r, src, files, norm, env)
        f, counts = factsmod.unit_facts(vdir, x, f"rel:{x['artifact']['sha256']}", rel_of)
        v = {"key": key, "release": r if indexed else None, "profile_release": r, "mr_selected": sel,
             "classfacts_cpu_s": cf_runs[sel][1]["user_s"] + cf_runs[sel][1]["sys_s"],
             "doclet_cpu_s": (inv["doclet"]["user_s"] + inv["doclet"]["sys_s"]) if inv else 0.0,
             "refs_cpu_s": (inv["index"]["user_s"] + inv["index"]["sys_s"]) if inv else 0.0,
             "retry_cpu_s": sum(i.get("retry_cpu_s", 0.0) for i in inv.values()),
             "doclet_exit": inv["doclet"]["exit"] if inv else None,
             "refs_exit": inv["index"]["exit"] if inv else None,
             "refs_errors": inv["index"]["errors"] if inv else None,
             "classpath": [units[d]["component"] for d in x["closure"]] if indexed else None,
             "sources_sha256": x["sources"]["sha256"] if x["sources"] else None}
        if paired_by is not None:
            v["paired_by"] = paired_by
        if f is None:
            v["facts"] = None
            v["facts_error"] = counts["error"]
        else:
            iface = {k: f[k] for k in ("declarations", "exports", "unresolved_exports")}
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
    pairings, pair_skipped = variant_pairings(inventory, resolutions, lock)
    print(f"producer variant pairings: {sum(map(len, pairings.values()))} (jar, sources) pairings over "
          f"{len(pairings)} releases; {len(pair_skipped)} not produced", flush=True)
    t0 = time.perf_counter()
    workers = ev2["producer"]["workers"]
    with cf.ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(produce_release, tc, tool_ident, evaluation, ev2, e, resolutions[e["release"]],
                               lock, pairings.get(e["release"], ())): e["release"]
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
           "variant_pairings": {"profile": "variant-pairing-v1",
                                "produced": {t: [p["paired_by"] | {"sources_sha256": p["sources"]["sha256"]}
                                                 for p in ps] for t, ps in sorted(pairings.items())},
                                "not_produced": pair_skipped},
           "releases": records}
    (PFACTS / "producer.json").write_text(json.dumps(out, indent=1, sort_keys=True))
    total = sum(r.get("cpu_s", 0) for r in records)
    print(f"producer: {sum(1 for r in records if r['status'] == 'ok')}/{len(records)} releases, "
          f"{sum(len(r['variants']) for r in records)} variants, {total:.1f} CPU s extraction", flush=True)
    sys.stdout.flush()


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
