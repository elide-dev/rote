"""Render report.md from a run summary."""

from .run import PHASES, SEL_BINS, SIZE_BINS


def ms(v):
    if v is None:
        return "-"
    if v < 0.01:
        return f"{v * 1000:.2f} µs"
    if v < 1:
        return f"{v * 1000:.0f} µs"
    return f"{v:.2f} ms"


def kib(v):
    return "-" if v is None else f"{v / 1024:.0f} KiB" if v < 2**20 else f"{v / 2**20:.1f} MiB"


def pct(v):
    return "-" if v is None else f"{v * 100:+.0f}%"


def render(r, cfg):
    env = r["environment"]
    out = []
    w = out.append
    status = "SCORED" if r["scored"] else "UNSCORED: draft contract `evaluation-v1`"
    w(f"# Experiment 06 — query execution: {status}\n")
    w(f"Run started {r['started_utc']}, commit `{(env['commit'] or 'nogit')[:12]}`"
      f"{' (dirty tree)' if env['dirty'] else ''}. {env['cpu']}, {env['cpu_count']} CPUs, "
      f"{env['os']}. {env['rustc']}. Load average before/after: "
      f"{', '.join(f'{x:.1f}' for x in env['load_average_before'])} / "
      f"{', '.join(f'{x:.1f}' for x in env['load_average_after'])}. {env['background']}\n")
    feats = r["features"]
    on = sorted(k for k, v in feats["runtime_detected"].items() if v)
    off = sorted(k for k, v in feats["runtime_detected"].items() if not v)
    w(f"**CPU features** ({feats['arch']}, {feats['endian']}-endian), detected at runtime: "
      f"{', '.join(on)}. Not detected: {', '.join(off) or 'none'}. Compile-time target "
      f"features: {', '.join(feats['compile_time_target_features']) or 'none'}. "
      f"{feats['kernel_notes']} Clock resolution {feats['timer_resolution_ns']} ns: sub-µs "
      f"warm samples are quantized to it. Authentication: {feats['authentication']}.\n")
    w(f"Variants measured: {', '.join(r['variants'])}. "
      + ("Unavailable: " + "; ".join(f"{u['variant']} ({u['reason']})"
                                     for u in r["variants_unmeasured"]) + "."
         if r["variants_unmeasured"] else "No configured variant was unavailable.") + "\n")

    v = r["verdict"]
    w("## Correctness\n")
    checked = sum(c["checked"] for c in r["correctness"])
    w(f"- {checked} answers compared with experiment 00's own `answer()` digests "
      f"(every real query under every variant and leafing; decode-then-project on the timed "
      f"subset; every timed cold and warm repetition): **{v['answer_mismatches']} mismatches**.")
    w(f"- Validator verdicts across scalar/autovec/NEON kernels on every real leaf: "
      f"**{v['validator_disagreements']} disagreements**, {v['rejected_objects']} rejected objects.")
    if r["check"]:
        c = r["check"]
        w(f"- `make check`: {c['checks']} checks, {c['failure_count']} failures "
          f"({c['counts'].get('valid_cases', 0)} fixture cases at start offsets 0..63 and against "
          f"a guard page, {c['counts'].get('truncations', 0)} truncations, "
          f"{c['counts'].get('mutants', 0)} mutants of which "
          f"{c['counts'].get('mutants_accepted', 0)} accepted).")
    else:
        w("- `make check` summary not found (run `make check` first to include it).")
    w("")

    t = r["trace"]
    w("## Workload\n")
    w(f"Experiment 00's sampled queries (seed {t['source']['query_seed']}): "
      f"{t['real_queries_by_op']} over {t['stats']['runs']} successful runs "
      f"(failed in 00: {', '.join(t['stats']['failed_runs']) or 'none'}). "
      f"{t['units']} units, {t['objects']} leaf objects. Timed: the first "
      f"{r['run_config']['timed_queries_per_op_per_run']} per operation per run, "
      f"{r['run_config']['cold_repetitions']} cold and {r['run_config']['warm_repetitions']} warm "
      f"repetitions after {r['run_config']['warmup']} warm-up, variant order rotated per query. "
      f"Percentiles are over all repetitions of all timed queries.\n")
    w("| Leafing | Objects | Bytes | Largest | zstd bytes | Materialized | Column start mod 16 (min-max count) |")
    w("| --- | --- | --- | --- | --- | --- | --- |")
    for o in r["objects"]:
        h = o["target_or_name_column_offset_mod16"]
        w(f"| {o['leafing']} | {o['objects']} | {kib(o['bytes'])} | {kib(o['max_bytes'])} | "
          f"{kib(o['compressed_bytes'])} | {kib(o['materialized_bytes'])} | {min(h)}-{max(h)} |")
    w("")

    w("## Real traces: complete query latency\n")
    w("Cold = compressed object in memory → zstd → SHA-256 → strict validation → (conversion) → "
      "predicate → retrieval and sort. Warm = validated views (and materialized buffers) cached; "
      "decode-then-project still decodes per query. Phase columns are means.\n")
    for leafing in cfg["leafings"]["names"]:
        for op in cfg["workload"]["operations"]:
            for mode in ("cold", "warm"):
                w(f"**{leafing} / {op} / {mode}**\n")
                w("| Variant | p50 | p95 | p99 | max | q/s | " +
                  " | ".join(p for p in PHASES if mode == "cold" or p in ("convert", "predicate", "retrieve")) +
                  " | alloc p50 | peak p95 | vs scalar p50/p95 |")
                cols = [p for p in PHASES if mode == "cold" or p in ("convert", "predicate", "retrieve")]
                w("| --- " * (7 + len(cols) + 2) + "|")
                for var in r["variants"]:
                    g = r["stats"].get(f"real|{leafing}|{op}|{mode}|{var}")
                    if not g:
                        continue
                    rel = r["relative_to_reference"].get(f"{leafing}|{op}|{mode}|{var}", {})
                    w(f"| {var} | {ms(g['p50_ms'])} | {ms(g['p95_ms'])} | {ms(g['p99_ms'])} | "
                      f"{ms(g['max_ms'])} | {g['queries_per_s']:.0f} | " +
                      " | ".join(ms(g["phases_mean_ms"][p]) for p in cols) +
                      f" | {kib(g['alloc_bytes_p50'])} | {kib(g['peak_bytes_p95'])} | "
                      f"{pct(rel.get('p50_improvement'))} / {pct(rel.get('p95_improvement'))} |")
                g = r["stats"].get(f"real|{leafing}|{op}|{mode}|scalar")
                if g:
                    tp = ", ".join(f"{k.replace('_', ' ')} {v:.0f}" for k, v in g["throughput"].items())
                    w(f"\nScalar: {g['leaves_mean']:.1f} leaves and {kib(g['leaf_bytes_mean'])} per "
                      f"query on average, {g['leaves_skipped_mean']:.1f} leaves skipped by the "
                      f"dictionary predicate; {tp}.")
                w("")

    w("## Materialization break-even (real traces)\n")
    w("Per query: mat-neon's cold conversion time ÷ (direct warm total − mat-neon warm total). "
      "\"Never\" counts queries where materialized warm execution was not faster.\n")
    w("| Leafing / op / against | Queries | Never | Median queries to break even | p90 |")
    w("| --- | --- | --- | --- | --- |")
    for k, be in r["break_even"].items():
        med = be["break_even_queries_p50"]
        p90 = be["break_even_queries_p90"]
        w(f"| {k} | {be['queries']} | {be['no_break_even']} | "
          f"{'-' if med is None else f'{med:.1f}'} | {'-' if p90 is None else f'{p90:.1f}'} |")
    w("")

    w("## Warm latency by largest leaf and selectivity (real traces, p50 / p95)\n")
    for leafing in cfg["leafings"]["names"]:
        for op in cfg["workload"]["operations"]:
            for dim, names in (("size", [n for _, n in SIZE_BINS]),
                               ("selectivity", [n for _, n in SEL_BINS])):
                rows = []
                for name in names:
                    cells, n = [], None
                    for var in r["variants"]:
                        b = r["binned"].get(f"{leafing}|{op}|{var}|{dim}|{name}")
                        if b:
                            n = b["n"]
                        cells.append("-" if not b else f"{ms(b['p50_ms'])} / {ms(b['p95_ms'])}")
                    if n:
                        rows.append(f"| {name} | {n} | " + " | ".join(cells) + " |")
                if rows:
                    w(f"**{leafing} / {op} by {dim}**\n")
                    w("| Bin | Samples | " + " | ".join(r["variants"]) + " |")
                    w("| --- " * (2 + len(r["variants"])) + "|")
                    out.extend(rows)
                    w("")

    w("## Synthetic single-leaf RefLeafs (kernel break-even; not real data)\n")
    w("Warm p50 total per variant; cold p50 total in parentheses. Selectivity 0 means exactly one "
      "matching row.\n")
    syn = sorted({(int(k.split("|")[5]), float(k.split("|")[6])) for k in r["stats"]
                  if k.startswith("synthetic|unit|")})
    w("| Rows | Selectivity | " + " | ".join(r["variants"]) + " |")
    w("| --- " * (2 + len(r["variants"])) + "|")
    for rows, sel in syn:
        cells = []
        for var in r["variants"]:
            wg = r["stats"].get(f"synthetic|unit|references|warm|{var}|{rows}|{sel}")
            cg = r["stats"].get(f"synthetic|unit|references|cold|{var}|{rows}|{sel}")
            cells.append(f"{ms(wg and wg['p50_ms'])} ({ms(cg and cg['p50_ms'])})")
        w(f"| {rows} | {sel} | " + " | ".join(cells) + " |")
    w("")

    w(f"## Budgets ({'frozen' if r['scored'] else 'DRAFT: would-pass only, not a verdict'})\n")
    w("| Budget | Value | Threshold | Would pass | Note |")
    w("| --- | --- | --- | --- | --- |")
    for c in v["checks"]:
        val = c["value"]
        val = "-" if val is None else f"{val:.3f}" if isinstance(val, float) else str(val)
        w(f"| {c['budget']} | {val} | {c['op']} {c['threshold']} | "
          f"{'-' if c['pass'] is None else 'yes' if c['pass'] else 'NO'} | {c['note']} |")
    w("")
    w(f"Optimizations against `{cfg['variants']['reference']}` (keep only if p50 and p95 both "
      f"improve by ≥ {cfg['budgets']['min_kept_improvement']:.0%}):\n")
    w("| Leafing | Op | Mode | Variant | p50 | p95 | Would keep |")
    w("| --- | --- | --- | --- | --- | --- | --- |")
    for o in v["optimizations"]:
        w(f"| {o['leafing']} | {o['op']} | {o['mode']} | {o['variant']} | "
          f"{pct(o['p50_improvement'])} | {pct(o['p95_improvement'])} | "
          f"{'yes' if o['keep'] else 'no'} |")
    w("")

    w("## Unmeasured\n")
    for u in r["unmeasured"]:
        w(f"- **{u['what']}**: {u['why']}.")
    w("")
    e = r["engine"]
    w(f"Engine: {e['sample_count']} raw samples (`samples.json.zst`), {e['wall_s']:.0f} s, process "
      f"max RSS {kib(e['max_rss_bytes'])} (dominated by holding every leaf of a leafing decoded "
      f"and materialized for the warm runs, not by any one query). Total run {r['wall_s']:.0f} s.\n")
    w("No decision is recorded: the contract is a draft. See README.md for open decisions.")
    return "\n".join(out) + "\n"
