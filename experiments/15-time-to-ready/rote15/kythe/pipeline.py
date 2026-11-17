"""Kythe extraction, indexing and serving-table steps, each measured (wall, CPU, peak RSS).

Every external step runs as a child process reaped with os.wait4, so its CPU
(user + sys) and peak RSS (ru_maxrss, bytes on macOS) are its own.
"""

import json
import os
import shutil
import subprocess
import time
import tomllib
import zipfile
from pathlib import Path

from .. import common

KY = common.BUILD / "kythe"
CFG_PATH = common.HERE / "config" / "baseline-kythe-v1.toml"
M2_PRODUCER = common.EXP00 / "jvm" / "build" / "m2"


def cfg():
    return tomllib.loads(CFG_PATH.read_text())


def dist():
    return KY / "dist" / f"kythe-{cfg()['kythe']['version']}"


def bin_(name):
    return KY / "bin" / name


def java():
    jdk = cfg()["java"]["jdk"]
    out = subprocess.run(["mise", "where", f"java@{jdk}"], capture_output=True, text=True, check=True)
    return str(Path(out.stdout.strip()) / "bin" / "java")


def run(argv, *, cwd=None, env=None, stdout=None, stderr=None):
    """Run one step; returns {wall_s, cpu_s, rss_bytes, exit}."""
    t0 = time.perf_counter()
    p = subprocess.Popen(argv, cwd=cwd, env=env, stdout=stdout or subprocess.DEVNULL,
                         stderr=stderr or subprocess.DEVNULL)
    _, status, ru = os.wait4(p.pid, 0)
    p.returncode = os.waitstatus_to_exitcode(status)
    return {"wall_s": time.perf_counter() - t0, "cpu_s": ru.ru_utime + ru.ru_stime,
            "rss_bytes": ru.ru_maxrss, "exit": p.returncode}


# ------------------------------------------------------------------ closures

def resolution(run_):
    project, config = run_.split("/")
    return common.load_json(common.EXP00 / "jvm" / "build" / "runs" / project / config / "resolution.json")


def consumer_closure(run_):
    """[(component id, jar, sources jar or None)] for the consumer's resolved closure (root excluded)."""
    res = resolution(run_)
    out = []
    for cid, c in sorted(res["components"].items()):
        if cid == res["root"]:
            continue
        arts = c.get("artifacts") or []
        if not arts:
            continue
        out.append((cid, arts[0]["file"], (c.get("sources") or {}).get("file")))
    return out


_PRODUCER = None


def producer_records():
    global _PRODUCER
    if _PRODUCER is None:
        p = common.load_json(common.EXP00 / "jvm" / "build" / "producer" / "facts" / "producer.json")
        _PRODUCER = {r["release"]: r for r in p["releases"]}
    return _PRODUCER


def m2_jar(cid, roots=(M2_PRODUCER, common.EXP00 / "jvm" / "build" / "elide-m2")):
    g, a, v = cid.split(":")[:3]
    for r in roots:
        f = r / g.replace(".", "/") / a / v / f"{a}-{v}.jar"
        if f.is_file():
            return str(f)
    return None


def producer_classpath(cid, release):
    """The release's own producer classpath (00's producer variant at `release`), as jar paths.

    Returns ([(component id, jar)], missing component ids, record status)."""
    rec = producer_records().get(cid)
    if rec is None:
        return None, [], "no producer record"
    vs = [v for v in rec.get("variants") or [] if v.get("classpath") is not None]
    if not vs:
        return None, [], f"producer status {rec.get('status')}, no indexed variant"
    best = max((v for v in vs if v["profile_release"] <= release), key=lambda v: v["profile_release"],
               default=None) or min(vs, key=lambda v: v["profile_release"])
    jars, missing = [], []
    for d in best["classpath"]:
        j = m2_jar(d)
        if j:
            jars.append((d, j))
        else:
            missing.append(d)
    return jars, missing, "ok"


# ------------------------------------------------------------------ vnames

def vnames(path, jars=(), source_corpus="consumer", scheme="versioned"):
    """Corpus = Maven release ("group:artifact:version", the form the extractor itself gives
    class files read from a jar with Maven metadata) for class files in each classpath jar and for
    each unpacked sources tree; the consumer's own files are corpus "consumer"."""
    import re
    rules = []
    for cid, jar in jars:
        rules.append({"pattern": re.escape(str(jar)) + r"!/([^\$]+)(\$.+)?\.class",
                      "vname": {"corpus": corpus_of(cid, scheme), "path": "@1@.java"}})
    rules += [
        # Sources are named relative to KYTHE_ROOT_DIRECTORY (the unpacked sources jar).
        {"pattern": r"([^/].*\.java)", "vname": {"corpus": source_corpus, "path": "@1@"}},
        {"pattern": r"(.+)", "vname": {"corpus": "other", "path": "@1@"}},
    ]
    Path(path).write_text(json.dumps(rules, indent=1))
    return path


def corpus_of(cid, scheme="versioned"):
    g, a, v = cid.split(":")[:3]
    return f"{g}:{a}:{v}" if scheme == "versioned" else f"{g}:{a}"


# ------------------------------------------------------------------ steps

def unpack_sources(cid, sources_jar):
    """Sources jar -> build/kythe/srcroots/<g path>/<a>/<v>/root; returns (root, .java files, cost)."""
    g, a, v = cid.split(":")[:3]
    root = KY / "srcroots" / g / a / v / "root"
    t0, c0 = time.perf_counter(), time.process_time()
    if not (root.parent / ".complete").is_file():
        if root.exists():
            shutil.rmtree(root)
        root.mkdir(parents=True)
        with zipfile.ZipFile(sources_jar) as z:
            for n in z.namelist():
                if n.startswith("META-INF/") or n.endswith("/"):
                    continue
                z.extract(n, root)
        (root.parent / ".complete").write_text("")
    files = sorted(str(p.relative_to(root)) for p in root.rglob("*.java")
                   if p.name != "module-info.java")
    return root, files, {"wall_s": time.perf_counter() - t0, "cpu_s": time.process_time() - c0}


def extract(name, src_root, files, cp, outdir, vnames_path, release=21, corpus="consumer"):
    """javac_extractor over one compilation; returns (kzip path or None, cost)."""
    outdir = Path(outdir)
    if outdir.exists():
        shutil.rmtree(outdir)
    (outdir / "out").mkdir(parents=True)
    (outdir / "classes").mkdir()
    argfile = outdir / "javac.args"
    args = ["--release", str(release), *cfg()["java"]["javac_flags"], "-implicit:none",
            "-Xmaxerrs", "100000", "-nowarn"]
    if cp:
        args += ["-cp", ":".join(cp)]
    args += ["-d", str(outdir / "classes"), *files]
    argfile.write_text("\n".join(args) + "\n")
    env = common.tool_env(KY / "home", KYTHE_ROOT_DIRECTORY=str(src_root),
                          KYTHE_OUTPUT_DIRECTORY=str(outdir / "out"), KYTHE_CORPUS=corpus,
                          KYTHE_VNAMES=str(vnames_path))
    cost = run([java(), "-Xmx4g", "-jar", str(dist() / cfg()["kythe"]["extractor"]), f"@{argfile}"],
               cwd=src_root, env=env, stderr=open(outdir / "extract.log", "wb"))
    kz = list((outdir / "out").glob("*.kzip"))
    return (kz[0] if kz else None), cost


def index(kzip, entries):
    cost = run([java(), "-Xmx6g", "-jar", str(dist() / cfg()["kythe"]["indexer"]), str(kzip)],
               env=common.tool_env(KY / "home"), stdout=open(entries, "wb"),
               stderr=open(str(entries) + ".log", "wb"))
    cost["entries_bytes"] = Path(entries).stat().st_size
    return cost


def concat(parts, out):
    """The consumer's merge: delimited entry streams concatenate."""
    t0, c0 = time.perf_counter(), time.process_time()
    with open(out, "wb") as o:
        for p in parts:
            with open(p, "rb") as h:
                shutil.copyfileobj(h, o, 1 << 20)
    return {"wall_s": time.perf_counter() - t0, "cpu_s": time.process_time() - c0,
            "bytes": Path(out).stat().st_size}


def write_tables(entries, out):
    if Path(out).exists():
        shutil.rmtree(out)
    cost = run([str(bin_("write_tables")), "--entries", str(entries), "--out", str(out)],
               env=common.tool_env(KY / "home"), stderr=open(str(out) + ".log", "wb"))
    cost["table_bytes"] = sum(f.stat().st_size for f in Path(out).rglob("*") if f.is_file())
    return cost
