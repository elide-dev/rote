"""Resolve each corpus configuration's dependency closure with Maven or Elide.

Gradle was removed from the experiments by decision (2026-11-16); see README.

Modes:
  lock     maintainer only (network): resolve and write the committed lock state
           to corpus/locks-<revision>/<project>/<config>/ (Maven: maven-lock.json;
           Elide: Elide's own .dev/elide.lock.v2.bin plus elide-lock.json, the
           selected components and the sha256 of every jar and sources jar).
  fetch    `make build` (network: repo.maven.apache.org / repo1.maven.org only):
           resolve against the committed locks, download jars and sources jars,
           and fail on any difference or checksum mismatch.
  offline  `make run`: resolve again with no network, measured. This is the
           context-establishment cost: the client must know its closure and
           checksums to compute keys.

The normalized result (resolution.json) lists every selected component with
its dependency edges, artifact files and sources jar, each with sha256.
"""

import hashlib
import json
import os
import shutil
import sys

from . import manifest, paths, toolenv

MAVEN_DEPENDENCY_PLUGIN = "3.9.0"


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def lock_dir(project, config):
    return paths.locks_dir() / project.id / config.id


def work_dir(project, config):
    return paths.RESOLVE / project.id / config.id


# ------------------------------------------------------------------ Elide

ELIDE_PKL = """amends "elide:project.pkl"

name = "rote-consumer"
jvm {{
  target = {jvm}
  features {{ testing = false }}
}}
dependencies {{
  maven {{
    packages {{ "{root}" }}
    enableDefaultRepositories = false
    repositories {{ ["central"] = "https://repo.maven.apache.org/maven2" }}
    localRepository = "{m2}"
  }}
}}
"""
ELIDE_LOCK = ".dev/elide.lock.v2.bin"
# Elide's classpath usages: `runtime` (compile + runtime-scoped dependencies) for the java-runtime
# usage, `compile` (compile-scoped only) for java-api.
ELIDE_USAGE = {"java-runtime": "main:runtime", "java-api": "main:compile"}


def _elide_project(project, config):
    """A one-dependency Elide project for the configuration (plus one source file, so that the
    `main` source set, whose classpaths Elide resolves, exists)."""
    wd = work_dir(project, config)
    if wd.exists():
        shutil.rmtree(wd)
    (wd / "src" / "main" / "java" / "rote").mkdir(parents=True)
    (wd / "src" / "main" / "java" / "rote" / "Consumer.java").write_text("package rote;\nfinal class Consumer {}\n")
    (wd / "elide.pkl").write_text(ELIDE_PKL.format(jvm=config.jvm, root=project.root, m2=paths.ELIDE_M2))
    return wd


def _elide(tc, project, config, mode, out_json):
    """Elide 1.6.3: `elide install --with sources` (lock, fetch) or `elide classpath --offline` (run).

    Elide reads the caller's ~/.m2/repository and ~/.elide whatever HOME says (found while
    building this harness), so every Elide process runs under sandbox-exec with both denied
    (toolenv.elide_cmd); artifacts land in build/elide-m2 only. Repositories are Maven Central
    alone (no maven.pkg.st proxy). The committed lock is Elide's own .dev/elide.lock.v2.bin (it
    pins every artifact's sha256 and the resolution) plus elide-lock.json, written by this
    harness, which lists the selected components like maven-lock.json.
    """
    wd = _elide_project(project, config)
    locks = lock_dir(project, config)
    if mode != "lock":
        if not (locks / "elide.lock.v2.bin").is_file():
            raise SystemExit(f"{project.id}/{config.id}: missing committed elide.lock.v2.bin; run `make lock`")
        (wd / ".dev").mkdir()
        shutil.copy(locks / "elide.lock.v2.bin", wd / ELIDE_LOCK)
    env = toolenv.tool_env(tc)
    usage = ELIDE_USAGE[config.usage]
    if mode == "offline":
        result = toolenv.measure(toolenv.elide_cmd(tc, ["classpath", "--json", "--offline", usage]), env, cwd=wd)
    else:
        inst = toolenv.measure(toolenv.elide_cmd(tc, ["install", "--with", "sources"]), env, cwd=wd)
        if inst.exit != 0:
            return inst
        result = toolenv.measure(toolenv.elide_cmd(tc, ["classpath", "--json", "--offline", usage]), env, cwd=wd)
        result = toolenv.Measured(result.exit, inst.wall_s + result.wall_s, inst.user_s + result.user_s,
                                  inst.sys_s + result.sys_s, max(inst.maxrss_bytes, result.maxrss_bytes),
                                  inst.stdout + result.stdout, inst.stderr + result.stderr)
    if result.exit == 0:
        text = result.stdout[result.stdout.index("{"):result.stdout.rindex("}") + 1]
        out_json.write_text(json.dumps({"usage": usage, "classpath": json.loads(text)[usage]}, indent=1))
        if mode == "lock":
            locks.mkdir(parents=True, exist_ok=True)
            (locks / "FAILED").unlink(missing_ok=True)
            shutil.copy(wd / ELIDE_LOCK, locks / "elide.lock.v2.bin")
    return result


POM_NS = "{http://maven.apache.org/POM/4.0.0}"


def pom_edges(group, module, version, repo):
    """group:artifact[:classifier] of a POM's compile and runtime, non-optional dependencies.

    Elide reports classpaths, not a graph, but it resolved them from these POMs (they are in
    its local repository). Group ids written as properties are expanded from the POM and its
    parents; scopes may come from a parent's dependencyManagement. Dependencies declared in a
    parent's <dependencies> are inherited (jackson-datatype-jsr310 gets jackson-core and
    jackson-databind from jackson-modules-java8). Versions are not needed: an edge goes to
    whatever version of the module the configuration's classpath holds. `repo` is one
    repository or a list searched in order (Elide serves some jars from its own toolchain
    without a POM; Maven's repository has the same Central POM)."""
    import xml.etree.ElementTree as ET
    repos = repo if isinstance(repo, (list, tuple)) else [repo]
    chain, g, a, v = [], group, module, version
    while g and len(chain) < 12:
        f = next((r.joinpath(*g.split("."), a, v, f"{a}-{v}.pom") for r in repos
                  if r.joinpath(*g.split("."), a, v, f"{a}-{v}.pom").is_file()), None)
        if f is None:
            break
        root = ET.parse(f).getroot()
        chain.append(root)
        par = root.find(f"{POM_NS}parent")
        if par is None:
            break
        g, a, v = (par.findtext(f"{POM_NS}{t}", "").strip() for t in ("groupId", "artifactId", "version"))
    if not chain:
        return None
    props = {}
    for node in reversed(chain):
        for p in node.findall(f"{POM_NS}properties/*"):
            props[p.tag.replace(POM_NS, "")] = (p.text or "").strip()
    props.update({"project.groupId": group, "pom.groupId": group, "groupId": group,
                  "project.version": version, "project.artifactId": module})
    managed = {}
    for node in reversed(chain):
        for d in node.findall(f"{POM_NS}dependencyManagement/{POM_NS}dependencies/{POM_NS}dependency"):
            key = (d.findtext(f"{POM_NS}groupId", ""), d.findtext(f"{POM_NS}artifactId", ""))
            if d.findtext(f"{POM_NS}scope"):
                managed[key] = d.findtext(f"{POM_NS}scope").strip()

    def expand(text):
        text = (text or "").strip()
        for _ in range(5):
            if "${" not in text:
                break
            i = text.index("${")
            j = text.index("}", i)
            text = text[:i] + props.get(text[i + 2:j], "") + text[j + 1:]
        return text
    # Inherited dependencies first, so the child's own declaration of a module wins.
    decl = {}
    for node in reversed(chain):
        for d in node.findall(f"{POM_NS}dependencies/{POM_NS}dependency"):
            dg, da = expand(d.findtext(f"{POM_NS}groupId")), expand(d.findtext(f"{POM_NS}artifactId"))
            cl = expand(d.findtext(f"{POM_NS}classifier"))
            raw_key = (d.findtext(f"{POM_NS}groupId", ""), d.findtext(f"{POM_NS}artifactId", ""))
            scope = (d.findtext(f"{POM_NS}scope") or managed.get(raw_key) or "compile").strip()
            optional = (d.findtext(f"{POM_NS}optional") or "").strip() == "true"
            # Maven identifies a dependency by group:artifact:type:classifier: logback-classic
            # declares logback-core twice, as a compile jar and as a test-scoped test-jar.
            typ = expand(d.findtext(f"{POM_NS}type")) or "jar"
            decl[(f"{dg}:{da}" + (f":{cl}" if cl else ""), typ)] = \
                scope in ("compile", "runtime") and not optional
    return {k for (k, _), keep in decl.items() if keep}


def _normalize_elide(raw, root):
    """Components from Elide's classpath (Maven layout under build/elide-m2).

    Elide publishes no dependency graph. Edges are read from the POMs it resolved (pom_edges)
    and mapped to the classpath's version of each module, so a unit's closure is its POM
    closure, as under Maven. POMs are read from Elide's repository, else Maven's (the same
    Central file). A component whose POM cannot be read keeps the rest of the classpath,
    except the configuration's root, as its closure (counted in `edges_from`): a dependency
    never depends on the configuration that depends on it."""
    comps = {}
    base = os.path.realpath(paths.ELIDE_M2)
    for entry in raw["classpath"]:
        # Entries are links under the project's .dev/dependencies/m2 (Maven layout). Most point
        # into build/elide-m2; Elide serves some coordinates from the jars bundled with its own
        # Kotlin toolchain instead (kotlinx-coroutines-core-jvm 1.11.0: same bytes as Central).
        # Those are copied into build/elide-m2 at their Maven path and admitted by sha256 like
        # every other file.
        marker = os.sep + os.path.join(".dev", "dependencies", "m2") + os.sep
        if marker not in entry:
            raise SystemExit(f"unexpected Elide classpath entry: {entry}")
        rel = entry.split(marker, 1)[1]
        real = os.path.realpath(entry)
        if not real.startswith(base + os.sep):
            target = os.path.join(base, rel)
            if not os.path.isfile(target):
                os.makedirs(os.path.dirname(target), exist_ok=True)
                shutil.copyfile(real, target)
            real = target
        parts = rel.split(os.sep)
        g, a, v, fname = ".".join(parts[:-3]), parts[-3], parts[-2], parts[-1]
        stem = f"{a}-{v}"
        classifier = fname[len(stem):-4].lstrip("-") if fname.startswith(stem) else ""
        cid = f"{g}:{a}:{v}" + (f":{classifier}" if classifier else "")
        src = os.path.join(base, *parts[:-1], f"{stem}-sources.jar")
        comps[cid] = {"group": g, "module": a, "version": v,
                      "variant": {"name": f"elide:{raw['usage']}", "attributes": {}},
                      "deps": [], "unresolved": [], "artifacts": [{"file": real}],
                      "sources": {"file": src, "via": "classifier"} if os.path.isfile(src) else None}
    by_ga = {}
    for cid in comps:
        p = cid.split(":")
        by_ga[":".join(p[:2] + p[3:])] = cid
    g, a, v = root.split(":")
    root_deps = sorted(x for x in comps if x.split(":")[:3] == [g, a, v])
    for cid, c in comps.items():
        edges = pom_edges(c["group"], c["module"], c["version"], [paths.ELIDE_M2, paths.M2])
        if edges is None:
            c["deps"] = sorted(x for x in comps if x != cid and (cid in root_deps or x not in root_deps))
            c["variant"]["edges_from"] = "classpath (no POM)"
        else:
            c["deps"] = sorted({by_ga[e] for e in edges if e in by_ga} - {cid})
            c["variant"]["edges_from"] = "pom"
    return comps, root_deps

# ------------------------------------------------------------------ Maven

POM = """<project xmlns="http://maven.apache.org/POM/4.0.0">
  <modelVersion>4.0.0</modelVersion>
  <groupId>rote.experiment</groupId><artifactId>consumer</artifactId><version>0</version>
  <dependencies>
    <dependency><groupId>{group}</groupId><artifactId>{module}</artifactId><version>{version}</version></dependency>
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


def _maven(tc, project, config, mode, out_json):
    wd = work_dir(project, config)
    if wd.exists():
        shutil.rmtree(wd)
    wd.mkdir(parents=True)
    group, module, version = project.root.split(":")
    (wd / "pom.xml").write_text(POM.format(group=group, module=module, version=version,
                                           plugin=MAVEN_DEPENDENCY_PLUGIN, out=wd))
    settings = wd / "settings.xml"
    settings.write_text("<settings/>\n")
    cmd = [tc.mvn, "-B", "-C", "-ntp", "-f", str(wd / "pom.xml"), "-s", str(settings), "-gs", str(settings),
           f"-Dmaven.repo.local={paths.M2}", "validate"]
    if mode == "offline":
        cmd.insert(1, "-o")
    result = toolenv.measure(cmd, toolenv.tool_env(tc), cwd=wd)
    if result.exit == 0:
        raw = {"tree": json.loads((wd / "tree.json").read_text()),
               "verbose": json.loads((wd / "tree-verbose.json").read_text())}
        out_json.write_text(json.dumps(raw, indent=1))
    return result


def _maven_id(node):
    cid = f"{node['groupId']}:{node['artifactId']}:{node['version']}"
    return cid + (f":{node['classifier']}" if node.get("classifier") else "")


def _maven_ga(node):
    return f"{node['groupId']}:{node['artifactId']}" + (f":{node['classifier']}" if node.get("classifier") else "")


def _normalize_maven(raw):
    selected = {}

    def walk(node, depth):
        for child in node.get("children", ()):
            selected.setdefault(_maven_ga(child), child)
            walk(child, depth + 1)
    walk(raw["tree"], 0)
    edges = {ga: set() for ga in selected}

    def walk_verbose(node):
        ga = _maven_ga(node)
        if ga in selected and node["version"] == selected[ga]["version"]:
            for child in node.get("children", ()):
                cga = _maven_ga(child)
                if cga in selected and child.get("optional") != "true" \
                        and child.get("scope") in ("compile", "runtime"):
                    edges[ga].add(cga)
        for child in node.get("children", ()):
            walk_verbose(child)
    walk_verbose(raw["verbose"])
    comps = {}
    for ga, node in selected.items():
        cid = _maven_id(node)
        g, a, v = node["groupId"], node["artifactId"], node["version"]
        base = paths.M2.joinpath(*g.split("."), a, v)
        name = f"{a}-{v}" + (f"-{node['classifier']}" if node.get("classifier") else "")
        artifacts = []
        if node.get("type", "jar") == "jar":
            artifacts.append({"file": str(base / f"{name}.jar")})
        src = base / f"{a}-{v}-sources.jar"
        comps[cid] = {"group": g, "module": a, "version": v,
                      "variant": {"name": f"maven:{node.get('type', 'jar')}:{node.get('scope')}",
                                  "attributes": {}},
                      "deps": sorted(_maven_id(selected[d]) for d in edges[ga]),
                      "unresolved": [], "artifacts": artifacts,
                      "sources": {"file": str(src), "via": "classifier"} if src.is_file() else None}
    root_deps = sorted(_maven_id(selected[_maven_ga(c)]) for c in raw["tree"].get("children", ()))
    return comps, root_deps


# ------------------------------------------------------------------ common

def _attach_checksums(comps):
    for c in comps.values():
        for a in c["artifacts"]:
            a["name"] = a["file"].rsplit("/", 1)[1]
            a["sha256"] = sha256(a["file"])
        if c["sources"]:
            c["sources"]["name"] = c["sources"]["file"].rsplit("/", 1)[1]
            c["sources"]["sha256"] = sha256(c["sources"]["file"])


def lock_entries(comps):
    """The admission-relevant identity of a resolution: files and their sha256."""
    out = {}
    for cid, c in comps.items():
        files = {a["name"]: a["sha256"] for a in c["artifacts"]}
        if c["sources"]:
            files[c["sources"]["name"]] = c["sources"]["sha256"]
        out[cid] = files
    return out


LOCK_JSON = {"maven": "maven-lock.json", "elide": "elide-lock.json"}


def admit(project, config, comps):
    """Mark each file admitted when its sha256 equals the committed lock entry."""
    lock = json.loads((lock_dir(project, config) / LOCK_JSON[config.resolver]).read_text())["components"]

    def expected(cid, name):
        return lock.get(cid, {}).get(name)
    for cid, c in comps.items():
        for a in c["artifacts"] + ([c["sources"]] if c["sources"] else []):
            want = expected(cid, a["name"])
            a["admitted"] = want is not None and want == a["sha256"]
            a["locked_sha256"] = want


def failed_at_lock(project, config):
    """A configuration whose resolution failed when the corpus was locked."""
    marker = lock_dir(project, config) / "FAILED"
    return marker.read_text() if marker.is_file() else None


def _error_summary(result):
    lines = [l for l in (result.stdout + "\n" + result.stderr).splitlines()
             if l.strip() and ("rror" in l or "Could not" in l or "requires" in l or "Incompatible" in l
                               or "incompatible" in l or "compatible" in l)]
    return "\n".join(lines[:12])


def resolve(tc, project, config, mode, out_dir):
    out_dir.mkdir(parents=True, exist_ok=True)
    if mode != "lock" and failed_at_lock(project, config) is not None:
        return {"mode": mode, "resolver": config.resolver, "exit": None,
                "failed_at_lock": failed_at_lock(project, config)}, None
    raw_path = out_dir / "resolver-output.json"
    if raw_path.exists():
        raw_path.unlink()
    runner = _elide if config.resolver == "elide" else _maven
    result = runner(tc, project, config, mode, raw_path)
    (out_dir / "resolver.log").write_text(result.stdout + "\n--- stderr ---\n" + result.stderr)
    record = {"mode": mode, "resolver": config.resolver, **result.record()}
    if result.exit != 0:
        record["error"] = _error_summary(result)
        if mode == "lock":
            locks = lock_dir(project, config)
            locks.mkdir(parents=True, exist_ok=True)
            for stale in locks.iterdir():
                stale.unlink()
            (locks / "FAILED").write_text(
                f"{config.resolver} refused this configuration when the corpus was locked:\n"
                + record["error"] + "\n")
        return record, None
    raw = json.loads(raw_path.read_text())
    comps, root_deps = (_normalize_elide(raw, project.root) if config.resolver == "elide"
                        else _normalize_maven(raw))
    _attach_checksums(comps)
    if mode == "lock":
        locks = lock_dir(project, config)
        locks.mkdir(parents=True, exist_ok=True)
        (locks / "FAILED").unlink(missing_ok=True)
        head = {"root": project.root}
        head.update({"plugin": MAVEN_DEPENDENCY_PLUGIN} if config.resolver == "maven" else
                    {"elide": tc.elide_version, "usage": ELIDE_USAGE[config.usage]})
        (locks / LOCK_JSON[config.resolver]).write_text(json.dumps(
            {**head, "components": lock_entries(comps)}, indent=1, sort_keys=True) + "\n")
    admit(project, config, comps)
    if mode != "lock":
        # Producer-published linkage facts (linkage-v1): code-free releases lead to their code.
        from . import linkage
        record["linkage_added"] = linkage.apply(comps, linkage.load())
    resolution = {"project": project.id, "config": config.id, "resolver": config.resolver,
                  "root": project.root, "root_deps": root_deps, "components": comps}
    (out_dir / "resolution.json").write_text(json.dumps(resolution, indent=1, sort_keys=True))
    return record, resolution


def verify_locked(project, config, resolution):
    """Build-time check: the resolution is exactly the committed lock, all admitted."""
    problems = []
    name = LOCK_JSON[config.resolver]
    lock = json.loads((lock_dir(project, config) / name).read_text())["components"]
    own = {cid: c for cid, c in resolution["components"].items() if not c.get("linkage")}
    if lock != lock_entries(own):
        problems.append(f"resolution differs from {name}")
    for cid, c in resolution["components"].items():
        for a in c["artifacts"] + ([c["sources"]] if c["sources"] else []):
            if not a["admitted"]:
                problems.append(f"{cid} {a['name']}: sha256 {a['sha256'][:16]} not in lock "
                                f"({(a['locked_sha256'] or 'absent')[:16]})")
        if c["unresolved"]:
            problems.append(f"{cid}: unresolved dependencies {c['unresolved']}")
    return problems


def main(mode, only=()):
    tc = toolenv.require()
    corpus = manifest.load_corpus()
    failures = []
    for project, config in corpus.runs():
        key = f"{project.id}/{config.id}"
        if only and project.id not in only and key not in only:
            continue
        out_dir = work_dir(project, config).with_name(config.id + ".out")
        record, resolution = resolve(tc, project, config, "lock" if mode == "lock" else "fetch", out_dir)
        if resolution is None:
            # A configuration the resolver refuses (for example a library that
            # requires a newer JVM than the configuration targets) is a failed
            # context: recorded, not dropped.
            print(f"resolve {key}: FAILED (exit {record['exit']}); see {out_dir.relative_to(paths.HERE)}"
                  "/resolver.log", flush=True)
            failures.append(key)
            continue
        problems = verify_locked(project, config, resolution)
        if problems:
            raise SystemExit(f"{key}: lock verification failed:\n  " + "\n  ".join(problems))
        comps = resolution["components"]
        n_src = sum(1 for c in comps.values() if c["sources"])
        print(f"resolve {key}: {len(comps)} components, {n_src} with sources, all checksums admitted "
              f"({record['wall_s']:.1f}s)", flush=True)
    status = {"failed": failures}
    (paths.RESOLVE / "status.json").write_text(json.dumps(status, indent=1))
    if failures:
        print(f"{len(failures)} configuration(s) failed to resolve; recorded as failed contexts",
              file=sys.stderr)
