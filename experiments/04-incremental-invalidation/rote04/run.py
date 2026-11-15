"""`make run`: real-workload transition sequences, every strategy against the oracle.

Writes results/<utc>-<commit>/{summary.json, report.md, transitions.json.zst}.
Exits nonzero after writing the report if a candidate diverged from the clean
rebuild, an audit found stale content or false completeness, or the oracle
comparison failed to catch the known-unsound control.
"""

import gc
import hashlib
import statistics
import json
import os
import platform
import resource
import subprocess
import sys
import time
import tomllib
from compression import zstd
from datetime import datetime, timezone

from . import paths, report, sequences, workload
from .derive import CANDIDATES

CONFIG = paths.CONFIG / "evaluation-v1.toml"


def load_config():
    raw = CONFIG.read_bytes()
    cfg = tomllib.loads(raw.decode())
    cfg["_path"] = str(CONFIG.relative_to(paths.HERE))
    cfg["_sha256"] = hashlib.sha256(raw).hexdigest()
    return cfg


def environment(cfg, manifest):
    def sh(cmd):
        try:
            return subprocess.run(cmd, capture_output=True, text=True, check=True,
                                  cwd=paths.HERE).stdout.strip()
        except (OSError, subprocess.CalledProcessError):
            return None
    return {"commit": sh(["git", "rev-parse", "HEAD"]),
            "dirty": bool(sh(["git", "status", "--porcelain", "--", "."])),
            "os": platform.platform(), "machine": platform.machine(),
            "cpu": sh(["sysctl", "-n", "machdep.cpu.brand_string"]) or platform.processor(),
            "cpu_count": os.cpu_count(), "python": platform.python_version(),
            "config": cfg["_path"], "config_sha256": cfg["_sha256"],
            "workload": manifest["definition"],
            "workload_digest": hashlib.sha256(workload.MANIFEST.read_bytes()).hexdigest(),
            "nice": os.nice(0), "threads": 1, "loadavg_start": os.getloadavg(),
            "command": "make -C experiments/04-incremental-invalidation run"}


def kind_of(label):
    for prefix, kind in (("setup", "setup"), ("admit batch", "admission"),
                         ("admit all", "admission"), ("resolver", "resolver-upgrade"),
                         ("refresh", "dependency-refresh"), ("withdraw", "withdrawal"),
                         ("install", "capability-install"), ("references backfill", "capability-backfill"),
                         ("purge", "purge")):
        if label.startswith(prefix):
            return kind
    return "protocol"


def merge_repetitions(reps):
    """First repetition's records; CPU is the per-transition median over repetitions.

    Every repetition's correctness results are kept: mismatches and audit
    findings are summed, so a nondeterministic divergence cannot hide.
    """
    out = reps[0]
    for i, rec in enumerate(out):
        rec["cpu_s_samples"] = {p: [r[i]["cpu_s"][p] for r in reps] for p in rec["cpu_s"]}
        rec["cpu_s"] = {p: statistics.median(v) for p, v in rec["cpu_s_samples"].items()}
        for r in reps[1:]:
            other = r[i]
            for p, mm in other["mismatch"].items():
                for layer, n in mm.items():
                    rec["mismatch"][p][layer] += n
            for p, a in other["audit"].items():
                for k, n in a.items():
                    rec["audit"][p][k] += n
            if other["work"] != rec["work"]:
                raise SystemExit(f"nondeterministic work counts at {rec['id']}")
    return out


def main():
    workload.require_00()
    cfg = load_config()
    units, manifest = workload.load()
    env = environment(cfg, manifest)
    started = time.time()
    queries, all_views, lives = sequences.make_queries(units, manifest["views"], cfg["queries"],
                                                       cfg["queries"]["seed"])
    seed = cfg["sequences"]["seed"]
    camp = sequences.campaign(units, manifest["views"], all_views, lives, cfg["sequences"], seed)
    back, interrupted = sequences.backfill(units, manifest["views"], all_views, lives,
                                           cfg["sequences"], seed)
    from .harness import drive

    scenarios = {}
    for name, trans, interrupt in (("campaign", camp, set()), ("backfill", back, interrupted)):
        sizes = []

        def on_step(rec, inv, strategies, sizes=sizes, name=name):
            d = strategies["clean"].d
            rec["kind"] = kind_of(rec["label"])
            rec["interrupted"] = rec["id"] in interrupt
            rec["oracle"] = {
                "served_units": len(d.units),
                "binding_groups": sum(len(b) for b in d.bindings.values()),
                "unresolved_pairs": sum(len(s) for s in d.unresolved.values()),
                "refs_to_entries": sum(len(m) for m in d.refs_to.values()),
                "answers": len(d.answers),
                "complete_answers": sum(1 for a in d.answers.values() if a[1]),
                "nonempty_answers": sum(1 for a in d.answers.values() if a[0]),
            }
            print(f"{name}: {rec['id']} {rec['label']} [{rec['status']}] "
                  f"clean {rec['cpu_s'].get('clean', 0):.2f}s "
                  f"selective {rec['cpu_s'].get('selective', 0):.3f}s "
                  f"mismatch {{{', '.join(f'{p}: {sum(m.values())}' for p, m in rec['mismatch'].items())}}}",
                  flush=True)

        reps = []
        for rep in range(cfg["timing"]["repetitions"]):
            print(f"{name}: repetition {rep + 1}/{cfg['timing']['repetitions']}", flush=True)
            _, _, recs = drive(trans, queries, interrupt=interrupt,
                               on_step=on_step if rep == 0 else None)
            reps.append(recs)
            gc.collect()
        scenarios[name] = merge_repetitions(reps)
    env["elapsed_s"] = time.time() - started
    env["loadavg_end"] = os.getloadavg()
    env["peak_rss_bytes"] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss  # bytes on macOS
    env["queries"] = len(queries)
    env["repetitions"] = cfg["timing"]["repetitions"]
    env["views"] = len(all_views)
    result = report.summarize(cfg, env, manifest, scenarios, queries)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = paths.RESULTS / f"{stamp}-{(env['commit'] or 'nogit')[:8]}"
    out.mkdir(parents=True, exist_ok=True)
    (out / "summary.json").write_text(json.dumps(result, indent=1, sort_keys=True, default=str) + "\n")
    (out / "transitions.json.zst").write_bytes(
        zstd.compress(json.dumps(scenarios, sort_keys=True, default=str).encode(), 10))
    (out / "report.md").write_text(report.render(result))
    print(f"wrote {out.relative_to(paths.HERE)}/report.md", flush=True)
    bad = result["integrity_failures"]
    if bad:
        print(f"integrity/correctness failures (recorded in the report): {bad}", file=sys.stderr)
        raise SystemExit(1)
    assert set(CANDIDATES) <= set(result["strategies"])
