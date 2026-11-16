"""Cold local baseline for every corpus configuration.

For each configuration:
  1. re-resolve offline (measured: context establishment) and check the result
     is exactly the build-time, lock-verified resolution;
  2. for every dependency unit (one jar of one selected component, minus the
     project's private components), run the pinned local baseline:
       declaration/prefix  ClassFacts over the jar, plus the javadoc doclet over
                           the sources jar's Java files;
       references          javac + RoteIndex over the same Java files.
     javadoc and javac see the unit's own jar followed by its transitive
     closure (as resolved in this configuration) on the classpath, and
     `--release <jvm>`.
Each process's rusage is recorded. Nothing here reads the network.
"""

import concurrent.futures as cf
import json
import os
import re
import shutil
import sys
import threading
import zipfile

from . import manifest, paths, resolve, toolenv, tools

ERROR_LINE = re.compile(r": error: |^error: ", re.M)
VERSIONED = re.compile(r"^META-INF/versions/(\d+)/")


def safe_id(unit_id):
    return re.sub(r"[^A-Za-z0-9._-]+", "_", unit_id)


_UNPACK = threading.Lock()


def unpack_sources(sources):
    """Unpack a sources jar once per digest (outside timing: like 00's crate unpack).

    Serialized: two units of one configuration can share a sources jar (since linkage-v1, a
    code-free root and its target's closure may name the same release)."""
    with _UNPACK:
        return _unpack_sources(sources)


def _unpack_sources(sources):
    dest = paths.SOURCES / sources["sha256"]
    if (dest / ".complete").is_file():
        return dest
    tmp = dest.with_suffix(".tmp")
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir(parents=True)
    with zipfile.ZipFile(sources["file"]) as z:
        for info in z.infolist():
            name = info.filename
            if info.is_dir() or name.startswith("/") or ".." in name.split("/") or "\\" in name:
                continue
            target = tmp / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with z.open(info) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out)
    (tmp / ".complete").write_text("")
    if dest.exists():
        shutil.rmtree(dest)
    tmp.rename(dest)
    return dest


def java_files(src_root):
    out = []
    for dirpath, dirnames, filenames in os.walk(src_root):
        rel = os.path.relpath(dirpath, src_root)
        if rel.split(os.sep)[0] == "META-INF":
            dirnames[:] = []
            continue
        dirnames.sort()
        for f in sorted(filenames):
            if f.endswith(".java") and f != "module-info.java":
                out.append(os.path.join(dirpath, f))
    return sorted(out)


def kotlin_file_count(src_root):
    return sum(1 for _, _, files in os.walk(src_root) for f in files if f.endswith(".kt"))


def jar_layout(path):
    """Multi-release flag and versioned-entry directories of a jar."""
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        mr = False
        if "META-INF/MANIFEST.MF" in names:
            text = z.read("META-INF/MANIFEST.MF").decode("utf-8", "replace")
            mr = any(l.strip().lower() == "multi-release: true" for l in text.splitlines())
        versions = sorted({int(m.group(1)) for n in names if (m := VERSIONED.match(n))})
        classes = sum(1 for n in names if n.endswith(".class"))
    return mr, versions, classes


def mr_selection(multi_release, versions, release):
    """Highest versioned directory a reader targeting `release` uses (0 = base only)."""
    if not multi_release:
        return None
    usable = [v for v in versions if v <= release]
    return max(usable) if usable else 0


class Normalizer:
    """Replace machine paths in recorded command lines with placeholders."""

    def __init__(self, tc, run_dir):
        self.pairs = sorted([(str(run_dir), "$RUN"), (str(paths.SOURCES), "$SOURCES"),
                             (str(paths.ELIDE_M2), "$ELIDE_M2"), (str(paths.M2), "$M2"),
                             (str(paths.TOOLS), "$TOOLS"), (tc.java_home, "$JAVA_HOME"),
                             # Elide's install and the account home in its sandbox profile
                             (os.path.dirname(os.path.dirname(tc.elide)), "$ELIDE"),
                             (os.path.realpath(os.path.dirname(toolenv.user_caches()[0])), "$ACCOUNT_HOME"),
                             (str(paths.HERE), "$JVM")], key=lambda p: -len(p[0]))

    def __call__(self, text):
        for a, b in self.pairs:
            text = text.replace(a, b)
        return text


def build_units(project, config, resolution):
    comps = resolution["components"]
    units = {}
    for cid, c in sorted(comps.items()):
        for a in c["artifacts"]:
            uid = f"{cid}::{a['name']}"
            ga = f"{c['group']}:{c['module']}"
            admitted = a["admitted"] and (c["sources"] is None or c["sources"]["admitted"])
            kind = "private" if project.is_private(ga) else ("registry" if admitted else "refused")
            a["bytes"] = os.path.getsize(a["file"])
            if c["sources"]:
                c["sources"]["bytes"] = os.path.getsize(c["sources"]["file"])
            units[uid] = {"id": uid, "component": cid, "group": c["group"], "module": c["module"],
                          "version": c["version"], "artifact": a, "sources": c["sources"],
                          "variant": c["variant"], "kind": kind}
    by_comp = {}
    for uid, u in units.items():
        by_comp.setdefault(u["component"], []).append(uid)

    def artifact_deps(cid, seen):
        """Artifact units reachable through artifact-less components (KMP roots, platforms)."""
        out = []
        for d in comps[cid]["deps"]:
            if d in seen:
                continue
            seen.add(d)
            if by_comp.get(d):
                out.extend(by_comp[d])
            else:
                out.extend(artifact_deps(d, seen))
        return out

    for uid, u in units.items():
        direct = sorted(set(artifact_deps(u["component"], {u["component"]})) - {uid})
        closure, stack = set(), list(direct)
        while stack:
            x = stack.pop()
            if x in closure or x == uid:
                continue
            closure.add(x)
            stack.extend(artifact_deps(units[x]["component"], {units[x]["component"]}))
        u["deps"] = direct
        u["closure"] = sorted(closure)
    return units


def jdk_tool(build, output, env, norm):
    """Run javadoc or javac over a sources jar's Java files.

    Sources jars carry no encoding. UTF-8 is tried first; when the tool reports
    an unmappable character (for example an ISO-8859-1 author name in a
    comment, which makes javadoc fail outright), the run is repeated with
    ISO-8859-1, which maps every byte. The choice is a deterministic function of
    the sources bytes, which are keyed. Only the final attempt's CPU counts as
    baseline work; the discarded attempt is recorded as `retry_cpu_s`.
    """
    output.unlink(missing_ok=True)
    (output.parent / "classes").mkdir(exist_ok=True)
    cmd = build("UTF-8")
    # cwd: `elide javac` writes its argument file (javac.args) into the working directory.
    r = toolenv.measure(cmd, env, cwd=output.parent)
    retry_cpu = 0.0
    encoding = "UTF-8"
    if "unmappable character" in r.stderr + r.stdout:
        retry_cpu = r.cpu_s
        output.unlink(missing_ok=True)
        encoding = "ISO-8859-1"
        cmd = build(encoding)
        r = toolenv.measure(cmd, env, cwd=output.parent)
    text = norm(r.stderr + r.stdout)
    return {**r.record(), "argv": [norm(x) for x in cmd], "encoding": encoding, "retry_cpu_s": retry_cpu,
            "errors": len(ERROR_LINE.findall(text)), "output": output.is_file(), "stderr_tail": text[-2000:]}


def run_classfacts(tc, evaluation, out, jar, release, multi_release, norm, env):
    """ClassFacts over one jar; `release` selects multi-release entries (only when MR)."""
    flags = evaluation["baseline"]["jvm_flags"]
    release_arg = str(release) if multi_release else "-"
    cmd = [tc.java, *flags, "-cp", ":".join(tools.classpath()), "rote.jvm.ClassFacts", jar, release_arg,
           str(out / "classfacts.json")]
    r = toolenv.measure(cmd, env)
    return {**r.record(), "argv": [norm(x) for x in cmd], "stderr_tail": norm(r.stderr)[-2000:]}


def run_source_tools(tc, evaluation, out, cp_jars, release, src, files, norm, env):
    """The javadoc doclet and javac+RoteIndex over a sources jar's Java files.

    `cp_jars` is the unit's own jar followed by its closure, in classpath order.
    The producer (producer.py) calls this with the same arguments as the
    consumer baseline, so both sides run byte-identical command lines apart from
    paths and the classpath they were given.
    """
    flags = evaluation["baseline"]["jvm_flags"]
    (out / "files.txt").write_text("\n".join(files) + "\n")
    cp = ":".join(cp_jars)
    jflags = [f"-J{f}" for f in flags]

    def doclet(encoding):
        return [tc.javadoc, *jflags, "-doclet", "rote.jvm.RoteDoclet", "-docletpath",
                str(tools.MAIN_CLASSES), "--release", str(release), "-encoding", encoding, "-quiet",
                "--ignore-source-errors", "-cp", cp, "-rote-out", str(out / "doclet.json"),
                "-rote-root", str(src), f"@{out / 'files.txt'}"]

    def index(encoding):
        # javac is Elide's (`elide javac`, the JDK 25 compiler embedded in Elide 1.6.3; it loads
        # the RoteIndex plugin and gives byte-identical occurrences to the JDK's javac on the
        # tools' fixture). It runs in-process, so the JVM flags (-J) do not apply. javadoc has
        # no Elide counterpart and stays on the pinned JDK.
        return toolenv.elide_cmd(tc, [
            "javac", "--", f"-Xplugin:RoteIndex out={out / 'index.json'} root={src}",
            "-processorpath", str(tools.MAIN_CLASSES), "-proc:none", "-implicit:none",
            "--release", str(release), "-encoding", encoding, "-nowarn", "-Xmaxerrs", "100000",
            "-XDshould-stop.ifError=FLOW", "-XDshould-stop.ifNoError=FLOW",
            "-cp", cp, "-d", str(out / "classes"), f"@{out / 'files.txt'}"])
    inv = {"doclet": jdk_tool(doclet, out / "doclet.json", env, norm),
           "index": jdk_tool(index, out / "index.json", env, norm)}
    shutil.rmtree(out / "classes", ignore_errors=True)
    return inv


def run_unit(tc, evaluation, config, run_dir, norm, u, units):
    out = run_dir / "units" / safe_id(u["id"])
    out.mkdir(parents=True, exist_ok=True)
    env = toolenv.tool_env(tc)
    jar = u["artifact"]["file"]
    mr, versions, n_classes = jar_layout(jar)
    u["multi_release"], u["mr_versions"], u["class_entries"] = mr, versions, n_classes
    u["mr_selected"] = mr_selection(mr, versions, config.jvm)
    inv = {"classfacts": run_classfacts(tc, evaluation, out, jar, config.jvm, mr, norm, env)}
    u["java_files"] = 0
    u["kotlin_files"] = 0
    if u["sources"]:
        src = unpack_sources(u["sources"])
        files = java_files(src)
        u["java_files"] = len(files)
        u["kotlin_files"] = kotlin_file_count(src)
        if files:
            cp = [jar] + [units[d]["artifact"]["file"] for d in u["closure"]]
            inv.update(run_source_tools(tc, evaluation, out, cp, config.jvm, src, files, norm, env))
    u["invocations"] = inv
    return u


def run_config(tc, tool_ident, evaluation, project, config):
    run_dir = paths.RUNS / project.id / config.id
    if run_dir.exists():
        shutil.rmtree(run_dir)
    run_dir.mkdir(parents=True)
    norm = Normalizer(tc, run_dir)
    ctx, resolution = resolve.resolve(tc, project, config, "offline", run_dir)
    run = {"project": project.id, "config": config.id, "resolver": config.resolver, "jvm": config.jvm,
           "usage": config.usage, "environment": config.environment,
           "toolchain": tc.identity(), "tools": tool_ident, "context": ctx}
    if resolution is None:
        run["status"] = "failed"
        (run_dir / "run.json").write_text(json.dumps(run, indent=1, sort_keys=True))
        return run
    built = json.loads((resolve.work_dir(project, config).with_name(config.id + ".out") /
                        "resolution.json").read_text())
    if resolve.lock_entries(built["components"]) != resolve.lock_entries(resolution["components"]):
        raise SystemExit(f"{project.id}/{config.id}: offline resolution differs from the build-time one")
    units = build_units(project, config, resolution)
    todo = [u for u in units.values() if u["kind"] != "private"]
    workers = evaluation["baseline"]["workers"]
    with cf.ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(lambda u: run_unit(tc, evaluation, config, run_dir, norm, u, units), todo))
    for u in units.values():
        for part in ("artifact", "sources"):
            if u.get(part):
                u[part] = {k: (norm(v) if k == "file" else v) for k, v in u[part].items()}
    run["status"] = "ok"
    run["root_deps"] = resolution["root_deps"]
    run["units"] = [units[k] for k in sorted(units)]
    (run_dir / "run.json").write_text(json.dumps(run, indent=1, sort_keys=True))
    return run


def main(only=()):
    tc = toolenv.require()
    tool_ident = tools.identity()
    evaluation = manifest.load_evaluation()
    corpus = manifest.load_corpus()
    for project, config in corpus.runs():
        key = f"{project.id}/{config.id}"
        if only and project.id not in only and key not in only:
            continue
        run = run_config(tc, tool_ident, evaluation, project, config)
        if run["status"] != "ok":
            print(f"extract {key}: resolution failed (exit {run['context'].get('exit')})", flush=True)
            continue
        deps = [u for u in run["units"] if u["kind"] != "private"]
        cpu = sum(i["user_s"] + i["sys_s"] for u in deps for i in u["invocations"].values())
        failed = sorted({n for u in deps for n, i in u["invocations"].items() if i["exit"] != 0})
        print(f"extract {key}: {len(deps)} dependency units, {sum(1 for u in deps if u['java_files'])} "
              f"with Java sources; context {run['context']['user_s'] + run['context']['sys_s']:.1f} CPU s; "
              f"extraction {cpu:.1f} CPU s" + (f"; nonzero exits in {failed}" if failed else ""), flush=True)
    sys.stdout.flush()
