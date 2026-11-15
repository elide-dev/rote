"""Experiment 09 command line: python -m rote09 {build,check,run,maintain}."""

import hashlib
import json
import os
import platform
import resource
import subprocess
import sys
import time
import tomllib
from datetime import datetime, timezone

from . import ext, paths


def load_cfg():
    ev = tomllib.loads(paths.EVALUATION.read_text())
    pf = tomllib.loads(paths.PROFILE.read_text())
    if ev.get("status") not in ("draft", "frozen") or pf.get("status") not in ("draft", "frozen"):
        raise SystemExit("config status must be draft or frozen")
    return ev, pf


def sh(cmd):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, cwd=paths.HERE)
        return (p.stdout + p.stderr).strip()
    except OSError:
        return None


def environment():
    return {
        "commit": sh(["git", "rev-parse", "HEAD"]),
        "dirty": bool(sh(["git", "status", "--porcelain", "--", "."])),
        "os": platform.platform(), "machine": platform.machine(),
        "cpu": sh(["sysctl", "-n", "machdep.cpu.brand_string"]), "cpu_count": os.cpu_count(),
        "memory_bytes": sh(["sysctl", "-n", "hw.memsize"]),
        "python": sys.version.split()[0],
        "java": (sh(["java", "-version"]) or "").splitlines()[0:2],
        "loadavg_start": [round(x, 2) for x in os.getloadavg()],
        "evaluation_sha256": hashlib.sha256(paths.EVALUATION.read_bytes()).hexdigest(),
        "profile_sha256": hashlib.sha256(paths.PROFILE.read_bytes()).hexdigest(),
        "uv_lock_sha256": hashlib.sha256((paths.HERE / "uv.lock").read_bytes()).hexdigest(),
        "nice": os.nice(0),
    }


# ------------------------------------------------------------------ build

def build():
    ext.require("build")
    from . import inventory, store, trust
    trust.build_keys()
    inv = inventory.build()
    st = store.build(inv)
    ev, pf = load_cfg()
    resolved = {"launch_profile": pf, "layout_identity": st["profile"],
                "leaf_identity": st["leaf_identity"], "fact_schema": st["fact_schema"],
                "inventory": inv["descriptor"], "inventory_descriptor_digest": inv["descriptor_digest"],
                "provenance": ext.provenance()}
    (paths.STAGES / "profile.json").write_text(json.dumps(resolved, indent=1, sort_keys=True))
    print("build: wrote build/stages/{inventory,profile}.json and build/store/", flush=True)


# ------------------------------------------------------------------ check

def check():
    """End-to-end subset on real data; nonzero on any disagreement."""
    ext.require("check")
    from . import codec, inventory, lifecycle, serve, store, trust
    ev, pf = load_cfg()
    inv, st = inventory.load(), store.load()
    problems = []
    out = {}
    # 1. Codec: a seeded sample of units' leaves through truffledata.
    c = codec.verify(inv, st, ev["codec"], sample=12)
    out["codec"] = c
    if c["mismatch_count"] or c["error_count"] or c["decode_rejections"] or not c["leaves"]:
        problems.append(f"codec: {c['mismatch_count']} mismatches, {c['error_count']} errors, "
                        f"{len(c['decode_rejections'])} decode rejections")
    # 2. Answers equal 00's answer() on a subset, both stores.
    pilot = serve.Pilot(inv, st, ev, pf)
    tr = trust.Trust(inv, pf["trust"])
    n = ev["check"]["queries_per_op"]
    for mode in ("diagnostic", "lopo"):
        m = pilot.run_mode(mode, tr, consumers=ev["check"]["consumers"], limit=n)
        rows = m["rows"]
        servd = {op: sum(1 for r in rows if r["op"] == op and r["status"].startswith("served"))
                 for op in serve.OPS}
        bad_decl = [r["id"] for r in rows if r["op"] == "declaration" and r.get("ok") is False]
        e = m["engine"]
        out[mode] = {"served": servd, "decl_mismatches": bad_decl,
                     "engine_mismatches": e["answer_mismatches"], "engine_failures": e["failures"],
                     "engine_queries": e["queries"], "examples": e["mismatch_examples"]}
        if bad_decl or e["answer_mismatches"] or e["failures"]:
            problems.append(f"{mode}: decl mismatches {len(bad_decl)}, engine mismatches "
                            f"{e['answer_mismatches']}, engine failures {e['failures']}")
        if mode == "diagnostic" and min(servd.values()) == 0:
            problems.append(f"diagnostic: an operation was never served ({servd}); "
                            "the check would be vacuous")
        print(f"check {mode}: served {servd}; decl mismatches {len(bad_decl)}; engine "
              f"{e['queries']} queries, {e['answer_mismatches']} mismatches, "
              f"{e['failures']} failures", flush=True)
    # 3. Refusal paths: withdrawn, replay, restart, rotation, outage, stale, unsupported.
    life_cfg = dict(ev["lifecycle"], consumer=ev["check"]["consumers"][0])
    life = lifecycle.run(pilot, inv, trust.Trust(inv, pf["trust"]), None, life_cfg)
    out["lifecycle"] = life
    for k, v in life["checks"].items():
        print(f"check lifecycle {k}: {'pass' if v else 'FAIL'}", flush=True)
        if not v:
            problems.append(f"lifecycle check {k} failed")
    for k in ("withdrawn_served", "stale_deadline_served", "unsupported_served"):
        if life[k]:
            problems.append(f"lifecycle {k} = {life[k]}")
    # 4. Power: a gate that ignores trust exclusions must be caught by these checks.
    orig = serve.Pilot.reason

    def leaky(self, v, u, op):
        r = orig(self, v, u, op)
        return None if r and r.startswith("trust:") else r
    serve.Pilot.reason = leaky
    try:
        mutant = lifecycle.run(serve.Pilot(inv, st, ev, pf), inv, trust.Trust(inv, pf["trust"]),
                               None, life_cfg)
    finally:
        serve.Pilot.reason = orig
    caught = [k for k, v in mutant["checks"].items() if not v]
    out["power"] = {"mutant": "gate ignores trust exclusions", "caught_by": caught,
                    "withdrawn_served": mutant["withdrawn_served"]}
    print(f"check power: trust-ignoring gate caught by {caught}", flush=True)
    if not caught or not mutant["withdrawn_served"]:
        problems.append("power: a gate that ignores trust exclusions was not caught")
    (paths.BUILD / "check").mkdir(parents=True, exist_ok=True)
    (paths.BUILD / "check" / "summary.json").write_text(
        json.dumps({"problems": problems, **out}, indent=1, sort_keys=True, default=str))
    if problems:
        for p in problems:
            print("CHECK FAILED:", p, file=sys.stderr)
        raise SystemExit(1)
    print("check: end-to-end subset equals 00's answers; refusal paths behave", flush=True)


# ------------------------------------------------------------------ run

def maintain():
    from . import inventory, maintain as m
    m.run(inventory.load())


def run():
    ext.require("run")
    t0 = time.time()
    started = datetime.now(timezone.utc).isoformat()
    env = environment()
    ev, pf = load_cfg()
    from . import codec, inventory, lifecycle, report, serve, store, trust
    inv, st = inventory.load(), store.load()
    if inv["descriptor_digest"] != json.loads((paths.STAGES / "profile.json").read_text()) \
            ["inventory_descriptor_digest"]:
        raise SystemExit("build outputs disagree: run `make clean build`")
    print("run: maintenance sequence (04) in a separate process", flush=True)
    subprocess.run([sys.executable, "-m", "rote09", "maintain"], check=True, cwd=paths.HERE)
    maint = json.loads((paths.STAGES / "maintenance.json").read_text())
    print("run: codec verification (01, truffledata)", flush=True)
    cod = codec.verify(inv, st, ev["codec"])
    pilot = serve.Pilot(inv, st, ev, pf)
    tr = trust.Trust(inv, pf["trust"])
    modes = {}
    for mode in ev["workload"]["stores"]:
        print(f"run: serving path, {mode} store", flush=True)
        modes[mode] = pilot.run_mode(mode, tr)
    print("run: lifecycle through the serving path", flush=True)
    life = lifecycle.run(pilot, inv, trust.Trust(inv, pf["trust"]), maint, ev["lifecycle"])
    # Refresh cost on the main world: one renewal round and one client refresh.
    renew = tr.renew_all()
    c0 = inv["consumers"][0]
    cl = tr.client("refresh-probe")
    tr.accept_closure(cl, c0["deps"])
    purls = sorted({tr.purl_of[k] for k in c0["deps"] if k in tr.purl_of})
    tq = time.process_time()
    tr.refresh_all(cl, purls)
    refresh_cpu = time.process_time() - tq
    s = {m: report.summarize_mode(modes[m]) for m in modes}
    n_ctx = len(inv["consumers"]) + len(inv["failed"])
    failed_share = len(inv["failed"]) / n_ctx if n_ctx else None
    trust_runs = [r["trust"] for r in modes["lopo"]["runs"]]
    criteria = report.evaluate(ev["budgets"], st, s["lopo"], s["diagnostic"], cod, maint, life,
                               trust_runs, failed_share)
    decision = report.decide(criteria, life["checks"])
    tc = pf["trust"]
    rounds_per_day = 24 / (tc["status_validity_h"] * tc["renew_fraction"])
    istats, sstats = inv["stats"], st["stats"]
    costs = {
        "initial production (00 rustdoc CPU, reused)": f"{istats['producer_cpu_s']:.0f} s CPU for "
        f"{istats['units']} units",
        "pilot encoding": f"trees {sstats['tree_encode_cpu_s']:.1f} s, leaves "
        f"{sstats['leaf_encode_cpu_s']:.1f} s CPU (Python); truffledata re-encode "
        f"{cod['jvm_user_s'] + cod['jvm_sys_s']:.1f} s JVM CPU (verification, incl. startup)",
        "storage": f"trees {sstats['tree_bytes'] / 2**20:.1f} MiB (placeholder JSON), leaves "
        f"{sstats['leaf_bytes'] / 2**20:.1f} MiB raw / {sstats['leaf_zst_bytes'] / 2**20:.1f} MiB "
        f"zstd-3 in {sstats['leaf_objects']} objects; {sstats['tree_objects']} tree objects",
        "operator publication": f"{tr.publish_signatures} signatures, {tr.publish_cpu_s:.2f} s CPU "
        f"for {istats['purls']} purls / {istats['units']} roots",
        "refresh (renewal round)": f"{renew['signatures']} signatures, {renew['cpu_s']:.2f} s CPU; "
        f"{rounds_per_day:.1f} rounds/day under v24h => {renew['signatures'] * rounds_per_day:.0f} "
        f"signatures/day",
        "client refresh (one consumer closure)": f"{refresh_cpu * 1000:.0f} ms CPU for "
        f"{len(purls)} purls",
        "client acceptance (per consumer, lopo)": f"p50 "
        f"{report.pct([t['cpu_s'] for t in trust_runs], 0.5) * 1000:.0f} ms, p95 "
        f"{report.pct([t['cpu_s'] for t in trust_runs], 0.95) * 1000:.0f} ms CPU; bytes p95 "
        f"{report.pct([t['bytes'] for t in trust_runs], 0.95) / 1024:.0f} KiB",
        "withdrawal (04 unit strategy)": "; ".join(
            f"{t['label'].split(' (')[0]} {t['cpu_s'].get('unit', 0):.3f} s (clean "
            f"{t['cpu_s'].get('clean', 0):.3f} s)" for t in maint["scenarios"]["campaign"]
            ["transitions"] if t["label"].startswith("withdraw")),
        "maintenance run": f"{maint['elapsed_s']:.0f} s wall, peak RSS "
        f"{maint['peak_rss_bytes'] / 2**30:.2f} GiB (separate process)",
    }
    unmeasured = [
        "Network: latency and transfer time are not simulated on the serving path; bytes and "
        "objects are counted. 05's acceptance CPU is measured, its network is not used here.",
        "Declaration trees use the PLACEHOLDER encoding placeholder-json-v0 (02/03): no Bebop "
        "schema exists for tree objects. Their bytes are placeholder bytes.",
        "The served leaf reader is 06's Rust strict validator; truffledata (01, JVM) verifies "
        "every served leaf's bytes offline but is not on the query path. SVM/native is unmeasured.",
        "ExportLeaf is 06-local (no 01 evidence beyond this pilot's truffledata byte equality).",
        "Trust: local keys, log, witnesses and simulated clock (05); no public log, witness "
        "network, HSM or Sigstore. Availability under outages (min_fresh_share_connected) and "
        "end-to-end withdrawal observation time are 05's measurements, not repeated here.",
        "08's supported compatibility matrix is pending; the pilot supports one named "
        "combination (rote09-c1) and refuses others.",
        "Version bumps between consecutive releases: 00 pins one lockfile per project; 04's "
        "fixtures cover them, the pilot's content update is a dependency refresh between real "
        "configurations (04 campaign).",
        "Search (07) is not in the launch profile: no search projection is served.",
        "Solver integration, backtracking, cancellation and speculative retrieval (PIPE-12): "
        "no solver-integrated client.",
        "Concurrent maintenance during queries: maintenance runs in its own process, not "
        "interleaved with the timed workload; cold/warm are separate repetitions only.",
        "Per-operation memory on the Python path (only the engine reports per-query allocation).",
        "Producer cost is 00's measured rustdoc CPU, reused; nothing is re-extracted.",
    ]
    result = {
        "experiment": "09-end-to-end-pilot", "started_utc": started,
        "evaluation": {"revision": ev["revision"], "status": ev["status"]},
        "scored": ev["status"] == "frozen", "environment": env,
        "profile": pf, "provenance": ext.provenance(),
        "inventory": {"descriptor": inv["descriptor"], "stats": istats, "failed": inv["failed"],
                      "refused": list(inv["refused"].values())},
        "store": {k: st[k] for k in ("profile", "leaf_identity", "fact_schema", "stats",
                                     "refused_leaves", "objects_sha256")},
        "codec": cod, "maintenance": maint, "lifecycle": life,
        "modes": s, "criteria": criteria, "decision": decision, "costs": costs,
        "unmeasured": unmeasured, "elapsed_s": time.time() - t0,
        "peak_rss_bytes": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        "commands": ["make build", "make check", "make run"],
    }
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = paths.RESULTS / f"{stamp}-{(env['commit'] or 'nogit')[:8]}{'-dirty' if env['dirty'] else ''}"
    out.mkdir(parents=True, exist_ok=True)
    (out / "summary.json").write_text(json.dumps(result, indent=1, sort_keys=True, default=str))
    from compression import zstd
    raw = {m: modes[m]["rows"] for m in modes}
    (out / "queries.json.zst").write_bytes(zstd.compress(json.dumps(raw, default=str).encode(), 10))
    (out / "report.md").write_text(report.render(result))
    print(f"run: wrote {out.relative_to(paths.HERE)}/report.md — decision (draft): "
          f"{decision['decision']}", flush=True)
    integrity = [k for k in report.CORRECTNESS if criteria[k]["pass"] is False] + \
        decision["failed_checks"]
    if integrity:
        print(f"correctness/refusal failures (recorded in the report): {integrity}",
              file=sys.stderr)
        raise SystemExit(1)


def main():
    if len(sys.argv) < 2:
        raise SystemExit("usage: python -m rote09 {build,check,run,maintain}")
    cmd = sys.argv[1]
    {"build": build, "check": check, "run": run, "maintain": maintain}.get(
        cmd, lambda: (_ for _ in ()).throw(SystemExit(f"unknown command {cmd}")))()


if __name__ == "__main__":
    main()
