"""Linkage facts for code-free releases (linkage-v1), published by the producer.

Some Maven Central releases carry no classes of their own; their coordinates
only lead elsewhere:

  kmp-root    a Kotlin Multiplatform root (okhttp 5, clikt, mordant, ktor,
              kotlinx-coroutines-core): its jar holds Kotlin metadata only. Its
              published Gradle module metadata (`.module`, a JSON file) names
              the JVM code in a jvm-platform variant's `available-at`
              (`clikt` -> `clikt-jvm`). A Gradle build follows that; Maven and
              Elide read POMs only and put the empty root jar on the classpath.
              When the root's POM already depends on the -jvm artifact (okio,
              kotlinx-coroutines-core) the code is already there.
  relocation  a POM `<distributionManagement><relocation>`.
  code-free   anything else without classes (BOM-like aggregators such as
              spring-boot-starter, `listenablefuture:9999.0-empty-...`): it
              forwards to its POM dependencies, which resolution already
              followed. Recorded, nothing to add.

The producer reads only published metadata files (the POM and `.module` JSON,
never a Gradle run), records each fact with the sha256 of the files it read,
and resolves each target's own closure with Maven (as it resolves every
release's). That is `corpus/producer/linkage-<rev>.json`, written by
`make lock` and verified by `make build`.

A consumer applies the facts to its resolved closure with table lookups only
(apply()): for every code-free component with a target, the target and the
target's closure enter the closure, a module already resolved keeps the
consumer's version, and the code-free component gains an edge to its target.
Added components are marked `linkage` and admitted against the linkage file.
"""

import json
import os
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
import zipfile

from . import paths, resolve, toolenv, tools

PROFILE = "linkage-v1"
CENTRAL = "https://repo1.maven.org/maven2/"
REACTOR = paths.BUILD / "linkage" / "resolve"
POM_NS = "{http://maven.apache.org/POM/4.0.0}"


def lock_path():
    return paths.CORPUS / "producer" / f"linkage-{paths.corpus_revision()}.json"


def code_free(jar):
    """No class files outside META-INF (module-info and multi-release entries count as code)."""
    with zipfile.ZipFile(jar) as z:
        return not any(n.endswith(".class") and not n.startswith("META-INF/") for n in z.namelist())


def _get(url):
    req = urllib.request.Request(url, headers={"User-Agent": tools.USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.read()
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise


def _sha(data):
    import hashlib
    return hashlib.sha256(data).hexdigest() if data is not None else None


def classify(cid, pom, module):
    """(kind, target coordinates or None, variant name) from a release's published metadata."""
    g, a, v = cid.split(":")[:3]
    if pom is not None:
        root = ET.fromstring(pom)
        rel = root.find(f"{POM_NS}distributionManagement/{POM_NS}relocation")
        if rel is not None:
            def txt(tag, default):
                e = rel.find(f"{POM_NS}{tag}")
                return e.text.strip() if e is not None and e.text else default
            return "relocation", f"{txt('groupId', g)}:{txt('artifactId', a)}:{txt('version', v)}", None
    if module is not None:
        data = json.loads(module)
        best = None
        for var in data.get("variants", ()):
            attrs = var.get("attributes", {})
            at = var.get("available-at")
            if not at or attrs.get("org.jetbrains.kotlin.platform.type") != "jvm":
                continue
            rank = {"java-runtime": 0, "java-api": 1}.get(attrs.get("org.gradle.usage"), 2)
            cand = (rank, f"{at['group']}:{at['module']}:{at['version']}", var["name"])
            best = cand if best is None or cand < best else best
        if best is not None:
            return "kmp-root", best[1], best[2]
    return "code-free", None, None


def _components(res_dirs):
    """Every component with a jar in the given resolutions (cid -> jar path)."""
    out = {}
    for f in res_dirs:
        res = json.loads(f.read_text())
        for cid, c in res["components"].items():
            for a in c["artifacts"]:
                if c.get("linkage"):
                    continue
                out.setdefault(cid, a["file"])
    return out


def _resolve_targets(tc, targets, offline):
    from . import producer
    inv = {"releases": [{"release": t, "central_path": "/".join(
        [*t.split(":")[0].split("."), t.split(":")[1], t.split(":")[2],
         f"{t.split(':')[1]}-{t.split(':')[2]}.jar"])} for t in sorted(targets)]}
    producer.write_reactor(inv, REACTOR)
    result = producer.run_reactor(tc, offline, REACTOR)
    return producer.module_resolutions(inv, REACTOR), result


def lock_main():
    """Maintainer only (network): linkage facts for every code-free jar in the consumer closures."""
    tc = toolenv.require()
    res_dirs = sorted(paths.RESOLVE.glob("*/*.out/resolution.json"))
    comps = _components(res_dirs)
    facts, targets_done, closures = {}, set(), {}
    todo = {cid: jar for cid, jar in comps.items() if code_free(jar)}
    while todo:
        new_targets = set()
        for cid, jar in sorted(todo.items()):
            g, a, v = cid.split(":")[:3]
            base = f"{CENTRAL}{g.replace('.', '/')}/{a}/{v}/{a}-{v}"
            pom, module = _get(base + ".pom"), _get(base + ".module")
            kind, target, variant = classify(cid, pom, module)
            facts[cid] = {"kind": kind, "target": target, "variant": variant,
                          "pom_sha256": _sha(pom), "module_sha256": _sha(module)}
            if target and target not in targets_done:
                new_targets.add(target)
        todo = {}
        if new_targets:
            resolutions, result = _resolve_targets(tc, new_targets, offline=False)
            for t in sorted(new_targets):
                r = resolutions.get(t)
                if r is None:
                    raise SystemExit(f"linkage target {t} did not resolve (maven exit {result.exit})")
                closures[t] = {"root_deps": r["root_deps"],
                               "components": {cid: {"deps": c["deps"], "files": resolve.lock_entries({cid: c})[cid]}
                                              for cid, c in sorted(r["components"].items())}}
                for cid, c in r["components"].items():
                    for art in c["artifacts"]:
                        if cid not in facts and cid not in todo and code_free(art["file"]):
                            todo[cid] = art["file"]
            targets_done |= new_targets
    out = {"profile": PROFILE, "corpus": paths.corpus_revision(), "releases": facts, "targets": closures}
    lock_path().write_text(json.dumps(out, indent=1, sort_keys=True) + "\n")
    kinds = {}
    for f in facts.values():
        kinds[f["kind"]] = kinds.get(f["kind"], 0) + 1
    print(f"linkage lock: {len(facts)} code-free releases {kinds}; {len(closures)} targets resolved")


def fetch_main():
    """make build (network: Maven Central): download every linkage target's closure, verify it."""
    tc = toolenv.require()
    lock = load()
    if lock is None:
        return
    for cid, f in sorted(lock["releases"].items()):
        g, a, v = cid.split(":")[:3]
        base = f"{CENTRAL}{g.replace('.', '/')}/{a}/{v}/{a}-{v}"
        if _sha(_get(base + ".pom")) != f["pom_sha256"] or _sha(_get(base + ".module")) != f["module_sha256"]:
            raise SystemExit(f"{cid}: published metadata differs from {lock_path().name}")
    resolutions, result = _resolve_targets(tc, set(lock["targets"]), offline=False)
    for t, want in lock["targets"].items():
        r = resolutions.get(t)
        got = {cid: resolve.lock_entries({cid: c})[cid] for cid, c in (r or {}).get("components", {}).items()}
        if got != {cid: c["files"] for cid, c in want["components"].items()}:
            raise SystemExit(f"linkage target {t}: closure differs from {lock_path().name}")
    print(f"linkage fetch: {len(lock['releases'])} code-free releases, {len(lock['targets'])} targets verified")


def load():
    p = lock_path()
    return json.loads(p.read_text()) if p.is_file() else None


def _m2_file(cid, name):
    g, a, v = cid.split(":")[:3]
    return str(paths.M2.joinpath(*g.split("."), a, v, name))


def apply(comps, lock, all_classpath=False):
    """Follow linkage facts in a resolved closure (table lookups only). Returns the added cids."""
    if not lock:
        return []

    def ga(cid):
        p = cid.split(":")
        return ":".join(p[:2] + p[3:])
    by_ga = {ga(cid): cid for cid in comps}
    added = []
    queue = sorted(cid for cid in comps if lock["releases"].get(cid, {}).get("target"))
    seen = set()
    while queue:
        cid = queue.pop(0)
        if cid in seen:
            continue
        seen.add(cid)
        fact = lock["releases"][cid]
        target = fact["target"]
        closure = lock["targets"][target]["components"]
        chosen = {}
        for tcid in sorted(closure):
            have = by_ga.get(ga(tcid))
            if have is not None:
                chosen[tcid] = have
                continue
            files = closure[tcid]["files"]
            jar = next((n for n in files if n.endswith(".jar") and not n.endswith("-sources.jar")), None)
            src = next((n for n in files if n.endswith("-sources.jar")), None)
            g, a, v = tcid.split(":")[:3]
            comps[tcid] = {"group": g, "module": a, "version": v,
                           "variant": {"name": f"linkage:{fact['kind']} via {cid}", "attributes": {}},
                           "deps": [], "unresolved": [], "linkage": True,
                           "artifacts": [{"file": _m2_file(tcid, jar), "name": jar}] if jar else [],
                           "sources": {"file": _m2_file(tcid, src), "name": src, "via": "classifier"}
                           if src else None}
            for art in comps[tcid]["artifacts"] + ([comps[tcid]["sources"]] if comps[tcid]["sources"] else []):
                art["sha256"] = files[art["name"]] if os.path.isfile(art["file"]) and \
                    resolve.sha256(art["file"]) == files[art["name"]] else None
                art["locked_sha256"] = files[art["name"]]
                art["admitted"] = art["sha256"] is not None
                art["bytes"] = os.path.getsize(art["file"]) if os.path.isfile(art["file"]) else None
            by_ga[ga(tcid)] = tcid
            chosen[tcid] = tcid
            added.append(tcid)
            if lock["releases"].get(tcid, {}).get("target"):
                queue.append(tcid)
        for tcid, c in closure.items():
            if chosen[tcid] in added and not comps[chosen[tcid]]["deps"]:
                comps[chosen[tcid]]["deps"] = sorted({chosen[d] for d in c["deps"] if d in chosen}
                                                     - {chosen[tcid]})
        comps[cid]["deps"] = sorted(set(comps[cid]["deps"]) | {chosen[target]})
    if all_classpath:
        for cid, c in comps.items():
            c["deps"] = sorted(x for x in comps if x != cid)
    return added
