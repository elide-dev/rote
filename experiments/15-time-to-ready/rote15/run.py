"""`make run`: the Rote client and every baseline per configuration, offline, sequential, niced.

Writes results/<utc>-<commit>/{summary.json, report.md, raw/<eco>/<config>.json.zst}.
"""

import json
import os
import platform
import subprocess
import sys
import time
from datetime import datetime, timezone

from . import baselines, common, kits, netbeans, report, rote, select


def git(*args):
    return subprocess.run(["git", *args], cwd=common.REPO, capture_output=True, text=True,
                          env={"PATH": os.environ.get("PATH", "")}).stdout.strip()


def environment(cfg):
    def ver(argv):
        try:
            return subprocess.run(argv, capture_output=True, text=True, timeout=60).stdout.strip() or \
                subprocess.run(argv, capture_output=True, text=True, timeout=60).stderr.strip()
        except (OSError, subprocess.TimeoutExpired):
            return None
    rustup = os.environ.get("RUSTUP_HOME") or os.path.join(os.path.expanduser("~"), ".rustup")
    ra = os.path.join(rustup, "toolchains", f"{baselines.TOOLCHAIN}-aarch64-apple-darwin", "bin", "rust-analyzer")
    return {"commit": git("rev-parse", "HEAD"), "dirty": bool(git("status", "--porcelain", "--", ".")),
            "python": sys.version.split()[0], "platform": platform.platform(),
            "machine": platform.machine(), "cpus": os.cpu_count(),
            "load_avg_start": os.getloadavg(),
            "rust_analyzer": ver([ra, "--version"]), "java": ver(["java", "-version"]),
            "node": ver(["node", "--version"]), "jdtls": cfg["tools"]["jdtls_version"],
            "netbeans": netbeans.installed_build(netbeans.home(cfg)),
            "typescript": cfg["tools"]["typescript"], "revision": cfg["revision"], "status": cfg["status"],
            "seed": 20261113, "nice": cfg["run"]["nice"]}


def run(cfg, ecos, only_runs, skip, log=print):
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = common.RESULTS / f"{stamp}-{git('rev-parse', '--short=8', 'HEAD')}"
    (out / "raw").mkdir(parents=True, exist_ok=True)
    env = environment(cfg)
    common.save_json(out / "environment.json", env)
    t0 = time.perf_counter()
    for eco in ecos:
        qsets = select.load(eco)
        owns = kits.load_own(eco)
        inv = common.load_json(baselines.BASE / f"inventory-{eco}.json")
        for runid in cfg["corpus"][eco]:
            if only_runs and runid not in only_runs:
                continue
            qs, own = qsets[runid]["queries"], owns[runid]["own"]
            rec = {"eco": eco, "run": runid, "queries": qs, "own": own, "inventory": inv[runid],
                   "skipped": qsets[runid]["skipped"], "own_info": owns[runid]["info"]}
            log(f"== {eco} {runid}: {len(qs)} + {len(own)} own queries")
            if "rote" not in skip:
                rec["rote"] = rote.run_config(cfg, eco, runid, qs, own, out, log)
            if "baselines" not in skip:
                rec["baseline"] = baselines.run_config(cfg, eco, runid, qs, own, log)
                rec["baselines"] = baselines.run_extras(cfg, eco, runid, qs, own, log,
                                                        only=None if "extras" not in skip else ())
            common.zsave(out / "raw" / eco / f"{runid.replace('/', '__')}.json.zst", rec)
    env["load_avg_end"] = os.getloadavg()
    env["run_wall_s"] = time.perf_counter() - t0
    common.save_json(out / "environment.json", env)
    report.render(out)
    log(f"results: {common.rel(out)}")
    return out
