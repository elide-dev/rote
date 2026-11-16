"""Experiment 11 — link binding. Usage: python -m rote11 {inputs,build,run} [options]."""

import argparse
import datetime
import glob
import json
import os
import platform
import resource
import subprocess
import sys
import time
import tomllib
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed

from . import common, jvm, report, rust, ts
from .worker import ADAPTERS, run_config, worker_init



def config():
    return tomllib.loads(common.CONFIG.read_text())


def git(*args):
    try:
        return subprocess.run(["git", *args], cwd=common.HERE, capture_output=True, text=True,
                              check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def cmd_inputs(args):
    for name in args.only:
        ADAPTERS[name].require()
        print(f"inputs {name}: present")


def cmd_build(args):
    cfg = config()
    workers = args.workers or cfg["run"]["workers"]
    out = {}
    for name in args.only:
        t0, c0 = time.time(), _cpu()
        print(f"build {name}: producer side (shards, interface tables, witnesses)", flush=True)
        st = ADAPTERS[name].build(workers, log=lambda m: print(m, flush=True))
        st["wall_s"] = time.time() - t0
        st["cpu_s"] = _cpu() - c0
        out[name] = st
        print(f"build {name}: {json.dumps(st, sort_keys=True)[:600]}", flush=True)
    path = common.BUILD / "build-summary.json"
    prev = json.loads(path.read_text()) if path.is_file() else {}
    prev.update(out)
    path.write_text(json.dumps(prev, indent=1, sort_keys=True))


def _cpu():
    a = resource.getrusage(resource.RUSAGE_SELF)
    b = resource.getrusage(resource.RUSAGE_CHILDREN)
    return a.ru_utime + a.ru_stime + b.ru_utime + b.ru_stime


def cmd_run(args):
    cfg = config()
    workers = args.workers or cfg["run"]["workers"]
    for name in args.only:
        ADAPTERS[name].require()
        if not list(ADAPTERS[name].client_files()):
            raise SystemExit(f"{name}: no client configurations under "
                             f"{common.rel(common.BUILD / name)}; run `make -C "
                             f"experiments/11-link-binding build`")
    t0 = time.time()
    commit = git("rev-parse", "HEAD") or "unknown"
    dirty = bool(git("status", "--porcelain", "--", "."))
    run_id = datetime.datetime.now(datetime.UTC).strftime("%Y%m%dT%H%M%SZ") + "-" + commit[:8]
    out_dir = common.RESULTS / run_id
    out_dir.mkdir(parents=True, exist_ok=True)
    build_summary = common.BUILD / "build-summary.json"
    summary = {"experiment": "11-link-binding", "run": run_id,
               "config": {"revision": cfg["revision"], "status": cfg["status"],
                          "gate": cfg["gate"], "budgets": cfg.get("budgets", {})},
               "scored": cfg["status"] == "frozen",
               "environment": {"commit": commit, "dirty": dirty,
                               "python": sys.version.split()[0],
                               "platform": platform.platform(), "machine": platform.machine(),
                               "cpus": os.cpu_count(), "workers": workers,
                               "command": "python -m rote11 " + " ".join(sys.argv[1:])},
               "build": json.loads(build_summary.read_text()) if build_summary.is_file() else {},
               "ecosystems": {}}
    raw = {}
    for name in args.only:
        adapter = ADAPTERS[name]
        files = sorted(adapter.client_files())
        print(f"run {name}: {len(files)} configurations", flush=True)
        t1 = time.time()
        rows = []
        with ProcessPoolExecutor(max_workers=workers, initializer=worker_init) as pool:
            futs = {pool.submit(run_config, name, str(f)): f for f in files}
            for fut in as_completed(futs):
                r = fut.result()
                rows.append(r)
                print(f"  {r['config']}: bind {r['bind_cpu_s']:.2f} CPU-s, "
                      f"{len(r['units'])} units, violations {sum(r['audit_violations'].values())}",
                      flush=True)
        rows.sort(key=lambda r: r["config"])
        eco = report.aggregate(name, rows, cfg)
        extra = getattr(adapter, "extra_metrics", None)
        if extra:
            eco["extra"] = extra(rows)
        eco["wall_s"] = time.time() - t1
        summary["ecosystems"][name] = eco
        raw[name] = rows
    ru = resource.getrusage(resource.RUSAGE_CHILDREN)
    me = resource.getrusage(resource.RUSAGE_SELF)
    scale = 1 if sys.platform == "darwin" else 1024
    summary["resources"] = {"wall_s": time.time() - t0,
                            "cpu_s": ru.ru_utime + ru.ru_stime + me.ru_utime + me.ru_stime,
                            "worker_peak_rss_mib": ru.ru_maxrss * scale / 2**20,
                            "main_peak_rss_mib": me.ru_maxrss * scale / 2**20}
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=1, sort_keys=True))
    common.zsave(out_dir / "units.json.zst", raw, level=9)
    (out_dir / "report.md").write_text(report.render(summary))
    print(f"wrote {common.rel(out_dir)}/{{summary.json,report.md,units.json.zst}}")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("command", choices=("inputs", "build", "run"))
    p.add_argument("--only", default="rust,jvm,ts")
    p.add_argument("--workers", type=int, default=None)
    args = p.parse_args()
    args.only = [x for x in args.only.split(",") if x]
    unknown = set(args.only) - set(ADAPTERS)
    if unknown:
        p.error("unknown ecosystem: " + ", ".join(sorted(unknown)))
    {"inputs": cmd_inputs, "build": cmd_build, "run": cmd_run}[args.command](args)


if __name__ == "__main__":
    main()
