"""Experiment 13 — closure vector. Usage: python -m rote13 {build,fetch,check,run} [--only ...]."""

import argparse
import datetime
import json
import os
import platform
import subprocess
import sys
import time
import tomllib
from compression import zstd

from . import build, check, common, evaluate, report, sample, store12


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


def cmd_build(args):
    t0 = time.time()
    build.build(args.only)
    print(f"build: manifests for {', '.join(args.only)} in {time.time() - t0:.0f} s", flush=True)


def cmd_fetch(args):
    st = sample.fetch()
    common.save_json(common.SAMPLE / "fetch.json", st)


def cmd_check(args):
    check.main(args.only)


def cmd_run(args):
    cfg = config()
    reps_e = cfg["workload"]["establish_repetitions"]
    reps_m = cfg["workload"]["manifest_repetitions"]
    profiles = cfg["network_model"]["profiles"]
    t0 = time.time()
    out = {"establish": {}, "manifests": {}, "queries": {}}
    samples = []
    for eco in args.only:
        out["establish"][eco] = evaluate.establishment(eco, reps_e)
        st = store12.Store(eco)
        mans = evaluate.manifests(eco, st, reps_m)
        out["manifests"][eco] = [m["row"] for m in mans.values()]
        q, s = evaluate.queries(eco, st, mans, cfg["workload"]["timed_per_op_per_config"], profiles)
        out["queries"][eco] = q
        for x in s:
            x["ecosystem"] = eco
        samples += s
        st.close()
    out["corpus_dag"] = evaluate.corpus_dag()
    out["sample"] = sample.analyze() if (common.SAMPLE / "fetch.json").is_file() else None
    out["build"] = json.loads((common.BUILD / "build-summary.json").read_text())
    for eco in out["build"].values():
        for m in eco.get("manifests", []):
            m.pop("lock_key", None)
    out["run_wall_s"] = time.time() - t0
    out["environment"] = environment(cfg)
    commit = (git("rev-parse", "--short=8", "HEAD") or "nogit")
    stamp = datetime.datetime.now(datetime.UTC).strftime("%Y%m%dT%H%M%SZ")
    rd = common.RESULTS / f"{stamp}-{commit}"
    rd.mkdir(parents=True, exist_ok=True)
    common.save_json(rd / "summary.json", out)
    (rd / "samples.jsonl.zst").write_bytes(zstd.compress("\n".join(json.dumps(s) for s in samples).encode()))
    gate = report.gate(out, cfg)
    (rd / "report.md").write_text(report.render(out, cfg, gate, rd.name))
    common.save_json(rd / "gate.json", gate)
    print(f"run: wrote {common.rel(rd)} ({time.time() - t0:.0f} s); gate "
          f"{'UNSCORED (draft contract)' if cfg['status'] == 'draft' else ''}: "
          + ", ".join(f"{k} {'pass' if v['pass'] else 'FAIL'}" for k, v in gate.items()), flush=True)


def environment(cfg):
    return {"python": sys.version.split()[0], "platform": platform.platform(),
            "machine": platform.machine(), "cpu_count": os.cpu_count(),
            "commit": git("rev-parse", "HEAD"), "dirty": bool(git("status", "--porcelain", "--", ".")),
            "config_sha256": cfg["_sha256"], "contract_status": cfg["status"],
            "inputs": {"store12_index_sha256": {
                eco: common.sha((common.EXP12 / "build" / "store" / eco / store12.VARIANT / "index.json")
                                .read_bytes()) for eco in common.ECOSYSTEMS},
                "workload12_sha256": {eco: common.sha((common.EXP12 / "build" / "workload" /
                                                       f"{eco}.json.zst").read_bytes())
                                      for eco in common.ECOSYSTEMS}}}


def main():
    ap = argparse.ArgumentParser(prog="rote13")
    ap.add_argument("cmd", choices=["build", "fetch", "check", "run"])
    ap.add_argument("--only", default="rust,jvm,ts")
    args = ap.parse_args()
    args.only = [x for x in args.only.split(",") if x]
    {"build": cmd_build, "fetch": cmd_fetch, "check": cmd_check, "run": cmd_run}[args.cmd](args)


if __name__ == "__main__":
    main()
