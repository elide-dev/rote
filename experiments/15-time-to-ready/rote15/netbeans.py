"""Apache NetBeans's Java LSP server as a second JVM baseline (beside Eclipse JDT LS).

The server is the IDE's own `java.lsp.server` module (the one the "Apache NetBeans
Language Server" VS Code extension drives), started inside a full NetBeans
distribution with no window system:

    platform/lib/nbexec --clusters <every cluster but ergonomics> ... --nogui --nosplash
        -J-Djava.awt.headless=true --start-java-language-server=listen:0

* `--clusters` sets `netbeans.dirs`. Leaving the `ergonomics` cluster out disables
  "features on demand", which otherwise keeps every Java module off until a Java
  project is opened through the IDE and makes `--start-java-language-server` an
  unrecognised option.
* `listen:0` makes the server listen on a loopback port it announces on stdout
  ("Java Language Server listening at port N"); the client connects there
  (lsp.Client with `port_pattern`). stdio would share the launcher's stdout with the
  IDE's own startup output.
* The initialize request must carry NetBeans's `nbcodeCapabilities` in its
  initialization options (NetBeans 32 raises an internal error without them).
* NetBeans 32 does not always exit the JVM on the LSP `exit` notification: with a
  task still pending (e.g. "Background scanning of projects"), an on-stop hook of
  core.execution tries to ask about it in a dialog, which fails or blocks without a
  GUI and counts as a refusal to close. Fixed in the owner's NetBeans checkout (the exit
  then waits for the tasks); the session reads the descendants' CPU time (`ps`), gives
  the server 20 s to exit by itself, and kills the launcher's descendants otherwise.

The project is a **Maven** project (NetBeans's best-supported Java project type, by
the owner's choice): a generated pom.xml that lists every component of 00's resolved
closure as a direct dependency at its exact version, the consumer's own sources under
`src/main/java`, and a `settings.xml` in the session's home that sets Maven offline
with the local repository that already holds the closure's jars, sources jars and
POMs (00's Elide or Maven repository). NetBeans resolves the project with its
embedded Maven in-session, so that cost is measured, not charged from 00's record;
sources jars present in the local repository are attached automatically.

Answers are checked exactly as for JDT LS (baselines.py): lenient, by file and line.
Positions inside dependencies are `jar:file:<sources jar>!/<path>` URIs; the
server answers hover, document symbols and definition on such a URI only after the
document is opened, so the session opens the entry's text read from the sources jar.
"""

import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import time
import urllib.request
import zipfile
from pathlib import Path
from urllib.parse import quote, unquote

from . import common, kits, lsp, select, sessions

DEFAULT_HOME = "/Applications/Apache NetBeans.app/Contents/Resources/netbeans"
LSP_MODULE = "java/modules/org-netbeans-modules-java-lsp-server.jar"
PORT_PATTERN = r"listening at port (\d+)"
SKIPPED_CLUSTERS = ("platform", "ergonomics")     # nbexec adds platform itself
NBCODE_CAPABILITIES = {"statusBarMessageSupport": False, "testResultsSupport": False,
                       "showHtmlPageSupport": False, "wantsJavaSupport": True, "wantsGroovySupport": False,
                       "commandPrefix": "nbls", "configurationPrefix": "netbeans.",
                       "altConfigurationPrefix": "java+."}
TOOLS = common.TOOLS / "netbeans"


# ------------------------------------------------------------------ installation

def home(cfg):
    """The NetBeans distribution root (the directory holding etc/, platform/, java/)."""
    h = os.environ.get("ROTE15_NETBEANS_HOME") or cfg["tools"].get("netbeans_home") or DEFAULT_HOME
    h = Path(h)
    dl = TOOLS / cfg["tools"].get("netbeans_version", "") / "netbeans"
    if not (h / LSP_MODULE).is_file() and (dl / LSP_MODULE).is_file():
        return dl
    return h


def manifest(jar):
    """Main attributes of a jar's manifest, continuation lines joined."""
    with zipfile.ZipFile(jar) as z:
        raw = z.read("META-INF/MANIFEST.MF").decode("utf-8", errors="replace")
    out, key = {}, None
    for line in raw.splitlines():
        if not line.strip():
            break
        if line.startswith(" ") and key:
            out[key] += line[1:]
        elif ":" in line:
            key, _, v = line.partition(":")
            out[key.strip()] = v.strip()
    return out


def installed_build(h):
    """The build id of the Java LSP server module, e.g. '32-fc5046fd…', or None."""
    jar = Path(h) / LSP_MODULE
    if not jar.is_file():
        return None
    return manifest(jar).get("OpenIDE-Module-Build-Version")


def install(cfg, log=print):
    """Use the local distribution named by the config (or ROTE15_NETBEANS_HOME); else
    download the pinned binary zip (sha512-verified) into build/tools. Returns the home."""
    t = cfg["tools"]
    h = home(cfg)
    if (h / LSP_MODULE).is_file():
        return h
    url, want = t.get("netbeans_url"), t.get("netbeans_sha512")
    if not url or not want:
        raise SystemExit(f"NetBeans not found at {h} and no download pinned (config [tools] netbeans_url)")
    dest = TOOLS / t["netbeans_version"]
    zip_path = TOOLS / url.rsplit("/", 1)[-1]
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    if not zip_path.is_file() or hashlib.sha512(zip_path.read_bytes()).hexdigest() != want:
        log(f"  downloading NetBeans {t['netbeans_version']} from {url.split('/')[2]}")
        req = urllib.request.Request(url, headers={"User-Agent": "rote-experiments"})
        with urllib.request.urlopen(req, timeout=1800) as r:
            data = r.read()
        if hashlib.sha512(data).hexdigest() != want:
            raise SystemExit("NetBeans download: sha512 mismatch")
        zip_path.write_bytes(data)
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    with zipfile.ZipFile(zip_path) as z:
        z.extractall(dest)
    nbexec = dest / "netbeans" / "platform" / "lib" / "nbexec"
    nbexec.chmod(0o755)
    return dest / "netbeans"


def verify(cfg):
    """(home, build id, problem or None): the pinned build must be installed."""
    h = home(cfg)
    b = installed_build(h)
    want = cfg["tools"].get("netbeans_build")
    if b is None:
        return h, None, f"NetBeans Java LSP server module not found under {h}"
    if want and b != want:
        return h, b, f"NetBeans build {b} is not the pinned {want}"
    return h, b, None


# ------------------------------------------------------------------ launcher

def clusters(h, skipped=SKIPPED_CLUSTERS):
    """The cluster directories of etc/netbeans.clusters that exist, minus `skipped`."""
    out = []
    for line in (Path(h) / "etc" / "netbeans.clusters").read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or line in skipped:
            continue
        d = Path(line) if line.startswith("/") else Path(h) / line
        if d.is_dir():
            out.append(str(d))
    return out


def default_options(h):
    """netbeans_default_options of etc/netbeans.conf, split like the shell launcher does."""
    conf = (Path(h) / "etc" / "netbeans.conf").read_text()
    m = re.search(r'^netbeans_default_options="(.*)"$', conf, re.M)
    if not m:
        return []
    raw = m.group(1).replace('\\"', '"').replace("${BASEDIR}", str(h))
    return shlex.split(raw)


def jdk_home(env):
    """The JDK the session's `java` belongs to (resolved through launcher shims)."""
    java = shutil.which("java", path=env["PATH"])
    out = subprocess.run([java, "-XshowSettings:properties", "-version"], capture_output=True, text=True,
                         env=env).stderr
    m = re.search(r"^\s*java\.home = (.*)$", out, re.M)
    return m.group(1).strip() if m else str(Path(java).resolve().parent.parent)


def argv(h, work, jdk, listen="listen:0"):
    """nbexec command line: every cluster but ergonomics, the IDE's default options, a
    fresh userdir and cachedir under `work`, no window system, the Java LSP server."""
    h = Path(h)
    return ["/bin/bash", str(h / "platform" / "lib" / "nbexec"), "--jdkhome", str(jdk), "--branding", "nb",
            "--clusters", ":".join(clusters(h)), *default_options(h),
            "--userdir", str(work / "userdir"), "--cachedir", str(work / "cachedir"),
            "--nogui", "--nosplash", "-J-Djava.awt.headless=true", f"-J-Duser.home={work / 'home'}",
            f"--start-java-language-server={listen}"]


# ------------------------------------------------------------------ project

def coordinates(cid):
    """('group', 'artifact', 'version', classifier or None) of a 00 component id."""
    parts = cid.split(":")
    if len(parts) < 3:
        raise ValueError(f"not a Maven component id: {cid}")
    return parts[0], parts[1], parts[2], (parts[3] if len(parts) > 3 else None)


def repo_root(file, cid):
    """The Maven-layout repository root a component's file sits in, or None."""
    g, a, v, _ = coordinates(cid)
    suffix = os.path.join(*g.split("."), a, v)
    d = os.path.dirname(os.path.abspath(file))
    if not d.endswith(os.sep + suffix) and d != suffix:
        return None
    return d[:-len(suffix)].rstrip(os.sep) or os.sep


def pom(inv, jvm, name="consumer"):
    """A pom.xml whose direct dependencies are every closure component at its exact
    version (the Maven form of JDT LS's flat classpath), own sources in src/main/java."""
    deps = []
    seen = set()
    for j in inv["jars"]:
        cid = j["component"]
        if cid == inv["root"] or cid in seen:
            continue
        seen.add(cid)
        g, a, v, c = coordinates(cid)
        deps.append(f"    <dependency><groupId>{g}</groupId><artifactId>{a}</artifactId><version>{v}</version>"
                    + (f"<classifier>{c}</classifier>" if c else "") + "</dependency>")
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<project xmlns="http://maven.apache.org/POM/4.0.0">\n'
            '  <modelVersion>4.0.0</modelVersion>\n'
            f'  <groupId>rote15</groupId>\n  <artifactId>{name}</artifactId>\n  <version>0</version>\n'
            '  <packaging>jar</packaging>\n'
            '  <properties>\n'
            f'    <maven.compiler.release>{jvm}</maven.compiler.release>\n'
            '    <project.build.sourceEncoding>UTF-8</project.build.sourceEncoding>\n'
            '  </properties>\n'
            '  <dependencies>\n' + "\n".join(deps) + '\n  </dependencies>\n'
            '</project>\n')


def settings_xml(local_repo):
    return ('<settings xmlns="http://maven.apache.org/SETTINGS/1.0.0">\n'
            f'  <localRepository>{local_repo}</localRepository>\n'
            '  <offline>true</offline>\n'
            '</settings>\n')


def maven_project(proj, inv, clone, log=print):
    """Write pom.xml, copy the own sources to src/main/java, pick the local repository.
    Returns (local repository, number of components outside it)."""
    roots = {}
    for j in inv["jars"]:
        if j["component"] == inv["root"]:
            continue
        r = repo_root(j["file"], j["component"])
        roots[r] = roots.get(r, 0) + 1
    if not roots:
        raise RuntimeError("no dependency jar in the inventory")
    local = max(roots, key=lambda r: (roots[r], r or ""))
    outside = sum(n for r, n in roots.items() if r != local)
    if outside:
        log(f"    {outside} components are not under {common.rel(local)}: Maven offline cannot see them")
    src = proj / "src" / "main" / "java"
    if not src.exists():  # a restart keeps the warm session's project as it is
        shutil.copytree(clone, src, symlinks=True)
        (proj / "pom.xml").write_text(pom(inv, inv["jvm"]))
    return local, outside


# ------------------------------------------------------------------ positions

def src_uri(sources_jar, entry):
    return "jar:file:" + quote(os.path.abspath(str(sources_jar))) + "!/" + entry


def jar_entry_of(uri):
    """(sources jar path, entry) of a jar:file: URI, else None."""
    u = unquote(uri)
    if not u.startswith("jar:file:"):
        return None
    rest = u[len("jar:file:"):]
    if rest.startswith("//"):
        rest = rest[2:]
    if "!/" not in rest:
        return None
    jar, entry = rest.split("!/", 1)
    return os.path.realpath(jar), entry


def cpu_seconds(ps_time):
    """Seconds of a ps TIME field: [[dd-]hh:]mm:ss[.cc]."""
    days, _, rest = ps_time.partition("-") if "-" in ps_time else ("0", "", ps_time)
    parts = rest.split(":")
    secs = 0.0
    for p in parts:
        secs = secs * 60 + float(p)
    return int(days) * 86400 + secs


def tree_cpu(pid):
    """CPU seconds consumed so far by `pid`'s descendants (user + system, from ps)."""
    pids = lsp.descendants(pid)
    if not pids:
        return 0.0
    out = subprocess.run(["ps", "-o", "time=", "-p", ",".join(map(str, pids))], capture_output=True,
                         text=True).stdout
    return sum(cpu_seconds(x.strip()) for x in out.splitlines() if x.strip())


# ------------------------------------------------------------------ session

def session(cfg, run, qs, own, mode, work, log=print):
    from . import baselines
    inv = baselines.jvm_inventory(run)
    kd = kits.kit_dir("jvm", run)
    proj = work / "proj"
    if mode == "restart":
        # The warm session's project, userdir and cachedir (NetBeans's start caches and
        # its index) are reused as they are; `work` is the warm session's directory.
        assert proj.is_dir() and (work / "cachedir").is_dir()
    else:
        proj.mkdir(parents=True)
    local_repo, outside = maven_project(proj, inv, kd / "clone", log)
    env = common.tool_env(work / "home")
    (work / "home" / ".m2").mkdir(parents=True, exist_ok=True)
    (work / "home" / ".m2" / "settings.xml").write_text(settings_xml(local_repo))
    for d in ("userdir", "cachedir"):
        (work / d).mkdir(parents=True, exist_ok=True)
    nb = home(cfg)
    jdk = jdk_home(env)
    units = baselines.unit_map("jvm", run)
    jar_of, sources_of, jar_of_sources = {}, {}, {}
    for j in inv["jars"]:
        jar_of[j["component"]] = os.path.basename(j["file"])
        if j.get("sources"):
            sources_of[j["component"]] = j["sources"]
            jar_of_sources[os.path.realpath(j["sources"])] = os.path.basename(j["file"])
    src_root = proj / "src" / "main" / "java"
    t0 = time.perf_counter()
    cl = lsp.Client(argv(nb, work, jdk), cwd=work, env=env,
                    log=work / f"netbeans{'-restart' if mode == 'restart' else ''}.log",
                    port_pattern=PORT_PATTERN, port_timeout=cfg["run"]["lsp_timeout_s"], start_new_session=True)
    t_port = time.perf_counter() - t0
    cl.request("initialize", {
        "processId": os.getpid(), "rootUri": lsp.uri(proj),
        "workspaceFolders": [{"uri": lsp.uri(proj), "name": "consumer"}],
        "capabilities": {"window": {"workDoneProgress": True},
                         "workspace": {"configuration": True, "symbol": {}, "workspaceFolders": True},
                         "textDocument": {"references": {}, "definition": {}, "hover": {},
                                          "documentSymbol": {"hierarchicalDocumentSymbolSupport": True}}},
        "initializationOptions": {"nbcodeCapabilities": NBCODE_CAPABILITIES}}, timeout=cfg["run"]["lsp_timeout_s"])
    cl.notify("initialized", {})
    opened = {}

    def indexed():
        return any("Indexing completed" in (m.get("message") or "") for m in cl.messages)

    def component(ukey):
        u = units.get(ukey)
        return None if u is None else f"{u['name']}:{u['version']}"

    def open_entry(sources_jar, entry):
        """The entry's lines, opening the document once; None when the jar lacks it."""
        uri = src_uri(sources_jar, entry)
        if uri in opened:
            return uri, opened[uri]
        try:
            with zipfile.ZipFile(sources_jar) as z:
                text = z.read(entry).decode("utf-8", errors="replace")
        except (KeyError, OSError, zipfile.BadZipFile):
            return uri, None
        cl.notify("textDocument/didOpen", {"textDocument": {"uri": uri, "languageId": "java", "version": 1,
                                                            "text": text}})
        opened[uri] = text.split("\n")
        return uri, opened[uri]

    def open_own(f):
        uri = lsp.uri(f)
        if uri not in opened:
            text = Path(f).read_text(encoding="utf-8", errors="replace")
            cl.notify("textDocument/didOpen", {"textDocument": {"uri": uri, "languageId": "java", "version": 1,
                                                                "text": text}})
            opened[uri] = text.split("\n")
        return uri, opened[uri]

    def site_of(uri, line0):
        je = jar_entry_of(uri)
        if je:
            jar = jar_of_sources.get(je[0])
            return ("jar", jar, je[1], line0 + 1) if jar else ("other", je[0], je[1], line0 + 1)
        if uri.startswith("file:"):
            return ("own", baselines.real(lsp.path_of(uri)), line0 + 1)
        return ("other", uri, line0 + 1)

    def refs_from(uri, text, line, col, length):
        ac = baselines.anchor_col(text, col, length)
        if ac is None:
            return None, "anchor line not found"
        d = cl.request("textDocument/definition", {"textDocument": {"uri": uri},
                                                   "position": {"line": line - 1, "character": ac}}, timeout=300)
        if not d:
            return None, "no definition at anchor"
        d = d[0] if isinstance(d, list) else d
        duri = d.get("uri") or d.get("targetUri")
        rng = d.get("range") or d.get("targetSelectionRange")
        je = jar_entry_of(duri)
        if je:
            open_entry(je[0], je[1])   # the server answers on a jar entry only once it is open
        r = cl.request("textDocument/references", {"textDocument": {"uri": duri}, "position": rng["start"],
                                                   "context": {"includeDeclaration": False}}, timeout=900)
        if r is None:
            return None, "no references"
        return {site_of(x["uri"], x["range"]["start"]["line"]) for x in r}, None

    def line_of(lines, n):
        return lines[n - 1] if lines and 0 < n <= len(lines) else None

    attempts = {}
    for q in qs + own:
        if q["op"] == "declaration":
            def a(q=q):
                span = q.get("span") or {}
                cid = component(q["unit"])
                if not span:
                    return False, "Kotlin-level declaration (Kotlin metadata, no Java source position)"
                if cid is None or cid not in jar_of:
                    return False, "no jar for the unit"
                if cid not in sources_of:
                    return False, "no sources jar for the unit"
                uri, lines = open_entry(sources_of[cid], span["file"])
                if lines is None:
                    return False, "declaring file not in the sources jar"
                path = q["path"]
                member = path.split("#", 1)[1].split("(", 1)[0] if "#" in path else None
                if member == "<init>":
                    member = path.split("#")[0].rsplit(".", 1)[-1].split("$")[-1]
                target = member if member else path.split("#")[0].rsplit(".", 1)[-1].split("$")[-1]
                syms = cl.request("textDocument/documentSymbol", {"textDocument": {"uri": uri}}, timeout=300) or []
                want_line = span["begin"][0]
                stack = list(syms)
                while stack:
                    s = stack.pop()
                    stack.extend(s.get("children") or [])
                    nm_ = s.get("name", "").split("(", 1)[0]
                    rng = s.get("selectionRange") or s.get("range") or (s.get("location") or {}).get("range")
                    if rng is None:
                        continue
                    if nm_ == target and abs(rng["start"]["line"] + 1 - want_line) <= 1:
                        h = cl.request("textDocument/hover", {"textDocument": {"uri": uri},
                                                              "position": rng["start"]}, timeout=300)
                        return bool(h and h.get("contents")), "found"
                return False, f"member {member} (line {want_line}) not among the file's symbols ({len(syms)} top-level)"
        elif q["op"] == "prefix":
            def a(q=q):
                want = {select.leaf(h[1]) for h in q["truth"]}
                items = cl.request("workspace/symbol", {"query": q["prefix"]}, timeout=300) or []
                miss = want - {it.get("name", "").split("(", 1)[0] for it in items}
                return not miss, f"{len(miss)} of {len(want)} names missing"
        elif q["op"] == "references":
            def a(q=q):
                sites = set()
                for h in q["truth"]:
                    cid = component(h[0])
                    if cid is None or cid not in jar_of:
                        return False, "no jar for a truth unit"
                    sites.add(("jar", jar_of[cid], h[1], h[2]))
                h = q["truth"][0]
                cid = component(h[0])
                if cid not in sources_of:
                    return False, "no sources jar for the anchor unit"
                uri, lines = open_entry(sources_of[cid], h[1])
                if lines is None:
                    return False, "anchor file not in the sources jar"
                got, err = refs_from(uri, line_of(lines, h[2]), h[2], h[3], h[4])
                if got is None:
                    return False, err
                miss = sites - got
                return not miss, f"{len(miss)} of {len(sites)} sites missing" + (
                    f"; e.g. {sorted(map(str, miss))[0][-90:]} not in {len(got)} results ({sorted(map(str, got))[:1]})"
                    if miss else "")
        else:
            def a(q=q):
                sites = {}
                for k in q["truth"]:
                    f, line, col, ln = k.rsplit(":", 3)
                    p = src_root / f
                    sites[("own", baselines.real(p), int(line))] = (p, int(line), int(col), int(ln))
                f, line, col, ln = next(iter(sites.values()))
                uri, lines = open_own(f)
                got, err = refs_from(uri, line_of(lines, line), line, col, ln)
                if got is None:
                    return False, err
                miss = set(sites) - got
                return not miss, f"{len(miss)} of {len(sites)} sites missing" + (
                    f"; e.g. {sorted(map(str, miss))[0][-90:]} not in {len(got)} results ({sorted(map(str, got))[:1]})"
                    if miss else "")
        attempts[q["id"]] = a

    def is_quiet():
        return indexed() and not cl.busy() and time.perf_counter() - cl.last_activity >= cfg["run"]["quiet_s"]

    res, passes = sessions.drive(cl, attempts, t0, cfg["run"]["quiet_s"], cfg["run"]["lsp_timeout_s"],
                                 is_quiet, lambda qs_, lim: cl.wait_quiet(qs_, lim, is_quiet), log=log)
    t_end = time.perf_counter() - t0
    cpu = tree_cpu(cl.proc.pid)
    cl.shutdown(kill_descendants=True)
    # NetBeans's own log (RepositoryUpdater's "Complete indexing of N source roots took ...
    # (New or modified files: ...)" lines say what a start scanned), kept beside the
    # session's stderr: the userdir is pruned after the session.
    ml = work / "userdir" / "var" / "log" / "messages.log"
    if ml.is_file():
        shutil.copyfile(ml, work / f"netbeans-messages{'-restart' if mode == 'restart' else ''}.log")
    return {"answers": res, "passes": passes, "session_s": t_end, "cpu_s": cpu, "port_s": t_port,
            "indexed": indexed(), "messages": [m.get("message") for m in cl.messages][:20],
            "resolution": "in-session (NetBeans's embedded Maven, offline, local repository)",
            "charges_resolution": False, "local_repository": common.rel(local_repo),
            "components_outside_repository": outside, "netbeans_build": installed_build(nb)}
