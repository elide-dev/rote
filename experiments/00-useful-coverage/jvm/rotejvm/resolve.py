"""Resolve each corpus configuration's dependency closure with Gradle or Maven.

Modes:
  lock     maintainer only (network): resolve and write the committed lock state
           to corpus/locks/<project>/<config>/ (Gradle: gradle.lockfile and
           sha256 verification-metadata.xml; Maven: maven-lock.json).
  fetch    `make build` (network: repo.maven.apache.org / repo1.maven.org only):
           resolve against the committed locks, download jars and sources jars,
           and fail on any difference or checksum mismatch.
  offline  `make run`: resolve again with no network, measured. This is the
           context-establishment cost: the client must know its closure,
           variants and checksums to compute keys.

The normalized result (resolution.json) lists every selected component with
its variant, dependency edges, artifact files and sources jar, each with sha256.
"""

import hashlib
import json
import shutil
import sys
import xml.etree.ElementTree as ET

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


# ------------------------------------------------------------------ Gradle

def _gradle(tc, project, config, mode, out_json):
    wd = work_dir(project, config)
    if wd.exists():
        shutil.rmtree(wd)
    (wd / "gradle").mkdir(parents=True)
    (wd / "settings.gradle").write_text("rootProject.name = 'rote-consumer'\n")
    shutil.copy(paths.TEMPLATES / "resolve.gradle", wd / "build.gradle")
    locks = lock_dir(project, config)
    if mode != "lock":
        for name, dest in (("gradle.lockfile", wd / "gradle.lockfile"),
                           ("verification-metadata.xml", wd / "gradle" / "verification-metadata.xml")):
            if not (locks / name).is_file():
                raise SystemExit(f"{project.id}/{config.id}: missing committed {name}; run `make lock`")
            shutil.copy(locks / name, dest)
    cmd = [tc.gradle, "--no-daemon", "--console=plain", "--no-build-cache", "--no-configuration-cache",
           "-Dorg.gradle.daemon=false", "-p", str(wd),
           f"-Prote.root={project.root}", f"-Prote.usage={config.usage}", f"-Prote.jvm={config.jvm}",
           f"-Prote.environment={config.environment}", f"-Prote.out={out_json}", "roteResolve"]
    if mode == "lock":
        cmd += ["--write-locks", "--write-verification-metadata", "sha256"]
    elif mode == "offline":
        cmd += ["--offline"]
    result = toolenv.measure(cmd, toolenv.tool_env(tc), cwd=wd)
    if mode == "lock" and result.exit == 0:
        locks.mkdir(parents=True, exist_ok=True)
        (locks / "FAILED").unlink(missing_ok=True)
        shutil.copy(wd / "gradle.lockfile", locks / "gradle.lockfile")
        shutil.copy(wd / "gradle" / "verification-metadata.xml", locks / "verification-metadata.xml")
    return result


def gradle_checksums(project, config):
    """file name -> sha256 from the committed verification metadata."""
    tree = ET.parse(lock_dir(project, config) / "verification-metadata.xml")
    ns = {"v": "https://schema.gradle.org/dependency-verification"}
    out = {}
    for comp in tree.getroot().iterfind(".//v:component", ns):
        cid = f"{comp.get('group')}:{comp.get('name')}:{comp.get('version')}"
        for art in comp.iterfind("v:artifact", ns):
            sha = art.find("v:sha256", ns)
            if sha is not None:
                out[(cid, art.get("name"))] = sha.get("value")
    return out


def _normalize_gradle(raw):
    comps = {}
    for c in raw["components"]:
        if c["id"].startswith("root project"):
            continue
        group, module, version = c["id"].split(":")
        variant = c["variants"][0] if len(c["variants"]) == 1 else \
            {"name": "+".join(v["name"] for v in c["variants"]),
             "attributes": {k: v for x in c["variants"] for k, v in x["attributes"].items()}}
        comps[c["id"]] = {"group": group, "module": module, "version": version, "variant": variant,
                          "deps": sorted({d["selected"] for d in c["deps"] if not d["constraint"]}),
                          "unresolved": c["unresolved"], "artifacts": [], "sources": None}
    for a in raw["artifacts"]:
        comps[a["component"]]["artifacts"].append({"file": a["file"]})
    for a in raw["sources"]:
        comps[a["component"]]["sources"] = {"file": a["file"], "via": a["via"]}
    root = next(c for c in raw["components"] if c["id"].startswith("root project"))
    root_deps = sorted({d["selected"] for d in root["deps"] if not d["constraint"]})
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


def admit(project, config, comps):
    """Mark each file admitted when its sha256 equals the committed lock entry."""
    if config.resolver == "gradle":
        sums = gradle_checksums(project, config)

        def expected(cid, name):
            return sums.get((cid, name))
    else:
        lock = json.loads((lock_dir(project, config) / "maven-lock.json").read_text())["components"]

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
    runner = _gradle if config.resolver == "gradle" else _maven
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
    comps, root_deps = (_normalize_gradle if config.resolver == "gradle" else _normalize_maven)(raw)
    _attach_checksums(comps)
    if mode == "lock" and config.resolver == "maven":
        locks = lock_dir(project, config)
        locks.mkdir(parents=True, exist_ok=True)
        (locks / "FAILED").unlink(missing_ok=True)
        (locks / "maven-lock.json").write_text(json.dumps(
            {"root": project.root, "plugin": MAVEN_DEPENDENCY_PLUGIN, "components": lock_entries(comps)},
            indent=1, sort_keys=True) + "\n")
    admit(project, config, comps)
    resolution = {"project": project.id, "config": config.id, "resolver": config.resolver,
                  "root": project.root, "root_deps": root_deps, "components": comps}
    (out_dir / "resolution.json").write_text(json.dumps(resolution, indent=1, sort_keys=True))
    return record, resolution


def verify_locked(project, config, resolution):
    """Build-time check: the resolution is exactly the committed lock, all admitted."""
    problems = []
    if config.resolver == "maven":
        lock = json.loads((lock_dir(project, config) / "maven-lock.json").read_text())["components"]
        if lock != lock_entries(resolution["components"]):
            problems.append("resolution differs from maven-lock.json")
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
