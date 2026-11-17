"""Experiment 14 — cross-library usage sites. Usage: python -m rote14 {build,check,run} [--only ...]."""

import argparse
import datetime
import json
import os
import platform
import resource
import subprocess
import sys
import time
import tomllib

from . import check, common, evaluate, l11, outbound, report, truth


def config():
    raw = common.CONFIG.read_bytes()
    cfg = tomllib.loads(raw.decode())
    cfg["_sha256"] = common.sha(raw)
    return cfg


def git(*args):
    try:
        return subprocess.run(["git", *args], cwd=common.HERE, capture_output=True, text=True,
                              check=True, env={"PATH": os.environ.get("PATH", "")}).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def require_inputs(ecos):
    probes = {"rust": [common.EXP00 / "build" / "facts", common.EXP00 / "build" / "producer"],
              "jvm": [common.EXP00 / "jvm" / "build" / "facts",
                      common.EXP00 / "jvm" / "build" / "producer"],
              "ts": [common.EXP00 / "ts" / "build" / "facts",
                     common.EXP00 / "ts" / "build" / "producer"]}
    for eco in ecos:
        common.require(probes[eco], common.MAKE_00[eco])
        common.require([truth.WORKLOAD12 / f"{eco}.json.zst"],
                       f"make -C experiments/12-shard-layout build (workload capture, {eco})")


def cpu():
    a = resource.getrusage(resource.RUSAGE_SELF)
    b = resource.getrusage(resource.RUSAGE_CHILDREN)
    return a.ru_utime + a.ru_stime + b.ru_utime + b.ru_stime


def cmd_build(args):
    cfg = config()
    require_inputs(args.only)
    t0, c0 = time.time(), cpu()
    stamp = l11.build(args.only)
    l11_cpu = cpu() - c0
    mods = l11.modules()
    out = {"l11": stamp, "l11_cpu_s": l11_cpu, "ecosystems": {}}
    for eco in args.only:
        c1 = time.process_time()
        print(f"build {eco}: outbound shards and filters", flush=True)
        st = outbound.build(eco, mods)
        print(f"build {eco}: ground truth and workload", flush=True)
        tr = truth.build(eco, cfg, mods, log=lambda m: None)
        out["ecosystems"][eco] = {"outbound_cpu_s": st["cpu_s"],
                                  "truth_cpu_s": time.process_time() - c1 - st["cpu_s"],
                                  "queries": sum(len(r["queries"]) for r in tr["runs"].values()),
                                  "runs": len(tr["runs"])}
    out["wall_s"] = time.time() - t0
    path = common.BUILD / "build-summary.json"
    prev = json.loads(path.read_text()) if path.is_file() else {}
    prev.setdefault("ecosystems", {}).update(out.pop("ecosystems"))
    prev.update(out)
    common.save_json(path, prev)
    print(f"build: done in {out['wall_s']:.0f} s", flush=True)


def need_build(ecos):
    for eco in ecos:
        common.require([common.STORE / eco / "releases.json.zst", common.TRUTH / f"{eco}.json.zst"],
                       "make -C experiments/14-usage-sites build")


def cmd_check(args):
    need_build(args.only)
    check.main(args.only)


def cmd_run(args):
    cfg = config()
    need_build(args.only)
    mods = l11.modules()
    t0 = time.time()
    commit = git("rev-parse", "HEAD") or "unknown"
    dirty = bool(git("status", "--porcelain", "--", "."))
    run_id = datetime.datetime.now(datetime.UTC).strftime("%Y%m%dT%H%M%SZ") + "-" + commit[:8]
    out_dir = common.RESULTS / run_id
    out_dir.mkdir(parents=True, exist_ok=True)
    chk = common.BUILD / "check.json"
    summary = {"experiment": "14-usage-sites", "run": run_id,
               "config": {"revision": cfg["revision"], "status": cfg["status"],
                          "sha256": cfg["_sha256"], "gates": cfg["gates"],
                          "budgets": cfg.get("budgets", {})},
               "scored": cfg["status"] == "frozen",
               "jvm_link": l11.jvm_link_mode(),
               "l11": json.loads((common.L11 / "stamp.json").read_text()),
               "environment": {"commit": commit, "dirty": dirty, "python": sys.version.split()[0],
                               "platform": platform.platform(), "machine": platform.machine(),
                               "cpus": os.cpu_count(),
                               "command": "python -m rote14 " + " ".join(sys.argv[1:])},
               "build": json.loads((common.BUILD / "build-summary.json").read_text()),
               "check": {}, "ecosystems": {}}
    checks = json.loads(chk.read_text()) if chk.is_file() else {}
    for eco in args.only:
        c = checks.get(eco)
        summary["check"][eco] = None if c is None else {
            "split_binder_differing_units": c["equivalence"]["differ_units"],
            "units_compared": c["equivalence"]["units"],
            "sites_bound": c["equivalence"]["sites_bound"],
            "keys": c["keys"], "misrouted": c["misrouted"],
            "filter_false_negatives": c["filter_false_negatives"],
            "tamper_rejected": f"{c['tamper']['rejected']}/{c['tamper']['attempts']}",
            "determinism_differ": c["determinism"]["differ"]}
    raw = {}
    for eco in args.only:
        print(f"run {eco}: answering every query (cold, then warm)", flush=True)
        res = evaluate.run_eco(eco, cfg, mods)
        raw[eco] = res["rows"]
        summary["ecosystems"][eco] = report.aggregate(eco, res, cfg)
    summary["check"] = {k: (v or {}) for k, v in summary["check"].items()}
    summary["gates"] = report.gates(summary, cfg)
    me = resource.getrusage(resource.RUSAGE_SELF)
    scale = 1 if sys.platform == "darwin" else 1024
    summary["resources"] = {"wall_s": time.time() - t0, "cpu_s": me.ru_utime + me.ru_stime,
                            "peak_rss_mib": me.ru_maxrss * scale / 2**20}
    common.save_json(out_dir / "summary.json", summary)
    common.zsave(out_dir / "queries.json.zst", raw, level=9)
    (out_dir / "report.md").write_text(report.render(summary, cfg))
    print(f"wrote {common.rel(out_dir)}/{{summary.json,report.md,queries.json.zst}}")
    for g in summary["gates"]:
        print(f"  gate {g['ecosystem']}: {g['gate']} = {g['value']} "
              f"({'pass' if g['pass'] else 'FAIL'}; UNSCORED)")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("command", choices=("build", "check", "run"))
    p.add_argument("--only", default="rust,jvm,ts")
    args = p.parse_args()
    args.only = [x for x in args.only.split(",") if x]
    unknown = set(args.only) - set(common.ECOSYSTEMS)
    if unknown:
        p.error("unknown ecosystem: " + ", ".join(sorted(unknown)))
    {"build": cmd_build, "check": cmd_check, "run": cmd_run}[args.command](args)


if __name__ == "__main__":
    main()
