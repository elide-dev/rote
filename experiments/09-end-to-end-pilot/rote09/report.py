"""Aggregate the pilot, evaluate the launch criteria, and render the report."""

import statistics

OPS = ("declaration", "prefix", "references")


def pct(values, q):
    values = sorted(v for v in values if v is not None)
    if not values:
        return None
    return values[min(len(values) - 1, max(0, round(q * (len(values) - 1))))]


def dist(values):
    values = [v for v in values if v is not None]
    return {"n": len(values), "p50": pct(values, 0.5), "p95": pct(values, 0.95),
            "p99": pct(values, 0.99), "max": max(values) if values else None}


def median(values):
    values = [v for v in values if v is not None]
    return statistics.median(values) if values else None


def served(row):
    return row["status"].startswith("served")


def summarize_mode(m, overhead_extra=None):
    """Per-run usefulness and work; per-op latency distributions (ms)."""
    runs = []
    by_run = {}
    for row in m["rows"]:
        by_run.setdefault(row["run"], []).append(row)
    for r in m["runs"]:
        rows = by_run.get(r["run"], [])
        cov = {}
        for op in OPS:
            ops = [x for x in rows if x["op"] == op]
            cov[op] = sum(1 for x in ops if served(x)) / len(ops) if ops else None
        served_cpu_s = sum((x.get("cold_ns") or 0) + x["gate_ns"] for x in rows if served(x)) / 1e9
        overhead = r["trust"]["cpu_s"] + r["select_s"] + served_cpu_s
        w = r["work"]
        base = w["declaration"]["base_cpu_s"]
        reuse = w["declaration"]["reuse_cpu_s"]
        fetched = r["fetched"]["tree_bytes"] + r["fetched"]["leaf_zst_bytes"] + r["trust"]["bytes"]
        runs.append({
            "run": r["run"], "unit_coverage": r["unit_coverage"], "query_coverage": cov,
            "served_stale": sum(1 for x in rows if x["status"] == "served-stale"),
            "fallback_reasons": _count(x["reason"] for x in rows if x["reason"]),
            "base_cpu_s": base, "reuse_cpu_s_00": reuse, "pilot_overhead_cpu_s": overhead,
            "avoided_share_00": w["declaration"]["avoided_share"],
            "avoided_share": (base - reuse - overhead) / base if base else None,
            "context_establishment_share": w["context_establishment_share"],
            "fetched_bytes": fetched, "fetched": r["fetched"], "trust": r["trust"],
            "trust_refused": len(r["trust_refused"]),
            "selection_root": r["selection_root"], "selection_bytes": r["selection_bytes"],
            "excluded": dict(r["excluded"]), "decisions": dict(r["decisions"]),
        })
    lat = {}
    for op in OPS:
        rows = [x for x in m["rows"] if x["op"] == op and served(x) and x.get("cold_ns") is not None]
        cold = [(x["cold_ns"] + x["gate_ns"]) / 1e6 for x in rows]
        warm = [(min(x["warm_ns"]) + x["gate_ns"]) / 1e6 for x in rows if x.get("warm_ns")]
        gate = [x["gate_ns"] / 1e6 for x in rows]
        lat[op] = {"cold_ms": dist(cold), "warm_ms": dist(warm), "gate_ms": dist(gate)}
    decl = [x for x in m["rows"] if x["op"] == "declaration" and served(x)]
    eng = [x["engine"]["cold"] for x in m["rows"] if x.get("engine") and x["engine"]["cold"]]
    validate_ns = sum(e["phases_ns"]["validate"] for e in eng)
    leaf_bytes = sum(e["leaf_bytes"] for e in eng)
    phases = {}
    for e in eng:
        for k, v in e["phases_ns"].items():
            phases[k] = phases.get(k, 0) + v
    eng_rows = [x for x in m["rows"] if x.get("engine")]
    return {
        "runs": runs,
        "unit_coverage_median": median(r["unit_coverage"] for r in runs),
        "query_coverage_median": {op: median(r["query_coverage"][op] for r in runs) for op in OPS},
        "query_coverage_pooled": {op: _pooled(m["rows"], op) for op in OPS},
        "avoided_share_median": median(r["avoided_share"] for r in runs),
        "avoided_share_00_median": median(r["avoided_share_00"] for r in runs),
        "context_establishment_median": median(r["context_establishment_share"] for r in runs),
        "fetched_bytes_max": max((r["fetched_bytes"] for r in runs), default=0),
        "latency": lat,
        "decl_objects": dist([x.get("objects") for x in decl]),
        "decl_mismatches": sum(1 for x in decl if x.get("ok") is False),
        "engine": m["engine"],
        "engine_cold_ms": dist([x["engine"]["cold"]["total_ns"] / 1e6 for x in eng_rows
                                if x["engine"]["cold"]]),
        "engine_warm_ms": dist([min(x["warm_ns"]) / 1e6 for x in eng_rows if x.get("warm_ns")]),
        "engine_peak_alloc_mib": max((max(x["engine"]["cold"]["peak_bytes"],
                                          x["engine"]["warm_peak_bytes"]) / 2**20
                                      for x in eng_rows if x["engine"]["cold"]), default=None),
        "engine_cold_phase_share": {k: v / sum(phases.values()) for k, v in phases.items()}
        if phases else {},
        "validate_ms_per_mib": (validate_ns / 1e6) / (leaf_bytes / 2**20) if leaf_bytes else None,
        "served": {op: sum(1 for x in m["rows"] if x["op"] == op and served(x)) for op in OPS},
        "queries": {op: sum(1 for x in m["rows"] if x["op"] == op) for op in OPS},
        "fallback_reasons": _count(x["reason"] for x in m["rows"] if x["reason"]),
    }


def _pooled(rows, op):
    ops = [x for x in rows if x["op"] == op]
    return sum(1 for x in ops if served(x)) / len(ops) if ops else None


def _count(it):
    out = {}
    for x in it:
        out[x] = out.get(x, 0) + 1
    return dict(sorted(out.items(), key=lambda kv: -kv[1]))


# ---------------------------------------------------------------------- criteria

def evaluate(b, st, s_lopo, s_diag, codec, maint, life, trust_runs, failed_share):
    """Launch criteria. Returns {name: {value, op, threshold, pass, source, note}}."""
    out = {}

    def add(name, value, op, source, note=""):
        thr = b[name]
        if value is None:
            ok = None
        elif op == ">=":
            ok = value >= thr
        elif op == "<=":
            ok = value <= thr
        else:
            ok = value == thr
        out[name] = {"value": value, "op": op, "threshold": thr, "pass": ok, "source": source,
                     "note": note}

    lat = s_diag["latency"]
    add("min_unit_coverage", s_lopo["unit_coverage_median"], ">=", "00 frozen",
        "median over consumers, lopo store, refusals in the denominator")
    for op in OPS:
        add(f"min_query_coverage_{op}", s_lopo["query_coverage_median"][op], ">=", "00 frozen",
            "served / sampled, lopo store")
    add("min_avoided_extraction_share", s_lopo["avoided_share_median"], ">=", "00 frozen",
        "00's accounting minus pilot overheads (trust acceptance, selection, served queries)")
    add("max_context_establishment_share", s_lopo["context_establishment_median"], "<=",
        "00 frozen")
    add("max_warm_query_p95_ms", max((lat[op]["warm_ms"]["p95"] or 0) for op in OPS), "<=",
        "00 frozen", "end-to-end served path, diagnostic store (every query served)")
    add("max_cold_query_p95_ms", max((lat[op]["cold_ms"]["p95"] or 0) for op in OPS), "<=",
        "00 frozen", "end-to-end served path, diagnostic store")
    add("max_fetched_bytes_per_run_mib", s_lopo["fetched_bytes_max"] / 2**20, "<=", "00 frozen",
        "tree objects (placeholder bytes) + leaves (zstd) + trust records, lopo")
    add("max_failed_run_share", failed_share, "<=", "00 frozen")
    mism = (s_lopo["decl_mismatches"] + s_diag["decl_mismatches"]
            + (s_lopo["engine"]["answer_mismatches"] or 0)
            + (s_diag["engine"]["answer_mismatches"] or 0)
            + (s_lopo["engine"]["failures"] or 0) + (s_diag["engine"]["failures"] or 0))
    add("required_answer_mismatches", mism, "<=", "00 frozen",
        "decl (LazyView) + engine answers + engine validation failures, both stores")
    add("required_codec_byte_mismatches", codec["mismatch_count"] + codec["error_count"], "<=",
        "01 draft", f"{codec['leaves']} leaves re-encoded by truffledata; verified share "
        f"{codec['verified_share']:.3f}")
    add("required_codec_validate_rejections", len(codec["decode_rejections"]), "<=", "01 draft",
        f"decode sample of {codec['decode_sample']}")
    add("max_validate_ms_per_mib", s_diag["validate_ms_per_mib"], "<=", "01 draft",
        "06's strict Rust validator over served leaves (not truffledata on the JVM)")
    add("max_decl_objects_p95", s_diag["decl_objects"]["p95"], "<=", "02 draft",
        "objects per cold decl lookup after the layer root")
    add("max_refused_leaves", len(st["refused_leaves"]), "<=", "02 draft")
    sc = maint["scenarios"]
    add("required_maintenance_mismatches", sum(s["unit_mismatches"] for s in sc.values()), "<=",
        "04 draft")
    add("required_stale_entries", sum(s["stale_entries"] for s in sc.values()), "<=", "04 draft")
    add("required_false_complete", sum(s["false_complete"] for s in sc.values()), "<=",
        "04 draft")
    add("max_update_lag_p95_s", max(s["unit_cpu_p95_s"] or 0 for s in sc.values()), "<=",
        "04 draft", "unit strategy CPU per transition")
    add("required_withdrawn_served", life["withdrawn_served"], "<=", "05 draft")
    add("required_stale_deadline_served", life["stale_deadline_served"], "<=", "05 draft")
    add("required_unsupported_as_complete", life["unsupported_served"], "<=", "pilot")
    add("max_cold_acceptance_cpu_p95_s", pct([t["cpu_s"] for t in trust_runs], 0.95), "<=",
        "05 draft", "measured CPU of accepting a consumer's closure; no simulated network")
    add("max_withdrawal_stop_h", None, "<=", "05 draft",
        "UNMEASURED end to end here: bounded by policy (status validity 24 h); 05 measured it")
    add("min_fresh_share_connected", None, ">=", "05 draft",
        "UNMEASURED here: needs 05's outage simulation; 05's draft run missed it")
    add("max_engine_warm_p95_ms", s_diag["engine_warm_ms"]["p95"], "<=", "06 draft")
    add("max_engine_cold_p95_ms", s_diag["engine_cold_ms"]["p95"], "<=", "06 draft")
    add("max_engine_peak_alloc_mib", s_diag["engine_peak_alloc_mib"], "<=", "06 draft")
    return out


CORRECTNESS = ("required_answer_mismatches", "required_codec_byte_mismatches",
               "required_codec_validate_rejections", "required_maintenance_mismatches",
               "required_stale_entries", "required_false_complete", "required_withdrawn_served",
               "required_stale_deadline_served", "required_unsupported_as_complete")
USEFULNESS = ("min_unit_coverage", "min_query_coverage_declaration", "min_query_coverage_prefix",
              "min_query_coverage_references", "min_avoided_extraction_share",
              "max_context_establishment_share")


def decide(criteria, life_checks):
    failed = [k for k, c in criteria.items() if c["pass"] is False]
    unmeasured = [k for k, c in criteria.items() if c["pass"] is None]
    bad_checks = [k for k, v in life_checks.items() if not v]
    corr = [k for k in failed if k in CORRECTNESS] + bad_checks
    useful = [k for k in failed if k in USEFULNESS]
    if corr:
        d = "redesign"
        why = "correctness or refusal criteria failed: " + ", ".join(corr)
    elif useful:
        d = "narrow/redesign"
        why = ("the serving path is correct, but usefulness misses 00's frozen thresholds: "
               + ", ".join(useful))
    elif failed:
        d = "narrow/redesign"
        why = "operational criteria failed: " + ", ".join(failed)
    elif unmeasured:
        d = "not accepted (unmeasured criteria)"
        why = "unmeasured criteria cannot pass: " + ", ".join(unmeasured)
    else:
        d = "proceed"
        why = "every criterion met"
    return {"decision": d, "why": why, "failed": failed, "unmeasured": unmeasured,
            "failed_checks": bad_checks}


# ---------------------------------------------------------------------- rendering

def f(x, digits=3):
    if x is None:
        return "—"
    if isinstance(x, bool):
        return "yes" if x else "no"
    if isinstance(x, float):
        return f"{x:.{digits}f}"
    return str(x)


def render(r):
    L = []
    a = L.append
    ev = r["evaluation"]
    a("# Experiment 09 — end-to-end pilot report")
    a("")
    if ev["status"] == "frozen":
        a(f"**Scored run** against `{ev['revision']}` (frozen).")
    else:
        a(f"**UNSCORED.** `{ev['revision']}` has status `{ev['status']}`; the launch criteria "
          "are proposals and no acceptance claim follows from this report.")
    a("")
    env = r["environment"]
    a(f"- Commit `{env['commit']}`{' (dirty tree)' if env['dirty'] else ''}; started "
      f"{r['started_utc']}; {env['cpu']} ({env['cpu_count']} CPUs), {env['os']}; Python "
      f"{env['python']}; {env['java']}; load average {env['loadavg_start']}")
    a(f"- Launch profile `{r['profile']['revision']}`; evaluation sha256 "
      f"`{env['evaluation_sha256'][:16]}`; profile sha256 `{env['profile_sha256'][:16]}`")
    a(f"- Inventory `{r['inventory']['descriptor']['campaign']}` digest "
      f"`{r['inventory']['descriptor']['inventory_digest'][:16]}`: "
      f"{r['inventory']['stats']['units']} units, {r['inventory']['stats']['purls']} purls, "
      f"{r['inventory']['stats']['consumers']} consumer contexts, "
      f"{r['inventory']['stats']['failed_contexts']} failed contexts, "
      f"{r['inventory']['stats']['refused_artifacts']} refused artifacts")
    a(f"- Identities: layout `{r['store']['profile']}`, leaves `{r['store']['leaf_identity']}`, "
      f"codec `{r['codec']['identity'].get('profile', '?')}`, compatibility combination "
      f"`{r['profile']['compatibility']['combination']}` (08 pending)")
    a(f"- Elapsed {r['elapsed_s']:.0f} s; peak RSS of the main process "
      f"{r['peak_rss_bytes'] / 2**30:.2f} GiB")
    a("")
    d = r["decision"]
    a(f"## Decision (draft): **{d['decision']}**")
    a("")
    a(d["why"] + ".")
    a("")
    a("## Launch criteria")
    a("")
    a("| Criterion | Value | Threshold | Pass | Source | Note |")
    a("| --- | ---: | ---: | --- | --- | --- |")
    for k, c in r["criteria"].items():
        p = "UNMEASURED" if c["pass"] is None else ("pass" if c["pass"] else "**FAIL**")
        a(f"| `{k}` | {f(c['value'])} | {c['op']} {c['threshold']} | {p} | {c['source']} | "
          f"{c['note']} |")
    a("")
    for mode in ("lopo", "diagnostic"):
        s = r["modes"][mode]
        a(f"## Serving path, `{mode}` store")
        a("")
        if mode == "lopo":
            a("Scored store: a consumer reuses only layers produced by *other* projects (00's "
              "leave-one-project-out). Refusals and fallback stay in the denominator.")
        else:
            a("Diagnostic store: every inventory layer, including the consumer's own project's "
              "production. It exercises every query through the serving path. **Not a "
              "coverage claim.**")
        a("")
        a(f"- Unit coverage median {f(s['unit_coverage_median'])}; query coverage median "
          + ", ".join(f"{op} {f(s['query_coverage_median'][op])}" for op in OPS)
          + "; pooled " + ", ".join(f"{op} {f(s['query_coverage_pooled'][op])}" for op in OPS))
        a(f"- Served / sampled: " + ", ".join(f"{op} {s['served'][op]}/{s['queries'][op]}"
                                              for op in OPS))
        a(f"- Fallback reasons: " + (", ".join(f"`{k}` {v}" for k, v in
                                               list(s['fallback_reasons'].items())[:8]) or "none"))
        a(f"- Avoided extraction share median {f(s['avoided_share_median'])} (00's accounting "
          f"alone: {f(s['avoided_share_00_median'])}); context establishment median "
          f"{f(s['context_establishment_median'])}")
        a(f"- Answer mismatches: decl {s['decl_mismatches']}, engine "
          f"{s['engine']['answer_mismatches']} over {s['engine']['queries']} engine queries "
          f"(failures {s['engine']['failures']})")
        a(f"- Max fetched per consumer {s['fetched_bytes_max'] / 2**20:.2f} MiB; validation "
          f"{f(s['validate_ms_per_mib'])} ms/MiB; decl objects p95 {f(s['decl_objects']['p95'])}")
        a("")
        a("| Op | served | cold p50 / p95 / p99 ms | warm p50 / p95 / p99 ms | gate p95 ms |")
        a("| --- | ---: | --- | --- | ---: |")
        for op in OPS:
            lt = s["latency"][op]
            a(f"| {op} | {lt['cold_ms']['n']} | {f(lt['cold_ms']['p50'])} / "
              f"{f(lt['cold_ms']['p95'])} / {f(lt['cold_ms']['p99'])} | "
              f"{f(lt['warm_ms']['p50'])} / {f(lt['warm_ms']['p95'])} / "
              f"{f(lt['warm_ms']['p99'])} | {f(lt['gate_ms']['p95'])} |")
        a("")
        if s["engine_cold_phase_share"]:
            a("Engine cold phase shares: " + ", ".join(
                f"{k} {v:.2f}" for k, v in s["engine_cold_phase_share"].items()))
            a("")
    a("### Per consumer (lopo)")
    a("")
    a("| Consumer | units | decl | prefix | refs | avoided (pilot) | avoided (00) | ctx est. | fetched MiB | accept CPU ms |")
    a("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for x in r["modes"]["lopo"]["runs"]:
        q = x["query_coverage"]
        a(f"| {x['run']} | {f(x['unit_coverage'])} | {f(q['declaration'])} | {f(q['prefix'])} | "
          f"{f(q['references'])} | {f(x['avoided_share'])} | {f(x['avoided_share_00'])} | "
          f"{f(x['context_establishment_share'])} | {x['fetched_bytes'] / 2**20:.2f} | "
          f"{x['trust']['cpu_s'] * 1000:.0f} |")
    a("")
    c = r["codec"]
    a("## Codec (01: strict Bebop, truffledata)")
    a("")
    a(f"- {c['leaves']} served leaves ({c['bytes'] / 2**20:.1f} MiB) re-encoded by truffledata: "
      f"{c['mismatch_count']} byte mismatches, {c['error_count']} errors; verified share "
      f"{f(c['verified_share'])}; JVM CPU {c['jvm_user_s'] + c['jvm_sys_s']:.1f} s in "
      f"{c['batches']} batches")
    a(f"- Decode sample {c['decode_sample']}: {len(c['decode_rejections'])} rejections by "
      f"decode/validate/decodeReference")
    a(f"- Profile `{c['identity'].get('profile')}`")
    a("")
    m = r["maintenance"]
    a("## Maintenance (04: unit strategy vs clean rebuild)")
    a("")
    for name, s in m["scenarios"].items():
        a(f"- `{name}`: {len(s['transitions'])} transitions; mismatches {s['unit_mismatches']}, "
          f"stale {s['stale_entries']}, false-complete {s['false_complete']}, refused ops "
          f"{s['refused_ops']}, not-current steps {s['not_current_steps']}; unit CPU p95 "
          f"{f(s['unit_cpu_p95_s'])} s, median share of clean {f(s['unit_share_median'])}")
    a(f"- Withdrawn packages (campaign): {', '.join(p.split('#')[0] for p in m['withdrawn_packages'])}")
    a("")
    life = r["lifecycle"]
    a(f"## Lifecycle through the serving path (`{life['consumer']}`, diagnostic store)")
    a("")
    a(f"Withdrawn package `{life['withdrawn_package'].split('#')[0]}`. Assumptions: "
      f"{life['assumptions']}.")
    a("")
    a("| Step | t (h) | served | stale | fallback | detail |")
    a("| --- | ---: | ---: | ---: | ---: | --- |")
    for s in life["steps"]:
        detail = {k: v for k, v in s.items() if k not in ("step", "t_h", "served", "served_stale",
                                                         "fallback", "selection_root", "reasons")}
        a(f"| {s['step']} | {f(s.get('t_h'), 1)} | {s.get('served', '—')} | "
          f"{s.get('served_stale', '—')} | {s.get('fallback', '—')} | "
          f"{_short(detail)} |")
    a("")
    a("Checks: " + ", ".join(f"`{k}` {'pass' if v else '**FAIL**'}" for k, v in life["checks"].items()))
    a("")
    oc = r["costs"]
    a("## Operating costs")
    a("")
    for k, v in oc.items():
        a(f"- {k}: {_short(v)}")
    a("")
    a("## Unmeasured and placeholders")
    a("")
    for x in r["unmeasured"]:
        a(f"- {x}")
    a("")
    return "\n".join(L) + "\n"


def _short(v):
    if isinstance(v, dict):
        return "; ".join(f"{k}: {_short(x)}" for k, x in v.items())
    if isinstance(v, float):
        return f"{v:.3g}"
    if isinstance(v, (list, tuple)):
        return ", ".join(_short(x) for x in v[:6]) + (" …" if len(v) > 6 else "")
    return str(v)
