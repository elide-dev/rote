"""`make run`: timed cold/warm queries per ecosystem, layout and hash backend; report.

Writes results/<utc>-<commit>/{summary.json,report.md,samples.jsonl.zst}.
"""

import hashlib
import json
import os
import platform
import statistics
import subprocess
import time
from collections import defaultdict
from compression import zstd
from datetime import datetime, timezone

from . import paths, report, store

# (engine build, hash backend, layouts). Whole-release objects are not timed
# under BLAKE3: the cold whole path is dominated by decompression and parsing,
# and its SHA-256 software/hardware pair already brackets the hash effect.
RUNS = [
    ("sha256-hw", "sha256", "paged-plain,paged-dict,whole"),
    ("sha256-soft", "sha256", "paged-dict,whole"),
    ("sha256-hw", "blake3", "paged-dict"),
]


def git(*args):
    try:
        return subprocess.run(["git", *args], cwd=paths.HERE, capture_output=True, text=True,
                              check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def environment(cfg):
    def sysctl(k):
        try:
            return subprocess.run(["sysctl", "-n", k], capture_output=True, text=True).stdout.strip()
        except OSError:
            return None
    rustc = subprocess.run(["rustc", "--version"], cwd=paths.HERE / "engine", capture_output=True,
                           text=True).stdout.strip()
    return {"commit": git("rev-parse", "HEAD"), "dirty": bool(git("status", "--porcelain", ".")),
            "rustc": rustc, "python": platform.python_version(), "os": platform.platform(),
            "cpu": sysctl("machdep.cpu.brand_string"), "ncpu": os.cpu_count(),
            "loadavg_start": os.getloadavg(), "config_sha256": cfg["_sha256"],
            "evaluation": cfg["revision"], "status": cfg["status"],
            "zstd_python": zstd.zstd_version_info if hasattr(zstd, "zstd_version_info") else None,
            "engine_lock_sha256": hashlib.sha256((paths.HERE / "engine" / "Cargo.lock")
                                                 .read_bytes()).hexdigest()}


def select(wl, per):
    """First `per` queries per (configuration, operation), in 00's draw order."""
    seen = defaultdict(int)
    out = []
    for n, q in enumerate(wl["queries"]):
        k = (q["run"], q["op"])
        if seen[k] < per:
            seen[k] += 1
            out.append(n)
    return out


def canonical_digest(v):
    return hashlib.sha256(json.dumps(v, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False).encode()).hexdigest()


def main(args):
    cfg = store.load_config()
    for eco in paths.ECOSYSTEMS:
        for p in (paths.STORE / eco / "build.json", paths.WORKLOAD / f"{eco}.engine.json"):
            if not p.exists():
                raise SystemExit(f"{p.relative_to(paths.HERE)} is missing: run `make build`")
    for e in paths.ENGINES.values():
        if not e.exists():
            raise SystemExit(f"{e.relative_to(paths.HERE)} is missing: run `make build`")
    env = environment(cfg)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = paths.RESULTS / f"{stamp}-{(env['commit'] or 'nogit')[:8]}"
    out.mkdir(parents=True)
    tmp = paths.BUILD / "bench"
    tmp.mkdir(parents=True, exist_ok=True)
    hashes = {}
    for name, eng in paths.ENGINES.items():
        f = tmp / f"hashes-{name}.json"
        subprocess.run(["nice", str(eng), "hashes", str(f)], check=True)
        hashes[name] = json.loads(f.read_text())
    per = cfg["workload"]["timed_per_op_per_run"]
    reps = cfg["workload"]["warm_repetitions"]
    all_samples, headers, ecos = [], [], {}
    for eco in (args or paths.ECOSYSTEMS):
        wl = json.loads(zstd.decompress((paths.WORKLOAD / f"{eco}.json.zst").read_bytes()))
        sel = select(wl, per)
        (tmp / f"{eco}.select.json").write_text(json.dumps(sel))
        expected = {n: canonical_digest(wl["queries"][n]["expected"]) for n in sel}
        for engine, backend, layouts in RUNS:
            f = tmp / f"{eco}-{engine}-{backend}.jsonl"
            t0 = time.time()
            subprocess.run(["nice", str(paths.ENGINES[engine]), "bench", str(paths.STORE), eco,
                            str(paths.WORKLOAD / f"{eco}.engine.json"), str(tmp / f"{eco}.select.json"),
                            backend, layouts, str(reps), str(f)], check=True)
            hash_name = engine if backend == "sha256" else backend
            with open(f) as fh:
                for line in fh:
                    s = json.loads(line)
                    if "header" in s:
                        headers.append({"ecosystem": eco, "engine": engine, "backend": backend,
                                        **s["header"], "wall_s": time.time() - t0})
                        continue
                    q = wl["queries"][s["id"]]
                    s.update(ecosystem=eco, hash=hash_name, op=q["op"], cls=q["class"],
                             run=q["run"], scope=len(q["scope"]))
                    if "answer" in s:
                        s["correct"] = s.pop("answer") == expected[s["id"]]
                    all_samples.append(s)
            print(f"bench {eco} {engine}/{backend} {layouts}: {len(sel)} queries, "
                  f"{time.time() - t0:.0f} s", flush=True)
        ecos[eco] = {"captured": len(wl["queries"]), "timed": len(sel), "counts": wl["counts"],
                     "excluded": wl["excluded"], "source": wl["source"],
                     "workload_objects": len(wl["objects"]),
                     "build": json.loads((paths.STORE / eco / "build.json").read_text())}
    env["loadavg_end"] = os.getloadavg()
    check = paths.BUILD / "check" / "summary.json"
    summary = {"environment": env, "hashes": hashes, "headers": headers, "ecosystems": ecos,
               "check": json.loads(check.read_text()) if check.is_file() else None,
               **report.aggregate(all_samples, cfg)}
    summary["gates"] = report.gates(summary, cfg)
    (out / "summary.json").write_text(json.dumps(summary, indent=1, sort_keys=True))
    raw = "\n".join(json.dumps(s, sort_keys=True) for s in all_samples).encode()
    (out / "samples.jsonl.zst").write_bytes(zstd.compress(raw, 9))
    (out / "report.md").write_text(report.render(summary, cfg))
    print(f"results written to {out.relative_to(paths.HERE)}")
    print((out / "report.md").read_text())
    wrong = sum(1 for s in all_samples if s.get("correct") is False)
    if wrong:
        raise SystemExit(f"{wrong} timed answers differ from 00's expected answers")
