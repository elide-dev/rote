"""IntelliJ IDEA headless session for one experiment-15 JVM configuration (draft, UNSCORED).

    uv run python -m rote15.intellij.session RUN MODE SHARED [--ids ID,...]
        RUN    e.g. retrofit-3.0.0/elide-jvm21
        MODE   cold (fresh IDE config + system dirs: no caches, no indexes) | warm (reuse the
               cold session's system dir of the same SHARED variant)
        SHARED on | off

The project model is generated from the same resolved closure the JDT LS baseline uses
(00's resolution: every jar with its sources jar attached; the consumer's own source roots);
no Maven or Gradle import. The starter plugin (plugin/src) registers the experiment's JDK,
opens the project, waits for smart mode and answers the query set; this module writes the
task, launches the IDE under /usr/bin/time -l, and turns the starter's output into the
JDT LS session's answer shape ({qid: {t, detail, attempts}}).
"""

import json
import os
import re
import shutil
import subprocess
import sys
import time
import tomllib
import zipfile
from pathlib import Path

from rote15 import baselines, common, kits, select

HERE = Path(__file__).resolve().parent
CFG = common.HERE / "config" / "baseline-intellij-v1.toml"
ROOT = common.BUILD / "intellij"
APP = ROOT / "ide" / "IntelliJ IDEA.app"
CONTENTS = APP / "Contents"
PLUGIN_JAR = ROOT / "plugin-build" / "rote15-intellij" / "lib" / "rote15-intellij.jar"


def cfg():
    return tomllib.loads(CFG.read_text())


def install(c, log=print):
    """Verify the pinned dmg against the config's sha256 and extract the app once."""
    dmg = ROOT / "dl" / Path(c["ide"]["url"]).name
    if not dmg.is_file():
        raise SystemExit(f"download {c['ide']['url']} to {dmg} (published .sha256 next to it)")
    marker = ROOT / "ide" / ".complete"
    if marker.is_file() and marker.read_text() == c["ide"]["sha256"]:
        return APP
    got = subprocess.run(["shasum", "-a", "256", str(dmg)], capture_output=True, text=True,
                         check=True).stdout.split()[0]
    if got != c["ide"]["sha256"]:
        raise SystemExit("IntelliJ IDEA dmg: sha256 mismatch")
    mnt = ROOT / "mnt"
    mnt.mkdir(parents=True, exist_ok=True)
    subprocess.run(["hdiutil", "attach", "-nobrowse", "-readonly", "-mountpoint", str(mnt), str(dmg)],
                   check=True, capture_output=True)
    try:
        shutil.rmtree(APP, ignore_errors=True)
        subprocess.run(["ditto", str(mnt / "IntelliJ IDEA.app"), str(APP)], check=True)
    finally:
        subprocess.run(["hdiutil", "detach", str(mnt)], capture_output=True)
    info = json.loads((CONTENTS / "Resources" / "product-info.json").read_text())
    if info["buildNumber"] != c["ide"]["build"]:
        raise SystemExit(f"unexpected build {info['buildNumber']}")
    marker.write_text(c["ide"]["sha256"])
    return APP


def build_plugin():
    """javac the starter against the IDE's own jars (no Gradle, no Maven)."""
    if PLUGIN_JAR.is_file():
        return PLUGIN_JAR
    out = ROOT / "plugin-build"
    shutil.rmtree(out, ignore_errors=True)
    (out / "classes").mkdir(parents=True)
    cp = [str(p) for d in (CONTENTS / "lib", CONTENTS / "plugins" / "java" / "lib") for p in d.rglob("*.jar")]
    srcs = [str(p) for p in (HERE / "plugin" / "src").rglob("*.java")]
    subprocess.run(["javac", "--release", "21", "-nowarn", "-d", str(out / "classes"), "-cp", ":".join(cp), *srcs],
                   check=True)
    shutil.copytree(HERE / "plugin" / "resources", out / "classes", dirs_exist_ok=True)
    PLUGIN_JAR.parent.mkdir(parents=True)
    subprocess.run(["jar", "--create", "--file", str(PLUGIN_JAR), "-C", str(out / "classes"), "."], check=True)
    return PLUGIN_JAR


def _x(s):
    return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;"))


def idea_project(proj, inv, roots):
    """.idea/ + consumer.iml: project libraries named like Maven's import ("Maven: g:a:v"), each
    jar with its sources jar; the consumer's own source roots; the experiment's JDK."""
    idea = proj / ".idea"
    (idea / "libraries").mkdir(parents=True, exist_ok=True)
    libs = []
    for j in inv["jars"]:
        if j["component"] == inv["root"]:
            continue
        name = f"Maven: {j['component']}"
        libs.append(name)
        src = (f'<root url="jar://{_x(j["sources"])}!/"/>') if j.get("sources") else ""
        safe = re.sub(r"[^A-Za-z0-9]", "_", name)
        (idea / "libraries" / f"{safe}.xml").write_text(
            f'<component name="libraryTable">\n  <library name="{_x(name)}">\n'
            f'    <CLASSES><root url="jar://{_x(j["file"])}!/"/></CLASSES>\n    <JAVADOC/>\n'
            f'    <SOURCES>{src}</SOURCES>\n  </library>\n</component>\n')
    n = inv["jvm"]
    (idea / "misc.xml").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n<project version="4">\n'
        f'  <component name="ProjectRootManager" version="2" languageLevel="JDK_{n}" project-jdk-name="rote15-jdk" '
        'project-jdk-type="JavaSDK"/>\n</project>\n')
    (idea / "modules.xml").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n<project version="4">\n  <component name="ProjectModuleManager">\n'
        '    <modules><module fileurl="file://$PROJECT_DIR$/consumer.iml" filepath="$PROJECT_DIR$/consumer.iml"/></modules>\n'
        '  </component>\n</project>\n')
    src = "".join(f'<sourceFolder url="file://$MODULE_DIR$/{r}" isTestSource="false"/>' if r else
                  '<sourceFolder url="file://$MODULE_DIR$" isTestSource="false"/>' for r in roots)
    ents = "".join(f'<orderEntry type="library" name="{_x(nm)}" level="project"/>' for nm in libs)
    (proj / "consumer.iml").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n<module type="JAVA_MODULE" version="4">\n'
        '  <component name="NewModuleRootManager" inherit-compiler-output="true"><exclude-output/>\n'
        f'    <content url="file://$MODULE_DIR$">{src}<excludeFolder url="file://$MODULE_DIR$/.idea"/></content>\n'
        f'    <orderEntry type="inheritedJdk"/><orderEntry type="sourceFolder" forTests="false"/>{ents}\n'
        '  </component>\n</module>\n')


def own_roots(run, proj):
    """Source roots of the consumer's own tree: the clone root for Java kits; for Kotlin kits each
    top-level directory holding the kit's files (KMP source sets: commonJvmAndroid/, jvmMain/)."""
    kit = json.loads((kits.kit_dir("jvm", run) / "kit.json").read_text())
    if kit.get("language") != "kotlin":
        return [""]
    return sorted({f.split("/", 1)[0] for f in kit.get("kotlin_files", []) + kit.get("java_files", [])})


def member_of(path):
    """Simple name of the declared item: Java 'a.B$C#m(args)', Kotlin 'kotlin:a.b#Recv;name(args)'."""
    p = path.split(":", 1)[1] if path.startswith(("kotlin:", "java:")) else path
    cls, _, mem = p.partition("#")
    simple = cls.rsplit(".", 1)[-1].split("$")[-1]
    if not mem:
        return simple
    mem = mem.split("(", 1)[0].rsplit(";", 1)[-1]
    return simple if mem in ("<init>", "") else mem


def zip_line(jar, name, line):
    try:
        with zipfile.ZipFile(jar) as z:
            lines = z.read(name).decode("utf-8", "replace").split("\n")
    except (KeyError, OSError, zipfile.BadZipFile):
        return None
    return lines[line - 1].rstrip("\r") if 0 < line <= len(lines) else None


def anchor_col(text, col, length):
    """baselines.anchor_col on the line with tabs expanded to 8 columns (javac's convention, which
    the ground-truth columns follow), mapped back to a character index. Without the expansion a
    tab-indented line (Spring, springdoc) anchors on the wrong identifier or on none."""
    if text is None or "\t" not in text:
        return baselines.anchor_col(text, col, length)
    v = baselines.anchor_col(text.expandtabs(8), col, length)
    if v is None:
        return None
    vis = 0
    for i, ch in enumerate(text):
        if vis >= v:
            return i
        vis = (vis // 8 + 1) * 8 if ch == "\t" else vis + 1
    return len(text) - 1


def task_rows(run, qs, own, proj, inv):
    units = baselines.unit_map("jvm", run)
    by_cid = {j["component"]: j for j in inv["jars"]}

    def jar(ukey):
        u = units.get(ukey)
        return by_cid.get(f"{u['name']}:{u['version']}") if u else None

    rows, unplaceable = [], {}
    for q in qs + own:
        if q["op"] == "declaration":
            j, span = jar(q["unit"]), q.get("span") or {}
            if not span or not j or not j.get("sources"):
                unplaceable[q["id"]] = "no span or no sources jar for the unit"
                continue
            rows.append(["D", q["id"], j["sources"], span["file"], str(span["begin"][0]), member_of(q["path"])])
        elif q["op"] == "prefix":
            rows.append(["P", q["id"], q["prefix"], ",".join(sorted({select.leaf(h[1]) for h in q["truth"]}))])
        elif q["op"] == "references":
            sites = []
            for h in q["truth"]:
                j = jar(h[0])
                if not j or not j.get("sources"):
                    break
                sites.append(f"jar|{j['sources']}|{h[1]}|{h[2]}")
            if len(sites) != len(q["truth"]):
                unplaceable[q["id"]] = "no sources jar for a truth unit"
                continue
            h = q["truth"][0]
            src = jar(h[0])["sources"]
            col = anchor_col(zip_line(src, h[1], h[2]), h[3], h[4])
            if col is None:
                unplaceable[q["id"]] = "anchor line not found"
                continue
            rows.append(["R", q["id"], f"{src}!/{h[1]}", str(h[2]), str(col), ";".join(sites)])
        else:
            sites, first = [], None
            for k in q["truth"]:
                f, line, col, ln = k.rsplit(":", 3)
                sites.append(f"own|{os.path.realpath(proj / f)}|{line}")
                first = first or (proj / f, int(line), int(col), int(ln))
            f, line, col, ln = first
            ac = anchor_col(baselines.read_line(f, line), col, ln)
            if ac is None:
                unplaceable[q["id"]] = "anchor line not found"
                continue
            rows.append(["R", q["id"], str(f), str(line), str(ac), ";".join(sites)])
    return rows, unplaceable


PREFS_JAR = ROOT / "prefs-build" / "rote15-prefs.jar"


def build_prefs():
    """In-memory java.util.prefs (prefs/): keeps the IDE off the account-wide macOS prefs plist."""
    if PREFS_JAR.is_file():
        return PREFS_JAR
    out = PREFS_JAR.parent
    shutil.rmtree(out, ignore_errors=True)
    (out / "c").mkdir(parents=True)
    subprocess.run(["javac", "--release", "21", "-d", str(out / "c"),
                    *map(str, (HERE / "prefs").rglob("*.java"))], check=True)
    subprocess.run(["jar", "--create", "--file", str(PREFS_JAR), "-C", str(out / "c"), "."], check=True)
    return PREFS_JAR


def vm_options(c, shared, work):
    base = (CONTENTS / "bin" / "idea.vmoptions").read_text().splitlines()
    extra = c["flags"]["common"] + c["terms"]["user_agreement_assertion"] + \
        c["flags"]["shared_on" if shared else "shared_off"] + [f"-Duser.home={work / 'home'}"] + \
        [f"-Xbootclasspath/a:{build_prefs()}", "-Djava.util.prefs.PreferencesFactory=rote15.prefs.MemoryPreferencesFactory"]
    p = work / "idea.vmoptions"
    p.write_text("\n".join(base + extra) + "\n")
    return p


def dir_bytes(d):
    total = 0
    for root, _, files in os.walk(d):
        for f in files:
            try:
                total += os.lstat(os.path.join(root, f)).st_size
            except OSError:
                pass
    return total


def shared_index_files(system):
    out = []
    for root, _, files in os.walk(system):
        for f in files:
            if f.endswith((".ijx", ".ijx.xz", ".xz")) or "shared-index" in root:
                p = os.path.join(root, f)
                out.append({"path": os.path.relpath(p, system), "bytes": os.lstat(p).st_size})
    return out


def session(run, mode, shared, ids=None, log=print, jdk=None, tag=""):
    c = cfg()
    install(c, log)
    build_plugin()
    variant = ("shared-on" if shared else "shared-off") + (f"-{tag}" if tag else "")
    base = ROOT / "work" / run.replace("/", "__") / variant
    work = base / mode
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    system = base / "system"            # IDE caches and indexes: emptied for cold, kept for warm
    config = base / "config"            # IDE configuration: likewise (a fresh config re-registers plugins)
    if mode == "cold":
        shutil.rmtree(system, ignore_errors=True)
        shutil.rmtree(config, ignore_errors=True)
    elif not system.is_dir():
        raise SystemExit("warm needs a cold session of the same variant first")
    for d in (config / "options", work / "plugins", work / "log", work / "home"):
        d.mkdir(parents=True, exist_ok=True)
    disabled = c["flags"]["disabled_plugins"] + ([] if shared else c["flags"]["shared_off_disabled_plugins"])
    (config / "disabled_plugins.txt").write_text("\n".join(disabled) + "\n")
    shutil.copytree(PLUGIN_JAR.parent.parent, work / "plugins" / "rote15-intellij")
    (work / "idea.properties").write_text(
        f"idea.config.path={config}\nidea.system.path={system}\nidea.plugins.path={work / 'plugins'}\n"
        f"idea.log.path={work / 'log'}\n")

    inv = baselines.jvm_inventory(run)
    qsets, owns = select.load("jvm"), kits.load_own("jvm")
    qs, own = qsets[run]["queries"], owns[run]["own"]
    if ids:
        qs = [q for q in qs if q["id"] in ids]
        own = [q for q in own if q["id"] in ids]
    proj = base / "proj"                # the clone: fresh for cold, reopened unchanged for warm
    if mode == "cold" or not proj.is_dir():
        shutil.rmtree(proj, ignore_errors=True)
        shutil.copytree(kits.kit_dir("jvm", run) / "clone", proj, symlinks=True)
        idea_project(proj, inv, own_roots(run, proj))
    rows, unplaceable = task_rows(run, qs, own, proj, inv)
    jdk_home = subprocess.run(["mise", "exec", "--", "java", "-XshowSettings:properties", "-version"],
                              capture_output=True, text=True, cwd=common.HERE).stderr
    jdk_home = jdk or re.search(r"java\.home = (.+)", jdk_home).group(1).strip()
    meta = [["M", "jdk_home", jdk_home], ["M", "project", str(proj)],
            ["M", "quiet_s", str(c["run"]["quiet_s"])], ["M", "limit_s", str(c["run"]["limit_s"])]]
    task = work / "task.tsv"
    task.write_text("\n".join("\t".join(r) for r in meta + rows) + "\n")
    out = work / "answers.tsv"

    env = common.tool_env(work / "home", IDEA_PROPERTIES=work / "idea.properties",
                          IDEA_VM_OPTIONS=vm_options(c, shared, work))
    argv = ["/usr/bin/nice", "-n", "10", "/usr/bin/time", "-l", str(CONTENTS / "MacOS" / "idea"),
            "rote15-queries", str(task), str(out)]
    log(f"  intellij {run} {variant} {mode}: {len(rows)} queries ({len(unplaceable)} unplaceable)")
    t_start = time.time()
    p = subprocess.run(argv, env=env, cwd=work, stdout=open(work / "stdout.log", "wb"),
                       stderr=subprocess.PIPE, text=True)
    wall = time.time() - t_start
    tl = p.stderr
    (work / "stderr.log").write_text(tl)

    def num(pat):
        m = re.search(pat, tl)
        return float(m.group(1)) if m else None

    cpu = (num(r"([\d.]+) user") or 0) + (num(r"([\d.]+) sys") or 0)
    rss = num(r"(\d+)\s+maximum resident set size")
    events, answers = {}, {}
    if out.is_file():
        for line in out.read_text().splitlines():
            k = line.split("\t")
            if k[0] == "event":
                events[k[1]] = int(k[2]) / 1000 - t_start
            elif k[0] in ("answer", "miss"):
                answers[k[1]] = {"t": int(k[2]) / 1000 - t_start if k[0] == "answer" else None,
                                 "detail": k[3] if len(k) > 3 else None}
    for qid, why in unplaceable.items():
        answers[qid] = {"t": None, "detail": why}
    for q in qs + own:
        answers.setdefault(q["id"], {"t": None, "detail": "no output from the starter"})
    logtxt = ""
    lp = work / "log" / "idea.log"
    if lp.is_file():
        logtxt = lp.read_text(errors="replace")
    shared_lines = [ln for ln in logtxt.splitlines() if re.search(r"(?i)shared.?ind|index-cdn", ln)]
    rec = {"tool": "intellij", "run": run, "mode": mode, "shared": shared, "exit": p.returncode,
           "variant": variant, "jdk_home": jdk_home,
           "ide": {k: c["ide"][k] for k in ("version", "build", "sha256")},
           "answers": answers, "events_s": events, "wall_s": wall, "cpu_s": cpu, "peak_rss_bytes": rss,
           "ttr_s": max([a["t"] for a in answers.values() if a["t"] is not None], default=None),
           "answered": sum(1 for a in answers.values() if a["t"] is not None), "queries": len(answers),
           "by_op": {}, "inventory": {k: inv[k] for k in ("bytes", "jar_bytes", "sources_bytes", "pom_bytes",
                                                          "rtts", "components", "resolution_wall_s",
                                                          "resolution_cpu_s")},
           "system_dir_bytes": dir_bytes(system), "shared_index_files": shared_index_files(system),
           "shared_index_log": shared_lines[-60:],
           "indexing_ms": [int(x) for x in re.findall(r"Unindexed files update took (\d+)ms", logtxt)],
           "shared_chunks_registered": re.findall(r"Chunk (\S+) is registered for project[^\n]*", logtxt)}
    for q in qs + own:
        b = rec["by_op"].setdefault(q["op"], [0, 0])
        b[1] += 1
        b[0] += answers[q["id"]]["t"] is not None
    res_dir = common.RESULTS / "intellij"
    res_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(t_start))
    dest = res_dir / f"{stamp}-{run.replace('/', '__')}-{variant}-{mode}.json"
    dest.write_text(json.dumps(rec, indent=1))
    log(f"  -> exit {p.returncode}, answered {rec['answered']}/{rec['queries']} {rec['by_op']}, "
        f"TTR {rec['ttr_s']}, smart at {events.get('smart')}, wall {wall:.1f} s, CPU {cpu:.1f} s, "
        f"RSS {rss and rss / 2**20:.0f} MiB; {common.rel(dest)}")
    return rec


if __name__ == "__main__":
    a = sys.argv[1:]
    ids, jdk, tag = None, None, ""
    if "--jdk" in a:   # another project JDK (e.g. one the shared-index CDN lists), tagged in the variant
        i = a.index("--jdk")
        jdk, tag = a[i + 1], a[i + 2]
        a = a[:i] + a[i + 3:]
    if "--ids" in a:
        i = a.index("--ids")
        ids = set(a[i + 1].split(","))
        a = a[:i] + a[i + 2:]
    session(a[0], a[1], a[2] == "on", ids, jdk=jdk, tag=tag)
