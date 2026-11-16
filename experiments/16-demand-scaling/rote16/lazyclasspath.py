"""Can kotlinc read only the stub classes it needs? (`python -m rote16 kotlinc`)

kotlinc maps every classpath jar whole (its fast jar file system reads the
central directory and the entries it wants from a mapping of the file), so an
on-demand stub store cannot learn from a jar classpath which classes a
consumer needs, and must ship whole stub jars. A *directory* classpath is
different: kotlinc's local file system resolves `pkg/Name.class` by path, so
the files it opens are exactly the classes its analysis needs. A directory
whose files are fetched on first open (a page-backed virtual classpath) would
then fetch only those.

This module measures that potential for the Kotlin consumers of 11/interface:
it re-runs each one's own-code compilation (11/interface's recorded kotlinc
arguments and files, the plugin removed) with `elide kotlinc` (this
experiment's mise pin, the repository's version), once over the verified stub jars and once over the same stubs
unpacked into directories, under 11/interface's open-audit shim. It reports
class files opened against class files available (count and bytes), and
checks both runs report the same diagnostics.
"""

import json
import os
import re
import shutil
import subprocess
import zipfile
from collections import Counter
from pathlib import Path

from . import common

IFACE = common.EXP11 / "interface" / "build"
SHIM = IFACE / "audit" / "openlog.dylib"
CLIENT = IFACE / "jvm" / "client" / "kotlin"


def elide():
    out = subprocess.run(["mise", "which", "elide"], cwd=common.HERE, capture_output=True, text=True)
    if out.returncode:
        raise SystemExit("elide is not installed: run `mise trust && mise install` in experiments/16-demand-scaling")
    return out.stdout.strip()


def unpack(jar, dest):
    if (dest / ".complete").is_file():
        return
    shutil.rmtree(dest, ignore_errors=True)
    with zipfile.ZipFile(jar) as z:
        for info in z.infolist():
            n = info.filename
            if info.is_dir() or n.startswith("/") or ".." in n.split("/"):
                continue
            t = dest / n
            t.parent.mkdir(parents=True, exist_ok=True)
            t.write_bytes(z.read(info))
    (dest / ".complete").write_text("")


def args_for(run_dir, cp, out):
    """11/interface's recorded kotlinc arguments with the plugin removed and another classpath."""
    lines = (run_dir / "kt-args.txt").read_text().splitlines()
    res, skip = [], False
    for i, a in enumerate(lines):
        if skip:
            skip = False
            continue
        if a.startswith("-Xplugin="):
            continue
        if a in ("-cp", "-d"):
            res += [a, ":".join(map(str, cp)) if a == "-cp" else str(out)]
            skip = True
            continue
        res.append(a)
    return res


def run_one(exe, run_dir, cp, work, label):
    out = work / f"{label}-classes"
    shutil.rmtree(out, ignore_errors=True)
    argf = work / f"{label}-args.txt"
    argf.write_text("\n".join(args_for(run_dir, cp, out)) + "\n")
    log = work / f"{label}.open.log"
    log.unlink(missing_ok=True)
    env = common.tool_env(ROTE11_OPENLOG=log, DYLD_INSERT_LIBRARIES=SHIM)
    cmd = ["/usr/bin/env", f"ROTE11_OPENLOG={log}", f"DYLD_INSERT_LIBRARIES={SHIM}", exe, "kotlinc", "--",
           f"@{argf}", f"@{run_dir / 'kt-files.txt'}"]
    import resource
    r0 = resource.getrusage(resource.RUSAGE_CHILDREN)
    import time
    t0 = time.perf_counter()
    p = subprocess.run(cmd, env=env, capture_output=True, text=True, cwd=work)
    wall = time.perf_counter() - t0
    r1 = resource.getrusage(resource.RUSAGE_CHILDREN)
    errors = sorted(re.findall(r"error: (.*)", p.stderr + p.stdout))
    return {"exit": p.returncode, "wall_s": wall, "cpu_s": (r1.ru_utime - r0.ru_utime) + (r1.ru_stime - r0.ru_stime),
            "errors": len(errors), "error_digest": common.sha("\n".join(errors).encode()), "log": str(log),
            "stderr_tail": (p.stderr or "")[-1500:]}


def opened(log, roots):
    """Distinct files opened (successfully) under each root, from the shim log."""
    got = {str(r): set() for r in roots}
    if not Path(log).is_file():
        return got, False
    loaded = False
    for line in open(log, encoding="utf-8", errors="replace"):
        parts = line.rstrip("\n").split("\t", 2)
        if len(parts) != 3:
            continue
        op, err, p = parts
        if op == "cwd":
            loaded = True
            continue
        if op not in ("open", "openat") or err not in ("0", ""):
            continue
        for r in got:
            if p.startswith(r + "/") or p == r:
                got[r].add(p)
    return got, loaded


def main(args):
    exe = elide()
    runs = args or sorted(str(p.relative_to(CLIENT)) for p in CLIENT.glob("*/*") if (p / "out" / "kt-args.txt").is_file())
    work = common.WORK / "kotlinc"
    work.mkdir(parents=True, exist_ok=True)
    rows = {}
    for run in runs:
        run_dir = CLIENT / run / "out"
        jars = sorted((CLIENT / run / "cache").glob("*.stub.jar"))
        dirs = []
        for j in jars:
            d = work / "dirs" / j.name.removesuffix(".jar")
            unpack(j, d)
            dirs.append(d)
        wdir = work / run.replace("/", "__")
        wdir.mkdir(parents=True, exist_ok=True)
        rj = run_one(exe, run_dir, jars, wdir, "jars")
        rd = run_one(exe, run_dir, dirs, wdir, "dirs")
        og, loaded = opened(rd["log"], dirs)
        jo, jloaded = opened(rj["log"], jars)
        per = []
        for d in dirs:
            files = [p for p in d.rglob("*") if p.is_file() and p.name != ".complete"]
            cls = [p for p in files if p.suffix == ".class"]
            o = og[str(d)]
            ocls = [p for p in o if p.endswith(".class")]
            jar = CLIENT / run / "cache" / (d.name + ".jar")
            with zipfile.ZipFile(jar) as z:
                csize = {i.filename: i.compress_size for i in z.infolist()}
            rel = [os.path.relpath(p, d) for p in o if p.endswith(".class")]
            per.append({"jar": d.name, "class_files": len(cls), "class_bytes": sum(p.stat().st_size for p in cls),
                        "opened_class_compressed_bytes": sum(csize.get(r, 0) for r in rel),
                        "class_compressed_bytes": sum(v for k, v in csize.items() if k.endswith(".class")),
                        "opened_class_files": len(ocls),
                        "opened_class_bytes": sum(os.path.getsize(p) for p in ocls if os.path.exists(p)),
                        "opened_other": len(o) - len(ocls),
                        "jar_bytes": (CLIENT / run / "cache" / (d.name + ".jar")).stat().st_size})
        tot = Counter()
        for x in per:
            tot.update({k: v for k, v in x.items() if isinstance(v, int)})
        rows[run] = {"jars": rj | {"jars_opened": sum(1 for v in jo.values() if v), "shim_loaded": jloaded},
                     "dirs": rd | {"shim_loaded": loaded}, "per_jar": per, "totals": dict(tot),
                     "same_diagnostics": rj["error_digest"] == rd["error_digest"] and rj["exit"] == rd["exit"]}
        print(f"kotlinc {run}: opened {tot['opened_class_files']}/{tot['class_files']} stub classes "
              f"({tot['opened_class_bytes']/2**10:.0f}/{tot['class_bytes']/2**10:.0f} KiB; stub jars "
              f"{tot['jar_bytes']/2**10:.0f} KiB); exit {rj['exit']}/{rd['exit']}, errors {rj['errors']}/"
              f"{rd['errors']}, same diagnostics {rows[run]['same_diagnostics']}", flush=True)
    out = common.BUILD / "kotlinc.json"
    out.write_text(json.dumps(rows, indent=1, sort_keys=True))
    return rows
