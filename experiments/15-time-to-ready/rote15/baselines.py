"""Baselines: stock analyzers over the same projects, the same query set, pinned versions.

| Ecosystem | Analyzer | Session |
| --- | --- | --- |
| Rust | rust-analyzer (00's nightly-2026-10-09 component) over LSP | `cargo metadata`, build scripts and proc macros (rust-analyzer's own `cargo check`), then lazy indexing; dependency symbols searched (`workspace.symbol.search.scope = workspace_and_dependencies`) |
| JVM | Eclipse JDT LS 1.63.0 over LSP | an Eclipse project whose classpath is the resolved closure (jars with their sources jars attached); Maven/Elide resolution is 00's recorded cost |
| JVM (second baseline) | Apache NetBeans 32's Java LSP server over LSP (netbeans.py) | a Maven project listing every closure component at its exact version, resolved offline by NetBeans's embedded Maven from the local repository that holds the jars (that cost is measured in-session); sources jars attached by NetBeans |
| TS | tsserver (00's TypeScript 5.9.3 / 6.0.3) | configured project with the configuration's compiler options over the installed `node_modules` |

**Cold**: the dependency downloads a fresh machine makes are modeled with the
same network model as the Rote client (bytes / bandwidth plus round trips:
one per dependency depth for Cargo's sparse index and for POM resolution, one
for the artifact downloads; npm with a lockfile fetches every tarball in
one), plus the local work the download implies where it is measurable:
rust-analyzer's `cargo metadata` unpacks every `.crate` into an empty
`registry/src` (measured, inside the session); npm's unpack CPU is 00's
recorded `unpack_cpu_s`; Maven's or Elide's resolution CPU is 00's recorded context
CPU. **Warm**: the download cache is populated (Cargo `registry/src` kept from
the cold session; jars and `node_modules` present): no network.

Answers are checked leniently (the tool's answer must contain the ground
truth; positions compared by file and line): declaration = a symbol of that
name at the declaration's file and line, plus non-empty hover/quickinfo (doc
lookup); prefix = every expected name among the symbol search results;
references = definition at the first ground-truth site, then references there,
every ground-truth (file, line) in the result; own = the same anchored at the
consumer's own use. Docs text and columns are not compared.
"""

import json
import os
import re
import shutil
import subprocess
import tarfile
import time
import urllib.request
from collections import Counter
from pathlib import Path

from . import common, kits, lsp, netbeans, select, sessions, snap

BASE = common.BUILD / "baselines"
CARGO_BASE = BASE / "cargo-base"
JDTLS = common.TOOLS / "jdtls"
TOOLCHAIN = "nightly-2026-10-09"
IDENT = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")


# ------------------------------------------------------------------ inventories (download model inputs)

def _depth(nodes, edges, roots):
    memo = {}

    def d(n, stack=()):
        if n in memo:
            return memo[n]
        if n in stack:
            return 0
        best = 0
        for m in edges.get(n, ()):
            best = max(best, 1 + d(m, stack + (n,)))
        memo[n] = best
        return best
    return max((d(r) for r in roots), default=0)


def rust_inventory(run):
    project, config = run.split("/")
    lock = (common.EXP00 / "build" / "projects" / project / "Cargo.lock").read_text()
    import tomllib
    pk = tomllib.loads(lock).get("package", [])
    reg = common.EXP00 / "build" / "cargo-home" / "registry"
    cache = next((reg / "cache").iterdir())
    index = next((reg / "index").iterdir()) / ".cache"
    crates, crate_bytes, index_bytes = 0, 0, 0
    names = {}
    for p in pk:
        if "registry+" not in (p.get("source") or ""):
            continue
        names.setdefault(p["name"], []).append(p["version"])
        f = cache / f"{p['name']}-{p['version']}.crate"
        if f.is_file():
            crates += 1
            crate_bytes += f.stat().st_size
    for n in names:
        ln = n.lower()
        sub = (f"{len(ln)}/{ln}" if len(ln) <= 2 else f"3/{ln[0]}/{ln}" if len(ln) == 3
               else f"{ln[:2]}/{ln[2:4]}/{ln}")
        f = index / sub
        if f.is_file():
            index_bytes += f.stat().st_size
    edges = {}
    for p in pk:
        key = p["name"]
        edges[key] = [d.split(" ")[0] for d in p.get("dependencies", [])]
    roots = [p["name"] for p in pk if "source" not in p]
    depth = _depth(set(edges), edges, roots)
    return {"crates": crates, "crate_bytes": crate_bytes, "index_files": len(names),
            "index_bytes": index_bytes, "lock_depth": depth, "rtts": depth + 1,
            "bytes": crate_bytes + index_bytes,
            "note": "index bytes are Cargo's cached index entries (a proxy for the sparse-index responses)"}


def jvm_inventory(run):
    project, config = run.split("/")
    rdir = common.EXP00 / "jvm" / "build" / "runs" / project / config
    res = common.load_json(rdir / "resolution.json")
    comps = res["components"]
    jar_bytes = src_bytes = pom_bytes = 0
    jars = []
    for cid, c in comps.items():
        for a in c.get("artifacts") or ():
            f = Path(a["file"])
            if f.is_file():
                jar_bytes += f.stat().st_size
                jars.append({"file": str(f), "sources": (c.get("sources") or {}).get("file"),
                             "component": cid, "name": a["name"]})
        s = (c.get("sources") or {}).get("file")
        if s and Path(s).is_file():
            src_bytes += Path(s).stat().st_size
        # The POM next to the jar (Maven layout, in Maven's or Elide's local repository).
        for a in c.get("artifacts") or ():
            vdir = Path(a["file"]).parent
            if vdir.is_dir():
                for meta in vdir.glob("*.pom"):
                    pom_bytes += meta.stat().st_size
            break
    edges = {cid: c.get("deps") or [] for cid, c in comps.items()}
    depth = _depth(set(edges), edges, [res["root"]])
    run_json = common.load_json(rdir / "run.json")
    ctx = run_json.get("context") or {}
    return {"jar_bytes": jar_bytes, "sources_bytes": src_bytes, "pom_bytes": pom_bytes,
            "bytes": jar_bytes + src_bytes + pom_bytes, "components": len(comps),
            "graph_depth": depth, "rtts": depth + 1, "jars": jars,
            "resolution_cpu_s": (ctx.get("user_s") or 0) + (ctx.get("sys_s") or 0),
            "resolution_wall_s": ctx.get("wall_s"), "jvm": run_json["jvm"], "root": res["root"],
            "root_sources": (comps[res["root"]].get("sources") or {}).get("file")}


def ts_inventory(run):
    pid, cid = run.split("/")
    inst = common.load_json(common.EXP00 / "ts" / "build" / "projects" / pid / "install.json")
    pk = [p for p in inst["packages"] if p.get("kind") == "registry" and not p.get("refused")]
    nm = common.EXP00 / "ts" / "build" / "projects" / pid / "node_modules"
    type_bytes = 0
    for root, _, files in os.walk(nm):
        for f in files:
            if f.endswith((".d.ts", ".d.mts", ".d.cts")) or f == "package.json":
                try:
                    type_bytes += os.lstat(os.path.join(root, f)).st_size
                except OSError:
                    pass
    return {"tarballs": len(pk), "bytes": sum(p.get("tarball_bytes") or 0 for p in pk), "rtts": 1,
            "unpack_cpu_s": inst.get("unpack_cpu_s"), "download_wall_s_00": inst.get("download_wall_s"),
            "node_modules_type_input_bytes": type_bytes}


def reference_00(eco, run):
    """00's full local extraction for the same configuration (reported for reference, not a TTR)."""
    project, config = run.split("/")
    if eco == "rust":
        m = snap.iface_modules()
        b = m["rust"].baseline(m["rust_plan"].plan(project, config))
        return {"what": "rustdoc full extraction: dependency rustc metadata builds + build scripts "
                        "(00's records), own crates' rustdoc", **b}
    base = {"jvm": common.EXP00 / "jvm" / "build", "ts": common.EXP00 / "ts" / "build"}[eco]
    d = common.load_json(base / "facts" / project / config / "units.json")
    units = [u for u in d["units"] if (u.get("package") or {}).get("kind") == "registry"]
    if eco == "jvm":
        cf = sum(u.get("classfacts_cpu_s") or 0 for u in units)
        dl = sum(u.get("doclet_cpu_s") or 0 for u in units)
        rf = sum(u.get("refs_cpu_s") or 0 for u in units)
        return {"what": "local class-file facts (ClassFacts) + javadoc doclet + javac references over every "
                        "closure jar (00)", "classfacts_cpu_s": cf, "doclet_cpu_s": dl, "refs_cpu_s": rf,
                "dependency_cpu_s": cf + dl + rf, "units": len(units)}
    return {"what": "TypeScript compiler API over every dependency unit (00)",
            "dependency_cpu_s": sum(u.get("cpu_s") or 0 for u in units), "units": len(units)}


INVENTORY = {"rust": rust_inventory, "jvm": jvm_inventory, "ts": ts_inventory}


# ------------------------------------------------------------------ unit maps (ground truth -> files)

def unit_map(eco, run):
    project, config = run.split("/")
    base = {"rust": common.EXP00 / "build", "jvm": common.EXP00 / "jvm" / "build",
            "ts": common.EXP00 / "ts" / "build"}[eco]
    d = common.load_json(base / "facts" / project / config / "units.json")
    out = {}
    for u in d["units"]:
        p = u.get("package") or {}
        if p.get("kind") != "registry":
            continue
        out[u["key"]] = {"name": p.get("name"), "version": p.get("version"), "path": p.get("path"),
                         "crate": u.get("crate"), "file": u.get("file")}
    return out


# ------------------------------------------------------------------ build side

def jdtls_install(cfg, log=print):
    t = cfg["tools"]
    dest = JDTLS / t["jdtls_version"]
    if (dest / ".complete").is_file():
        return dest
    tar = JDTLS / f"jdt-language-server-{t['jdtls_version']}.tar.gz"
    tar.parent.mkdir(parents=True, exist_ok=True)
    if not tar.is_file() or common.sha(tar.read_bytes()) != t["jdtls_sha256"]:
        log(f"  downloading JDT LS {t['jdtls_version']} from download.eclipse.org")
        req = urllib.request.Request(t["jdtls_url"], headers={"User-Agent": "rote-experiments"})
        with urllib.request.urlopen(req, timeout=300) as r:
            data = r.read()
        if common.sha(data) != t["jdtls_sha256"]:
            raise SystemExit("JDT LS download: sha256 mismatch")
        tar.write_bytes(data)
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    with tarfile.open(tar) as tf:
        tf.extractall(dest, filter="data")
    (dest / ".complete").write_text(t["jdtls_sha256"])
    return dest


def cargo_base():
    """Copy-on-write clones of 00's Cargo index and .crate cache (the 'downloaded' state)."""
    if (CARGO_BASE / ".complete").is_file():
        return CARGO_BASE
    if CARGO_BASE.exists():
        shutil.rmtree(CARGO_BASE)
    (CARGO_BASE / "registry").mkdir(parents=True)
    for d in ("index", "cache"):
        subprocess.run(["cp", "-c", "-R", str(common.EXP00 / "build" / "cargo-home" / "registry" / d),
                        str(CARGO_BASE / "registry" / d)], check=True)
    (CARGO_BASE / ".complete").write_text("")
    return CARGO_BASE


def build(cfg, ecos, runs, log=print):
    BASE.mkdir(parents=True, exist_ok=True)
    inv = {}
    for eco in ecos:
        inv[eco] = {run: {**INVENTORY[eco](run), "reference_00": reference_00(eco, run)} for run in runs[eco]}
        for run, v in inv[eco].items():
            log(f"  baseline inventory {eco} {run}: {v['bytes'] / 2**20:.1f} MiB, {v['rtts']} round trips")
        common.save_json(BASE / f"inventory-{eco}.json", inv[eco])
    if "rust" in ecos:
        cargo_base()
    if "jvm" in ecos:
        jdtls_install(cfg, log)
        nb = netbeans.install(cfg, log)
        log(f"  NetBeans {netbeans.installed_build(nb)} at {common.rel(nb)}")


# ------------------------------------------------------------------ positions

def read_line(path, line):
    try:
        with open(path, encoding="utf-8", errors="replace") as h:
            for i, text in enumerate(h, 1):
                if i == line:
                    return text.rstrip("\n")
    except OSError:
        return None
    return None


def anchor_col(text, col, length):
    """0-based character column of the last identifier inside a recorded (col, len) span.

    Ground-truth columns are 0-based in some facts and 1-based in others; the
    candidate whose span holds an identifier wins.
    """
    if text is None:
        return None
    for c in (col, col - 1):
        if c < 0 or c >= len(text):
            continue
        seg = text[c:c + max(1, length)]
        ids = list(IDENT.finditer(seg))
        if ids:
            m = ids[-1]
            return c + m.start()
    return max(0, min(col, len(text) - 1))


def real(p):
    return os.path.realpath(p)


# ------------------------------------------------------------------ TypeScript: tsserver

def ts_session(cfg, run, qs, own, mode, work, log=print):
    pid, cid = run.split("/")
    m = snap.iface_modules()
    its, src = m["ts"], m["ts_sources"]
    kd = kits.kit_dir("ts", run)
    kit = common.load_json(kd / "kit.json")
    proj = work / "proj"
    shutil.copytree(kd / "clone", proj, symlinks=True)
    nm = common.EXP00 / "ts" / "build" / "projects" / pid / "node_modules"
    nm_link = proj / "node_modules"
    if nm_link.exists() or nm_link.is_symlink():
        shutil.rmtree(nm_link, ignore_errors=True) if nm_link.is_dir() and not nm_link.is_symlink() \
            else nm_link.unlink()
    nm_link.symlink_to(nm)
    own_files = kit["request"]["own"]
    # The configuration's compiler options over the consumer's own files (00's corpus
    # defines each configuration by its options; the repository's tsconfig is replaced).
    (proj / "tsconfig.json").write_text(json.dumps(
        {"compilerOptions": {**kit["options"], "noEmit": True}, "files": own_files}, indent=1))
    tsdir = its.compiler(kit["typescript"])
    node = its.node()
    env = common.tool_env(work / "home")
    units = unit_map("ts", run)
    t0 = time.perf_counter()
    c0 = sessions.children_cpu()
    srv = sessions.TsServer([node, str(tsdir / "lib" / "tsserver.js"), "--disableAutomaticTypingAcquisition",
                             "--suppressDiagnosticEvents"], proj, env, work / "tsserver.log")
    first = str(proj / own_files[0])
    srv.notify("open", {"file": first, "projectRootPath": str(proj)})
    info = srv.request("projectInfo", {"file": first, "needFileNameList": True}, timeout=900)
    t_loaded = time.perf_counter() - t0
    opened = {first}

    def ensure_open(f):
        if f not in opened:
            srv.notify("open", {"file": f})
            opened.add(f)

    def pkg_dir(ukey):
        u = units.get(ukey)
        return None if u is None or not u.get("path") else nm / u["path"][len("node_modules/"):]

    def site_key(f, line):
        return (real(f), line)

    def refs_from(f, line, col, length):
        ensure_open(str(f))
        ac = anchor_col(read_line(f, line), col, length)
        if ac is None:
            return None, "anchor line not found"
        d = srv.request("definition", {"file": str(f), "line": line, "offset": ac + 1})
        if not d:
            return None, "no definition at anchor"
        dd = d[0]
        ensure_open(dd["file"])
        r = srv.request("references", {"file": dd["file"], "line": dd["start"]["line"],
                                       "offset": dd["start"]["offset"]}, timeout=900)
        if not r:
            return None, "no references"
        return {site_key(x["file"], x["start"]["line"]) for x in r.get("refs", [])}, None

    attempts = {}
    for q in qs + own:
        if q["op"] == "declaration":
            def a(q=q):
                span = q.get("span") or {}
                d = pkg_dir(q["unit"])
                if d is None or not span:
                    return False, "no file for the unit"
                want = real(d / span["file"])
                b, e = span["begin"][0], (span.get("end") or span["begin"])[0]
                nm_ = select.leaf(q["path"]).split(".")[-1]
                items = srv.request("navto", {"searchValue": nm_, "file": first, "maxResultCount": 5000}) or []
                for it in items:
                    if it.get("name") == nm_ and real(it["file"]) == want and b <= it["start"]["line"] <= e:
                        ensure_open(it["file"])
                        # navto's start can be the declaration's first keyword: hover the name.
                        text = read_line(it["file"], it["start"]["line"]) or ""
                        k = text.find(nm_, it["start"]["offset"] - 1)
                        off = (k + 1) if k >= 0 else it["start"]["offset"]
                        qi = srv.request("quickinfo", {"file": it["file"], "line": it["start"]["line"],
                                                       "offset": off})
                        ok = bool(qi and (qi.get("displayString") or qi.get("documentation")))
                        return ok, "found" if ok else f"found; quickinfo failed: {srv.last_error}"
                return False, f"not among {len(items)} navto results"
        elif q["op"] == "prefix":
            def a(q=q):
                want = {select.leaf(h[1]) for h in q["truth"]}
                items = srv.request("navto", {"searchValue": q["prefix"], "file": first,
                                              "maxResultCount": 100000}) or []
                got = {it.get("name") for it in items}
                miss = want - got
                return not miss, f"{len(miss)} of {len(want)} names missing"
        elif q["op"] == "references":
            def a(q=q):
                sites = set()
                for h in q["truth"]:
                    d = pkg_dir(h[0])
                    if d is None:
                        return False, "no file for a truth unit"
                    sites.add(site_key(d / h[1], h[2]))
                h = q["truth"][0]
                got, err = refs_from(pkg_dir(h[0]) / h[1], h[2], h[3], h[4])
                if got is None:
                    return False, err
                miss = sites - got
                return not miss, f"{len(miss)} of {len(sites)} sites missing" + (f"; e.g. {sorted(map(str, miss))[0][-90:]} not in {len(got)} results ({sorted(map(str, got))[:1]})" if miss else "")
        else:
            def a(q=q):
                sites = {}
                for k in q["truth"]:
                    f, line, col, ln = k.rsplit(":", 3)
                    sites[site_key(proj / f, int(line))] = (proj / f, int(line), int(col), int(ln))
                f, line, col, ln = next(iter(sites.values()))
                got, err = refs_from(f, line, col, ln)
                if got is None:
                    return False, err
                miss = set(sites) - got
                return not miss, f"{len(miss)} of {len(sites)} sites missing" + (f"; e.g. {sorted(map(str, miss))[0][-90:]} not in {len(got)} results ({sorted(map(str, got))[:1]})" if miss else "")
        attempts[q["id"]] = a
    res, passes = sessions.drive(srv, attempts, t0, cfg["run"]["quiet_s"], cfg["run"]["lsp_timeout_s"],
                                 lambda: True, lambda *a: None)
    t_end = time.perf_counter() - t0
    srv.shutdown()
    cpu = sessions.children_cpu() - c0
    return {"answers": res, "passes": passes, "project_loaded_s": t_loaded, "session_s": t_end,
            "cpu_s": cpu, "program_files": len((info or {}).get("fileNames") or [])}


# ------------------------------------------------------------------ Rust: rust-analyzer

def ra_session(cfg, run, qs, own, mode, work, log=print):
    kd = kits.kit_dir("rust", run)
    proj = work / "proj"
    shutil.copytree(kd / "clone", proj, symlinks=True)
    base = cargo_base()
    ch = work / "cargo-home"
    (ch / "registry").mkdir(parents=True)
    for d in ("index", "cache"):
        (ch / "registry" / d).symlink_to(base / "registry" / d)
    warm_src = BASE / "rust-src" / run.replace("/", "__")
    if mode == "warm":
        if not warm_src.is_dir():
            raise RuntimeError("warm session before a cold one")
        (ch / "registry" / "src").symlink_to(warm_src)
    rustup_home = Path(os.environ.get("RUSTUP_HOME") or Path.home() / ".rustup")
    tc = rustup_home / "toolchains" / f"{TOOLCHAIN}-aarch64-apple-darwin"
    env = common.tool_env(work / "home", RUSTUP_TOOLCHAIN=TOOLCHAIN, RUSTUP_HOME=rustup_home,
                          CARGO_HOME=ch, CARGO_NET_OFFLINE="true", CARGO_TARGET_DIR=work / "target")
    env["PATH"] = f"{tc / 'bin'}:/usr/bin:/bin:/usr/sbin:/sbin"
    settings = {"rust-analyzer": {
        "workspace": {"symbol": {"search": {"scope": "workspace_and_dependencies", "kind": "all_symbols",
                                            "limit": 100000}}},
        "cachePriming": {"enable": False}, "cargo": {"sysrootQueryMetadata": "none"},
        "checkOnSave": False}}
    units = unit_map("rust", run)
    t0 = time.perf_counter()
    c0 = sessions.children_cpu()
    cl = lsp.Client([str(tc / "bin" / "rust-analyzer")], cwd=proj, env=env, log=work / "ra.log",
                    settings=settings)
    cl.request("initialize", {
        "processId": os.getpid(), "rootUri": lsp.uri(proj),
        "capabilities": {"window": {"workDoneProgress": True},
                         "experimental": {"serverStatusNotification": True},
                         "workspace": {"configuration": True, "symbol": {}},
                         "textDocument": {"references": {}, "definition": {}, "hover": {}}},
        "initializationOptions": settings["rust-analyzer"]})
    cl.notify("initialized", {})
    src_root = ch / "registry" / "src"

    def crate_dir(ukey):
        u = units.get(ukey)
        if u is None:
            return None
        hits = list(src_root.glob(f"*/{u['name']}-{u['version']}"))
        return hits[0] if hits else None

    def find_file(cdir, rel):
        for c in (cdir / "src" / rel, cdir / rel):
            if c.is_file():
                return c
        found = [p for p in cdir.rglob(Path(rel).name) if str(p).endswith("/" + rel)]
        return found[0] if found else None

    def refs_from(f, line, col, length):
        ac = anchor_col(read_line(f, line), col, length)
        if ac is None:
            return None, "anchor line not found"
        pos = {"line": line - 1, "character": ac}
        d = cl.request("textDocument/definition", {"textDocument": {"uri": lsp.uri(f)}, "position": pos},
                       timeout=300)
        if not d:
            return None, "no definition at anchor"
        d = d[0] if isinstance(d, list) else d
        loc_uri = d.get("targetUri") or d.get("uri")
        rng = d.get("targetSelectionRange") or d.get("range")
        r = cl.request("textDocument/references", {"textDocument": {"uri": loc_uri}, "position": rng["start"],
                                                   "context": {"includeDeclaration": False}}, timeout=900)
        if r is None:
            return None, "no references"
        return {(real(lsp.path_of(x["uri"])), x["range"]["start"]["line"] + 1) for x in r}, None

    def is_quiet():
        return bool(cl.status.get("quiescent")) and not cl.busy() and \
            time.perf_counter() - cl.last_activity >= cfg["run"]["quiet_s"]

    attempts = {}
    for q in qs + own:
        if q["op"] == "declaration":
            def a(q=q):
                span = q.get("span") or {}
                if not span:
                    return False, "no span"
                f = span["file"]
                if f.startswith("$REGISTRY/"):
                    f = str(src_root / f[len("$REGISTRY/"):])
                want = real(f)
                b, e = span["begin"][0], (span.get("end") or span["begin"])[0]
                nm_ = select.leaf(q["path"])
                items = cl.request("workspace/symbol", {"query": nm_}, timeout=300) or []
                for it in items:
                    loc = it.get("location") or {}
                    if it.get("name") != nm_ or "range" not in loc:
                        continue
                    ln = loc["range"]["start"]["line"] + 1
                    if real(lsp.path_of(loc["uri"])) == want and b <= ln <= e:
                        h = cl.request("textDocument/hover", {"textDocument": {"uri": loc["uri"]},
                                                              "position": loc["range"]["start"]}, timeout=300)
                        return bool(h and h.get("contents")), "found"
                return False, f"not among {len(items)} symbol results"
        elif q["op"] == "prefix":
            def a(q=q):
                want = {select.leaf(h[1]) for h in q["truth"]}
                items = cl.request("workspace/symbol", {"query": q["prefix"]}, timeout=300) or []
                miss = want - {it.get("name") for it in items}
                return not miss, f"{len(miss)} of {len(want)} names missing"
        elif q["op"] == "references":
            def a(q=q):
                sites, anchor = set(), None
                for h in q["truth"]:
                    cdir = crate_dir(h[0])
                    f = find_file(cdir, h[1]) if cdir else None
                    if f is None:
                        return False, "truth file not in the registry sources"
                    sites.add((real(f), h[2]))
                    anchor = anchor or (f, h[2], h[3], h[4])
                got, err = refs_from(*anchor)
                if got is None:
                    return False, err
                miss = sites - got
                return not miss, f"{len(miss)} of {len(sites)} sites missing" + (f"; e.g. {sorted(map(str, miss))[0][-90:]} not in {len(got)} results ({sorted(map(str, got))[:1]})" if miss else "")
        else:
            def a(q=q):
                sites = {}
                for k in q["truth"]:
                    f, line, col, ln = k.rsplit(":", 3)
                    sites[(real(proj / f), int(line))] = (proj / f, int(line), int(col), int(ln))
                got, err = refs_from(*next(iter(sites.values())))
                if got is None:
                    return False, err
                miss = set(sites) - got
                return not miss, f"{len(miss)} of {len(sites)} sites missing" + (f"; e.g. {sorted(map(str, miss))[0][-90:]} not in {len(got)} results ({sorted(map(str, got))[:1]})" if miss else "")
        attempts[q["id"]] = a
    res, passes = sessions.drive(cl, attempts, t0, cfg["run"]["quiet_s"], cfg["run"]["lsp_timeout_s"],
                                 is_quiet, lambda qs_, lim: cl.wait_quiet(qs_, lim, is_quiet), log=log)
    t_end = time.perf_counter() - t0
    cl.shutdown()
    cpu = sessions.children_cpu() - c0
    if mode == "cold":
        real_src = ch / "registry" / "src"
        if warm_src.exists():
            shutil.rmtree(warm_src)
        warm_src.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(real_src), str(warm_src))
    return {"answers": res, "passes": passes, "session_s": t_end, "cpu_s": cpu}


# ------------------------------------------------------------------ JVM: Eclipse JDT LS

JDT_URI = re.compile(r"^jdt://contents/([^/]+)/(.*?)/([^/?]+)\.(?:class|java)$")


def jdt_class_of(uri):
    """(jar file name, 'pkg/Outer') of a jdt:// class-file URI, or None."""
    from urllib.parse import unquote
    m = JDT_URI.match(unquote(uri).split("?", 1)[0])
    if not m:
        return None
    jar, pkg, cls = m.group(1), m.group(2), m.group(3).split("$")[0]
    return jar, f"{pkg.replace('.', '/')}/{cls}" if pkg else cls


def eclipse_project(proj, inv):
    """.project, .classpath and compiler settings for the resolved closure (sources attached)."""
    (proj / ".project").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n<projectDescription><name>consumer</name><comment></comment>'
        '<projects></projects><buildSpec><buildCommand><name>org.eclipse.jdt.core.javabuilder</name>'
        '<arguments></arguments></buildCommand></buildSpec><natures><nature>org.eclipse.jdt.core.javanature'
        '</nature></natures></projectDescription>\n')
    entries = ['<classpathentry kind="src" path=""/>',
               f'<classpathentry kind="con" path="org.eclipse.jdt.launching.JRE_CONTAINER"/>']
    for j in inv["jars"]:
        if j["component"] == inv["root"]:
            continue
        s = f' sourcepath="{j["sources"]}"' if j.get("sources") else ""
        entries.append(f'<classpathentry kind="lib" path="{j["file"]}"{s}/>')
    entries.append('<classpathentry kind="output" path="bin"/>')
    (proj / ".classpath").write_text('<?xml version="1.0" encoding="UTF-8"?>\n<classpath>\n'
                                     + "\n".join(entries) + "\n</classpath>\n")
    st = proj / ".settings"
    st.mkdir(exist_ok=True)
    n = inv["jvm"]
    (st / "org.eclipse.jdt.core.prefs").write_text(
        "eclipse.preferences.version=1\n"
        f"org.eclipse.jdt.core.compiler.codegen.targetPlatform={n}\n"
        f"org.eclipse.jdt.core.compiler.compliance={n}\norg.eclipse.jdt.core.compiler.source={n}\n"
        "org.eclipse.jdt.core.compiler.release=enabled\n")


def jdt_session(cfg, run, qs, own, mode, work, log=print):
    inv = jvm_inventory(run)
    kd = kits.kit_dir("jvm", run)
    proj = work / "proj"
    if mode == "restart":
        # The warm session's project, configuration area and workspace data (its index)
        # are reused as they are; `work` is the warm session's directory.
        assert proj.is_dir() and (work / "jdtls-data").is_dir()
    else:
        shutil.copytree(kd / "clone", proj, symlinks=True)
        eclipse_project(proj, inv)
    home = jdtls_install(cfg)
    conf = work / "jdtls-config"
    if not conf.is_dir():
        shutil.copytree(home / "config_mac_arm", conf)
    launcher = next((home / "plugins").glob("org.eclipse.equinox.launcher_*.jar"))
    env = common.tool_env(work / "home")
    java = shutil.which("java", path=env["PATH"])
    argv = [java, "-Declipse.application=org.eclipse.jdt.ls.core.id1", "-Dosgi.bundles.defaultStartLevel=4",
            "-Declipse.product=org.eclipse.jdt.ls.core.product", "-Dlog.level=ALL", "-Xmx2G",
            "--add-modules=ALL-SYSTEM", "--add-opens", "java.base/java.util=ALL-UNNAMED",
            "--add-opens", "java.base/java.lang=ALL-UNNAMED", "-jar", str(launcher),
            "-configuration", str(conf), "-data", str(work / "jdtls-data")]
    settings = {"java": {"import": {"gradle": {"enabled": False}, "maven": {"enabled": False},
                                    "exclusions": []},
                         "autobuild": {"enabled": False}, "maxConcurrentBuilds": 1,
                         "symbols": {"includeSourceMethodDeclarations": True},
                         "references": {"includeDecompiledSources": True},
                         "configuration": {"updateBuildConfiguration": "disabled"},
                         "sharedIndexes": {"enabled": "off"}}}
    units = unit_map("jvm", run)
    jar_of = {}
    for j in inv["jars"]:
        jar_of[j["component"]] = os.path.basename(j["file"])
    t0 = time.perf_counter()
    c0 = sessions.children_cpu()
    cl = lsp.Client(argv, cwd=work, env=env, log=work / f"jdtls{'-restart' if mode == 'restart' else ''}.log",
                    settings=settings)
    cl.request("initialize", {
        "processId": os.getpid(), "rootUri": lsp.uri(proj), "workspaceFolders": [{"uri": lsp.uri(proj),
                                                                                  "name": "consumer"}],
        "capabilities": {"window": {"workDoneProgress": True},
                         "workspace": {"configuration": True, "symbol": {}, "workspaceFolders": True},
                         "textDocument": {"references": {}, "definition": {}, "hover": {},
                                          "documentSymbol": {"hierarchicalDocumentSymbolSupport": True}}},
        "initializationOptions": {"settings": settings, "bundles": [],
                                  "extendedClientCapabilities": {"classFileContentsSupport": True,
                                                                 "progressReportProvider": True}}}, timeout=900)
    cl.notify("initialized", {})

    def started():
        return bool(cl.status_types & {"Started", "ServiceReady"})

    def jar_name(ukey):
        u = units.get(ukey)
        if u is None:
            return None
        cid = f"{u['name']}:{u['version']}"
        return jar_of.get(cid)

    def class_uri(jar, cls_path):
        simple = cls_path.rsplit("/", 1)[-1]
        pkg = cls_path.rsplit("/", 1)[0].replace("/", ".") if "/" in cls_path else ""
        items = cl.request("workspace/symbol", {"query": simple}, timeout=300) or []
        for it in items:
            loc = it.get("location") or {}
            got = jdt_class_of(loc.get("uri", ""))
            if got and got[0] == jar and got[1] == cls_path:
                return loc["uri"]
            if it.get("name") == simple and it.get("containerName") == pkg and \
                    got and got[0] == jar:
                return loc["uri"]
        if os.environ.get("ROTE15_TRACE"):
            print("      class_uri miss", jar, cls_path, [(it.get("name"), it.get("containerName"),
                  jdt_class_of((it.get("location") or {}).get("uri", ""))) for it in items[:2]], flush=True)
        return None

    def site_of(uri, line0):
        c = jdt_class_of(uri)
        if c:
            return ("jar", c[0], c[1] + ".java", line0 + 1)
        return ("own", real(lsp.path_of(uri)), line0 + 1)

    def refs_from(uri, text, line, col, length):
        ac = anchor_col(text, col, length)
        if ac is None:
            return None, "anchor line not found"
        d = cl.request("textDocument/definition", {"textDocument": {"uri": uri},
                                                   "position": {"line": line - 1, "character": ac}},
                       timeout=300)
        if not d:
            return None, "no definition at anchor"
        d = d[0] if isinstance(d, list) else d
        r = cl.request("textDocument/references", {"textDocument": {"uri": d.get("uri") or d.get("targetUri")},
                                                   "position": (d.get("range") or d.get("targetSelectionRange"))["start"],
                                                   "context": {"includeDeclaration": False}}, timeout=900)
        if r is None:
            return None, "no references"
        return {site_of(x["uri"], x["range"]["start"]["line"]) for x in r}, None

    def class_text(uri, line):
        t = cl.request("java/classFileContents", {"uri": uri}, timeout=300)
        if not t:
            return None
        lines = t.split("\n")
        return lines[line - 1] if 0 < line <= len(lines) else None

    attempts = {}
    for q in qs + own:
        if q["op"] == "declaration":
            def a(q=q):
                span = q.get("span") or {}
                jar = jar_name(q["unit"])
                if not span:
                    return False, "Kotlin-level declaration (Kotlin metadata, no Java source position)"
                if not jar:
                    return False, "no jar for the unit"
                cls_path = span["file"][:-len(".java")] if span["file"].endswith(".java") else span["file"]
                uri = class_uri(jar, cls_path)
                if uri is None:
                    return False, "class not found by workspace/symbol"
                path = q["path"]
                member = path.split("#", 1)[1].split("(", 1)[0] if "#" in path else None
                if member == "<init>":   # constructors are named after their class
                    member = path.split("#")[0].rsplit(".", 1)[-1].split("$")[-1]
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
                    target = member if member else path.split("#")[0].rsplit(".", 1)[-1].split("$")[-1]
                    if nm_ == target and abs(rng["start"]["line"] + 1 - want_line) <= 1:
                        h = cl.request("textDocument/hover", {"textDocument": {"uri": uri},
                                                              "position": rng["start"]}, timeout=300)
                        return bool(h and h.get("contents")), "found"
                return False, f"member {member} (line {want_line}) not among the class's symbols"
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
                    jar = jar_name(h[0])
                    if jar is None:
                        return False, "no jar for a truth unit"
                    sites.add(("jar", jar, h[1], h[2]))
                h = q["truth"][0]
                uri = class_uri(jar_name(h[0]), h[1][:-len(".java")])
                if uri is None:
                    return False, "anchor class not found"
                got, err = refs_from(uri, class_text(uri, h[2]), h[2], h[3], h[4])
                if got is None:
                    return False, err
                miss = sites - got
                return not miss, f"{len(miss)} of {len(sites)} sites missing" + (f"; e.g. {sorted(map(str, miss))[0][-90:]} not in {len(got)} results ({sorted(map(str, got))[:1]})" if miss else "")
        else:
            def a(q=q):
                sites = {}
                for k in q["truth"]:
                    f, line, col, ln = k.rsplit(":", 3)
                    sites[("own", real(proj / f), int(line))] = (proj / f, int(line), int(col), int(ln))
                f, line, col, ln = next(iter(sites.values()))
                got, err = refs_from(lsp.uri(f), read_line(f, line), line, col, ln)
                if got is None:
                    return False, err
                miss = set(sites) - got
                return not miss, f"{len(miss)} of {len(sites)} sites missing" + (f"; e.g. {sorted(map(str, miss))[0][-90:]} not in {len(got)} results ({sorted(map(str, got))[:1]})" if miss else "")
        attempts[q["id"]] = a

    def is_quiet():
        return started() and not cl.busy() and time.perf_counter() - cl.last_activity >= cfg["run"]["quiet_s"]

    res, passes = sessions.drive(cl, attempts, t0, cfg["run"]["quiet_s"], cfg["run"]["lsp_timeout_s"],
                                 is_quiet, lambda qs_, lim: cl.wait_quiet(qs_, lim, is_quiet), log=log)
    t_end = time.perf_counter() - t0
    cl.shutdown()
    cpu = sessions.children_cpu() - c0
    return {"answers": res, "passes": passes, "session_s": t_end, "cpu_s": cpu,
            "status": cl.status}


SESSION = {"ts": ts_session, "rust": ra_session, "jvm": jdt_session}
# Further baselines per ecosystem, reported beside the primary one (the gates use the primary).
EXTRA = {"jvm": {"netbeans": netbeans.session}}
EXTRA_LABEL = {"netbeans": "NetBeans LSP"}


def kotlin_consumer(eco, run):
    if eco != "jvm":
        return False
    kit = kits.kit_dir("jvm", run) / "kit.json"
    return kit.is_file() and json.loads(kit.read_text()).get("language") == "kotlin"


# Ecosystems whose language servers keep an index on disk between starts (JDT LS's
# workspace data, NetBeans's cachedir/userdir): after the warm session, a "restart"
# session starts the server again over the same project, caches and index (the
# "Restart" case of https://wiki.apidesign.org/wiki/Startup: application caches
# persisted, OS I/O cache warm; cold and warm are its "post-install initial launch").
# rust-analyzer and tsserver persist nothing: a restart would be the warm session again.
RESTART = {"jvm"}


def run_sessions(cfg, eco, run, qs, own, session, label, workname, log=print):
    """Cold, warm and (RESTART ecosystems) restart over the warm session's state, `repetitions`
    times; the session's work directory is pruned after each."""
    out = []

    def one(mode, rep, work):
        r = session(cfg, run, qs, own, mode, work, log)
        r.update(mode=mode, rep=rep)
        n = sum(1 for v in r["answers"].values() if v["t"] is not None)
        ts_ = [v["t"] for v in r["answers"].values() if v["t"] is not None]
        log(f"  {label} {eco} {run} {mode} rep {rep}: answered {n}/{len(r['answers'])}, "
            f"last answer {max(ts_) if ts_ else float('nan'):.1f} s, session {r['session_s']:.1f} s, "
            f"CPU {r['cpu_s']:.1f} s")
        out.append(r)

    for rep in range(cfg["run"]["repetitions"]):
        for mode in ("cold", "warm"):
            work = common.WORK / workname / eco / run.replace("/", "__") / mode
            if work.exists():
                shutil.rmtree(work)
            work.mkdir(parents=True)
            one(mode, rep, work)
            if mode == "warm" and eco in RESTART:
                one("restart", rep, work)
            for p in ("proj", "target", "jdtls-data", "jdtls-config", "userdir", "cachedir"):
                shutil.rmtree(work / p, ignore_errors=True)
            if eco == "rust":
                shutil.rmtree(work / "cargo-home", ignore_errors=True)
    return out


def run_config(cfg, eco, run, qs, own, log=print):
    if kotlin_consumer(eco, run):
        # JDT LS has no Kotlin front end: it cannot open the consumer's own .kt files, and sees
        # Kotlin libraries at the JVM level only. A Kotlin language server baseline is unmeasured.
        log(f"  baseline {eco} {run}: unmeasured (Kotlin consumer; JDT LS cannot analyse Kotlin sources)")
        return None
    return run_sessions(cfg, eco, run, qs, own, SESSION[eco], "baseline", "baseline", log)


def run_extras(cfg, eco, run, qs, own, log=print, only=None):
    """The ecosystem's further baselines (EXTRA): name -> runs (None when unmeasured)."""
    out = {}
    for name, session in EXTRA.get(eco, {}).items():
        if only is not None and name not in only:
            continue
        if kotlin_consumer(eco, run):
            # NetBeans has no Kotlin front end either.
            log(f"  {EXTRA_LABEL[name]} {eco} {run}: unmeasured (Kotlin consumer)")
            out[name] = None
            continue
        out[name] = run_sessions(cfg, eco, run, qs, own, session, EXTRA_LABEL[name], f"baseline-{name}", log)
    return out
