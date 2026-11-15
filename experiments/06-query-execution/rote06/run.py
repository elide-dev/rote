"""`make run`: trace -> engine bench -> summary.json + report.md (+ raw samples).

The engine does all timing; this module only prepares inputs, records the
environment, aggregates raw samples, and applies the (draft) budgets.
"""

import hashlib
import json
import os
import platform
import statistics
import subprocess
import sys
import time
from collections import defaultdict
from compression import zstd
from datetime import datetime, timezone

from . import paths, trace

PHASES = ("decompress", "authenticate", "validate", "convert", "predicate", "retrieve")


def pct(values, q):
    if not values:
        return None
    values = sorted(values)
    return values[min(len(values) - 1, max(0, round(q * (len(values) - 1))))]


def sh(cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, check=True,
                              cwd=paths.HERE).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def environment(cfg, load_before):
    return {
        "commit": sh(["git", "rev-parse", "HEAD"]),
        "dirty": bool(sh(["git", "status", "--porcelain", "--", "."])),
        "os": platform.platform(), "machine": platform.machine(),
        "cpu": sh(["sysctl", "-n", "machdep.cpu.brand_string"]) or platform.processor(),
        "cpu_count": os.cpu_count(),
        "memory_bytes": int(sh(["sysctl", "-n", "hw.memsize"]) or 0) or None,
        "rustc": sh(["rustc", "-V"]), "cargo": sh(["cargo", "-V"]),
        "python": platform.python_version(),
        "engine_sha256": hashlib.sha256(paths.ENGINE.read_bytes()).hexdigest(),
        "cargo_lock_sha256": hashlib.sha256(
            (paths.HERE / "engine" / "Cargo.lock").read_bytes()).hexdigest(),
        "config": str(paths.CONFIG.relative_to(paths.HERE)), "config_sha256": cfg["_sha256"],
        "schema_sha256": hashlib.sha256(paths.SCHEMA.read_bytes()).hexdigest(),
        "load_average_before": load_before,
        "load_average_after": list(os.getloadavg()),
        "background": "Shared host: another experiment worker may be running concurrently. "
                      "The engine is single-threaded and not niced; numbers are noisy.",
    }


def group_stats(rows):
    totals = [r["m"]["total_ns"] for r in rows]
    n = len(rows)
    mean = statistics.fmean(totals)
    phases = {p: statistics.fmean(r["m"]["phases_ns"][p] for r in rows) / 1e6 for p in PHASES}
    leaf_bytes = sum(r["m"]["leaf_bytes"] for r in rows)
    throughput = {}
    for p in ("decompress", "authenticate", "validate"):
        ns = sum(r["m"]["phases_ns"][p] for r in rows)
        if ns:
            throughput[f"{p}_mib_per_s"] = leaf_bytes / 2**20 / (ns / 1e9)
    scanned = sum(r["m"]["rows_scanned"] for r in rows)
    pred_ns = sum(r["m"]["phases_ns"]["predicate"] for r in rows)
    if pred_ns and scanned:
        throughput["predicate_mrows_per_s"] = scanned / 1e6 / (pred_ns / 1e9)
    return {
        "n": n,
        "p50_ms": pct(totals, 0.5) / 1e6, "p90_ms": pct(totals, 0.9) / 1e6,
        "p95_ms": pct(totals, 0.95) / 1e6, "p99_ms": pct(totals, 0.99) / 1e6,
        "max_ms": max(totals) / 1e6, "mean_ms": mean / 1e6,
        "queries_per_s": 1e9 / mean if mean else None,
        "phases_mean_ms": phases,
        "alloc_bytes_p50": pct([r["m"]["alloc_bytes"] for r in rows], 0.5),
        "alloc_bytes_p95": pct([r["m"]["alloc_bytes"] for r in rows], 0.95),
        "alloc_calls_p50": pct([r["m"]["alloc_calls"] for r in rows], 0.5),
        "peak_bytes_p95": pct([r["m"]["peak_bytes"] for r in rows], 0.95),
        "peak_bytes_max": max(r["m"]["peak_bytes"] for r in rows),
        "leaves_mean": statistics.fmean(r["m"]["leaves"] for r in rows),
        "leaf_bytes_mean": leaf_bytes / n,
        "rows_scanned_mean": scanned / n,
        "leaves_skipped_mean": statistics.fmean(r["m"]["leaves_skipped"] for r in rows),
        "fallbacks_total": sum(r["m"]["fallbacks"] for r in rows),
        "convert_bytes_mean": statistics.fmean(r["m"]["convert_bytes"] for r in rows),
        "throughput": throughput,
    }


SIZE_BINS = [(4096, "<4 KiB"), (32768, "4-32 KiB"), (262144, "32-256 KiB"), (None, ">=256 KiB")]
SEL_BINS = [(0.0, "no hits"), (0.001, "<0.1%"), (0.01, "0.1-1%"), (0.1, "1-10%"), (None, ">=10%")]


def size_bin(b):
    for limit, name in SIZE_BINS:
        if limit is None or b < limit:
            return name


def sel_bin(hits, rows):
    s = hits / rows if rows else 0.0
    if hits == 0:
        return "no hits"
    for limit, name in SEL_BINS[1:]:
        if limit is None or s < limit:
            return name


def summarize(bench, cfg):
    samples = bench["samples"]
    groups = defaultdict(list)
    for s in samples:
        key = (s["suite"], s["leafing"], s["op"], s["mode"], s["variant"])
        if s["suite"] == "synthetic":
            key += (s["extra"]["rows"], s["extra"]["selectivity"])
        groups[key].append(s)
    stats = {"|".join(map(str, k)): group_stats(v) for k, v in sorted(groups.items(), key=str)}

    ref = cfg["variants"]["reference"]
    variants = bench["variants"]
    leafings = cfg["leafings"]["names"]
    ops = cfg["workload"]["operations"]
    relative = {}
    for leafing in leafings:
        for op in ops:
            for mode in ("cold", "warm"):
                base = stats.get(f"real|{leafing}|{op}|{mode}|{ref}")
                if not base:
                    continue
                for v in variants:
                    g = stats.get(f"real|{leafing}|{op}|{mode}|{v}")
                    if g:
                        relative[f"{leafing}|{op}|{mode}|{v}"] = {
                            "p50_improvement": 1 - g["p50_ms"] / base["p50_ms"],
                            "p95_improvement": 1 - g["p95_ms"] / base["p95_ms"],
                            "p50_speedup": base["p50_ms"] / g["p50_ms"],
                            "p95_speedup": base["p95_ms"] / g["p95_ms"]}

    # Materialization break-even per query: conversion cost / warm saving.
    per_query = defaultdict(lambda: defaultdict(list))
    for s in samples:
        if s["suite"] != "real":
            continue
        qk = (s["leafing"], s["op"], s["run"], s["index"])
        per_query[qk][(s["mode"], s["variant"])].append(s["m"])
    break_even = {}
    for leafing in leafings:
        for op in ops:
            for against in ("scalar", "neon"):
                if "mat-neon" not in variants or against not in variants:
                    continue
                values, none = [], 0
                for qk, d in per_query.items():
                    if qk[0] != leafing or qk[1] != op:
                        continue
                    conv = statistics.median(m["phases_ns"]["convert"] for m in d[("cold", "mat-neon")])
                    w_mat = statistics.median(m["total_ns"] for m in d[("warm", "mat-neon")])
                    w_dir = statistics.median(m["total_ns"] for m in d[("warm", against)])
                    saving = w_dir - w_mat
                    if saving <= 0:
                        none += 1
                    else:
                        values.append(conv / saving)
                n = len(values) + none
                break_even[f"{leafing}|{op}|vs-{against}"] = {
                    "queries": n, "no_break_even": none,
                    "no_break_even_share": none / n if n else None,
                    "break_even_queries_p50": pct(values, 0.5),
                    "break_even_queries_p90": pct(values, 0.9)}

    # Real warm latency by leaf size and selectivity bins.
    bins = defaultdict(list)
    for s in samples:
        if s["suite"] == "real" and s["mode"] == "warm":
            m = s["m"]
            bins[(s["leafing"], s["op"], s["variant"], "size", size_bin(m["max_leaf_bytes"]))].append(
                m["total_ns"])
            bins[(s["leafing"], s["op"], s["variant"], "selectivity",
                  sel_bin(m["hits"], m["rows_in_scope"]))].append(m["total_ns"])
    binned = {"|".join(k): {"n": len(v), "p50_ms": pct(v, 0.5) / 1e6, "p95_ms": pct(v, 0.95) / 1e6}
              for k, v in sorted(bins.items())}
    return stats, relative, break_even, binned


def evaluate(cfg, bench, stats, relative, break_even, check_summary):
    b = cfg["budgets"]
    ref = cfg["variants"]["reference"]
    mism = sum(c["mismatch_count"] for c in bench["correctness"])
    disagree = sum(o["validator_disagreements"] for o in bench["objects"])
    rejected = sum(len(o["rejected"]) for o in bench["objects"])
    checks = []

    def add(name, value, op, limit, note=""):
        ok = None if value is None else (value <= limit if op == "<=" else value >= limit)
        checks.append({"budget": name, "value": value, "op": op, "threshold": limit,
                       "pass": ok, "note": note})

    add("required_answer_mismatches", mism, "<=", b["required_answer_mismatches"])
    add("required_validator_disagreements",
        disagree + (0 if check_summary and check_summary.get("passed") else 1), "<=",
        b["required_validator_disagreements"], "real objects + check fixtures")
    for op in cfg["workload"]["operations"]:
        g = stats.get(f"real|cut32k|{op}|warm|{ref}")
        add(f"max_warm_query_p95_ms[{op}]", g and g["p95_ms"], "<=", b["max_warm_query_p95_ms"],
            f"{ref}, cut32k")
        g = stats.get(f"real|cut32k|{op}|cold|{ref}")
        add(f"max_cold_query_p95_ms[{op}]", g and g["p95_ms"], "<=", b["max_cold_query_p95_ms"],
            f"{ref}, cut32k")
    peak = max((g["peak_bytes_max"] for k, g in stats.items() if k.startswith("real|")), default=None)
    add("max_query_peak_alloc_mib", peak and peak / 2**20, "<=", b["max_query_peak_alloc_mib"],
        "any variant, real traces")
    kept = []
    for k, r in sorted(relative.items()):
        leafing, op, mode, v = k.split("|")
        if v == ref:
            continue
        keep = r["p50_improvement"] >= b["min_kept_improvement"] and \
            r["p95_improvement"] >= b["min_kept_improvement"]
        kept.append({"leafing": leafing, "op": op, "mode": mode, "variant": v, "keep": keep,
                     "p50_improvement": r["p50_improvement"],
                     "p95_improvement": r["p95_improvement"]})
    for k, be in sorted(break_even.items()):
        add(f"max_materialization_break_even_queries[{k}]", be["break_even_queries_p50"], "<=",
            b["max_materialization_break_even_queries"],
            f"median over queries; {be['no_break_even']}/{be['queries']} queries never break even")
    return {"checks": checks, "optimizations": kept, "answer_mismatches": mism,
            "validator_disagreements": disagree, "rejected_objects": rejected}


UNMEASURED = [
    ("x86_64 SSE/AVX2/AVX-512 kernels", "host is aarch64 (Apple M5 Max); no x86 kernels are implemented"),
    ("SVE/SVE2 kernels", "not implemented; the host reports no SVE"),
    ("WASM / browser constrained clients (PERF-7, PERF-8)", "no WASM build; scalar and simd128 paths unmeasured"),
    ("truffledata (JVM/SVM) batch access", "no JVM or native-image path here; 01 measured BebopSpan on HotSpot only for its own workload"),
    ("Arrow buffers", "no Arrow dependency; native 64-byte-aligned, padded u32 blocks stand in for an Arrow-like compute layout"),
    ("declaration lookups", "point reads by path, not column scans; out of scope"),
    ("relationship postings / references-by-target index", "no postings or out-reference facet exists (02 left MODEL-7 unbuilt); every leaf of every in-scope unit is read"),
    ("float columns: NaN, signed zero, numeric comparison", "the leaf schemas have no float columns; QUERY-7 float semantics are not exercised"),
    ("offsets columns (ENC-18 variable-width)", "pilot-v1 leaves carry strings in a Bebop string set, not offsets columns; only count/length overflow and truncation are tested"),
    ("SIMD UTF-8 and dictionary-order validation", "every variant shares the scalar string checks; only the index-domain check is vectorized"),
    ("disk and network I/O, delivery packs", "compressed objects are held in memory; file and transfer time excluded"),
    ("cold CPU caches", "cold means no decoded/validated state; CPU caches are not flushed between repetitions"),
    ("materialized-buffer maintenance", "identity (ObjectId + conversion revision) is tested; invalidation under lifecycle change (FRESH-3) is not exercised"),
    ("multi-threaded execution", "single-threaded engine"),
]


def main():
    t0 = time.time()
    cfg = trace.load_config()
    if not paths.ENGINE.is_file():
        raise SystemExit(f"engine not built ({paths.ENGINE.relative_to(paths.HERE)}): run make build")
    load_before = list(os.getloadavg())
    trace.main()
    bc = cfg["benchmark"]
    run_cfg = {"leafings": cfg["leafings"]["names"], "variants": cfg["variants"]["names"],
               "timed_queries_per_op_per_run": bc["timed_queries_per_op_per_run"],
               "warmup": bc["warmup"], "warm_repetitions": bc["warm_repetitions"],
               "cold_repetitions": bc["cold_repetitions"], "rotate_variants": bc["rotate_variants"],
               "synthetic_repetitions": cfg["synthetic"]["repetitions"]}
    (paths.BUILD / "run-config.json").write_text(json.dumps(run_cfg))
    out_raw = paths.BUILD / "bench.json"
    cmd = [str(paths.ENGINE), "bench", str(paths.TRACE), str(paths.BUILD / "run-config.json"),
           str(out_raw)]
    print("bench:", " ".join(os.path.relpath(c, paths.HERE) if c.startswith("/") else c
                             for c in cmd), flush=True)
    proc = subprocess.run(cmd)
    if not out_raw.is_file():
        raise SystemExit(f"engine bench failed with exit {proc.returncode} and wrote nothing")
    bench = json.loads(out_raw.read_text())
    check_path = paths.BUILD / "check" / "summary.json"
    check_summary = json.loads(check_path.read_text()) if check_path.is_file() else None
    env = environment(cfg, load_before)
    stats, relative, break_even, binned = summarize(bench, cfg)
    verdict = evaluate(cfg, bench, stats, relative, break_even, check_summary)
    manifest = json.loads((paths.TRACE / "manifest.json").read_text())
    real_q = [q for q in manifest["queries"] if q["suite"] == "real"]
    result = {
        "experiment": "06-query-execution", "revision": cfg["revision"], "status": cfg["status"],
        "scored": cfg["status"] == "frozen",
        "started_utc": datetime.fromtimestamp(t0, timezone.utc).isoformat(),
        "environment": env, "features": bench["features"],
        "commands": ["python -m rote06 trace", " ".join(
            os.path.relpath(c, paths.HERE) if c.startswith("/") else c for c in cmd)],
        "run_config": run_cfg, "mat_revision": bench["mat_revision"],
        "trace": {"source": manifest["source"], "stats": manifest["stats"],
                  "real_queries": len(real_q),
                  "real_queries_by_op": {op: sum(1 for q in real_q if q["op"] == op)
                                         for op in cfg["workload"]["operations"]},
                  "synthetic_queries": len(manifest["queries"]) - len(real_q),
                  "units": len(manifest["units"]), "objects": len(manifest["objects"]),
                  "objects_sha256": manifest["objects_sha256"]},
        "objects": bench["objects"], "correctness": bench["correctness"],
        "check": check_summary and {k: check_summary[k] for k in
                                    ("checks", "counts", "failure_count", "passed",
                                     "variants_checked", "kernels_checked")},
        "variants": bench["variants"], "variants_unmeasured": bench["variants_unmeasured"],
        "unmeasured": [{"what": w, "why": y} for w, y in UNMEASURED],
        "stats": stats, "relative_to_reference": relative, "break_even": break_even,
        "binned": binned, "verdict": verdict,
        "engine": {"sample_count": bench["sample_count"], "max_rss_bytes": bench["max_rss_bytes"],
                   "wall_s": bench["wall_s"], "exit": proc.returncode,
                   "failures": bench["failures"]},
        "wall_s": time.time() - t0,
    }
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = paths.RESULTS / f"{stamp}-{(env['commit'] or 'nogit')[:8]}"
    out.mkdir(parents=True, exist_ok=True)
    (out / "summary.json").write_text(json.dumps(result, indent=1, sort_keys=True))
    (out / "samples.json.zst").write_bytes(zstd.compress(json.dumps(bench["samples"]).encode(), 10))
    from . import report
    (out / "report.md").write_text(report.render(result, cfg))
    out_raw.unlink()
    print(f"run: {bench['sample_count']} samples, {verdict['answer_mismatches']} answer mismatches, "
          f"{verdict['validator_disagreements']} validator disagreements; "
          f"{'SCORED' if result['scored'] else 'UNSCORED (draft contract)'}; "
          f"wrote {out.relative_to(paths.HERE)} in {result['wall_s']:.0f} s", flush=True)
    if proc.returncode != 0 or bench["failures"]:
        sys.exit("run: integrity failure (answer mismatch, validator disagreement, or rejected object)")
