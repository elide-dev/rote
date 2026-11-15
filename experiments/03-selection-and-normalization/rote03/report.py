"""Aggregate per-configuration measurements, apply the (draft) budgets, render a report.

A draft contract produces an UNSCORED report: budget rows say "would pass" or
"would fail" and the recommendation is labeled as not a decision.
"""

from collections import Counter

from .stats import dist, pct

UNMEASURED = [
    ("Codec byte sizes", "every byte figure is placeholder-json-v0 (01 decides the codec). "
     "Object counts, rows, regions and break-even query counts in CPU time do not depend "
     "on it; byte break-evens do."),
    ("Content hash (DEC-2)", "sha256-placeholder stands in for the undecided hash."),
    ("Network time", "objects come from an mmap'd pack or memory; cold queries report objects "
     "and bytes a network model would price, not latency."),
    ("Peak memory per operation", "only the whole-process max RSS is recorded."),
    ("Dictionary rebuilding", "the layout under test (02's indep-bytes-v0) has no shared "
     "dictionary; 02 found shared dictionaries rewrite whole facets on frequency shifts."),
    ("Conflicts, exclusions, unsupported schemas and local references on real data",
     "00's equal unit keys always carried byte-identical facts and no producer is untrusted, "
     "so on real data these occur only in the hand and synthetic fixtures (`make check`)."),
    ("Partial coverage on real data", "00 analyzed references for every unit; exports with "
     "unresolved re-exports are the only partial facet."),
    ("Normalizer reading sources under a different layout profile",
     "the reader refuses objects of another profile, so MERKLE-9 reuse across profiles is "
     "not exercised; such sources would have to be decoded and re-encoded."),
    ("Normalized index served to other consumers (SEL-5/SEL-6 binding records)",
     "receipts are produced and sized, but no signed binding record or foreign-root "
     "comparison under equivalent trust policies is built."),
    ("Formal proof (PROOF-5)", "no proof was attempted; history independence is tested by "
     "replay only."),
    ("Second language profile", "Rust/Cargo facts only."),
]


def _num(v, d=2):
    if v is None:
        return "—"
    if isinstance(v, float):
        return f"{v:.{d}f}"
    return str(v)


def _be_values(rows, op, model):
    return [r["break_even"][op][model]["queries"] for r in rows if op in r["break_even"]]


def _median_be(values):
    """Median where None (never) sorts above every number."""
    if not values:
        return None
    big = float("inf")
    v = sorted(x if x is not None else big for x in values)
    m = v[(len(v) - 1) // 2]
    return None if m == big else m


def summarize(cfg, env, manifest, rows):
    b = cfg["budgets"]
    session = cfg["session"]["session_queries"]
    out = {"revision": cfg["revision"], "status": cfg["status"], "environment": env,
           "workload": {"definition": manifest["definition"], "consumers": len(rows),
                        "layers": len(manifest["layers"]),
                        "distinct_sources": manifest["distinct_sources"],
                        "distinct_fact_files": len(manifest["inputs"]),
                        "producers_per_instance": manifest["producers_per_instance"],
                        "instances_with_conflicting_facts":
                            len(manifest["instances_with_conflicting_facts"]),
                        "source_objects": manifest["source_objects"],
                        "source_bytes": manifest["source_bytes"]}}

    # Correctness.
    mism = Counter((m["engine"], m["op"]) for r in rows for m in r["mismatches"])
    conv_fail = [r["consumer"] for r in rows
                 if not (r["convergence"]["first_equal"]
                         and r["convergence"]["last_incremental_equal"])]
    wd_fail = [(r["consumer"], w["instance"]) for r in rows for w in r["withdrawals"]
               if not w["root_equal"]]
    hist_fail = [r["consumer"] for r in rows if r["history"] and not r["history"]["root_equal"]]
    out["correctness"] = {
        "answer_mismatches": {f"{e}/{op}": n for (e, op), n in sorted(mism.items())},
        "convergence_failures": conv_fail, "withdrawal_root_mismatches": wd_fail,
        "history_root_mismatches": hist_fail,
        "history_configurations": [r["consumer"] for r in rows if r["history"]],
        "selection_roots_distinct_per_config": dist(
            [r["convergence"]["selection_roots_distinct"] for r in rows]),
        "failures": bool(mism or conv_fail or wd_fail or hist_fail)}

    # Workloads.
    wl = {}
    for w in cfg["workloads"]:
        op = w["op"]
        have = [r for r in rows if op in r["break_even"]]
        be = _be_values(have, op, "session_s")
        wl[w["id"]] = {
            "op": op, "expected_benefit": w["expected_benefit"], "configs": len(have),
            "break_even_session_s": {"median": _median_be(be),
                                     "within_session": sum(1 for x in be
                                                           if x is not None and x <= session),
                                     "never": sum(1 for x in be if x is None),
                                     "extrapolated": sum(1 for r in have if r["break_even"][op]
                                                         ["session_s"]["extrapolated"]),
                                     "values": be},
            "break_even_cold_s": {"median": _median_be(_be_values(have, op, "cold_s"))},
            "break_even_cold_bytes": {"median": _median_be(_be_values(have, op, "cold_bytes"))},
            "per_query_p50": {
                eng: {k: pct([r["per_query"][op][eng][k]["p50"] for r in have], 0.5)
                      for k in ("cold_s", "cold_objects", "cold_bytes", "session_s")}
                for eng in ("lazy", "normalized")},
        }
    out["workloads"] = wl

    # Normalization cost, withdrawals, storage, reuse, derivation records.
    ns = [r["normalize"] for r in rows]
    out["normalization"] = {
        "normalize_s": dist([r["normalize_s"] for r in rows]),
        "bytes_read": dist([s["bytes_read"] for s in ns]),
        "objects_read": dist([s["objects_read"] for s in ns]),
        "rows_read": dist([s["rows_read"] for s in ns]),
        "duplicate_rows_dropped": sum(s.get("duplicate_rows_dropped", 0) for s in ns),
        "regions_reused": sum(s.get("regions_reused", 0) for s in ns),
        "regions_normalized": sum(s.get("regions_normalized", 0) for s in ns),
        "conflicts": sum(r["conflicts"] for r in rows),
        "name_rows": dist([s.get("name_rows", 0) for s in ns]),
        "ref_rows": dist([s.get("ref_rows", 0) for s in ns]),
        "objects_written": dist([s["objects_written"] for s in ns]),
    }
    wds = [w for r in rows for w in r["withdrawals"]]
    out["withdrawals"] = {
        kind: {"n": sum(1 for w in wds if w["kind"] == kind),
               "incremental_s": dist([w["incremental_s"] for w in wds if w["kind"] == kind]),
               "clean_s": dist([w["clean_s"] for w in wds if w["kind"] == kind]),
               "lazy_reselect_s": dist([w["lazy_reselect_s"] for w in wds
                                        if w["kind"] == kind]),
               "leaves_encoded": dist([w["leaves_encoded"] for w in wds if w["kind"] == kind]),
               "root_changed": sum(1 for w in wds if w["kind"] == kind and w["root_changed"])}
        for kind in ("duplicate", "sole")}
    ratios = [r["normalized_new_bytes"] / r["source_bytes"] for r in rows if r["source_bytes"]]
    out["storage"] = {
        "source_bytes": dist([r["source_bytes"] for r in rows]),
        "normalized_new_bytes": dist([r["normalized_new_bytes"] for r in rows]),
        "extra_storage_ratio": dist(ratios),
        "instance_infix_share": dist([r["instance_infix_bytes"] / r["normalized_new_bytes"]
                                      for r in rows if r["normalized_new_bytes"]]),
        "normalized_bytes_reused_from_earlier_configs": (
            sum(r["normalized_reused_from_earlier_configs"]["bytes"] for r in rows)
            / max(1, sum(r["normalized_new_bytes"] for r in rows))),
        "source_roots_seen_in_earlier_configs": (
            sum(r["source_roots_seen_in_earlier_configs"] for r in rows)
            / max(1, sum(r["distinct_sources"] for r in rows)))}
    out["derivation"] = {"selection_descriptor_bytes": dist([r["selection_descriptor_bytes"]
                                                             for r in rows]),
                         "normalization_receipt_bytes": dist([r["receipt_bytes"] for r in rows])}
    hist = [r["history"] for r in rows if r["history"]]
    out["history"] = {"configs": len(hist), "steps": dist([h["steps"] for h in hist]),
                      "step_s": dist([h["step_s"]["p50"] for h in hist if h["step_s"]["n"]]),
                      "seconds": dist([h["seconds"] for h in hist])}

    # Budgets.
    benefit = [w for w in cfg["workloads"] if w["expected_benefit"]]
    checks = []
    for w in cfg["workloads"]:
        m = wl[w["id"]]["break_even_session_s"]["median"]
        checks.append({"budget": f"max_break_even_queries[{w['id']}]",
                       "value": m, "threshold": b["max_break_even_queries"],
                       "pass": m is not None and m <= b["max_break_even_queries"],
                       "predeclared_benefit": w["expected_benefit"]})
    p95n = out["normalization"]["normalize_s"].get("p95")
    checks.append({"budget": "max_normalize_p95_s", "value": p95n,
                   "threshold": b["max_normalize_p95_s"],
                   "pass": p95n is not None and p95n <= b["max_normalize_p95_s"]})
    p95w = dist([w["incremental_s"] for w in wds]).get("p95")
    checks.append({"budget": "max_withdrawal_recompute_p95_s", "value": p95w,
                   "threshold": b["max_withdrawal_recompute_p95_s"],
                   "pass": p95w is not None and p95w <= b["max_withdrawal_recompute_p95_s"]})
    ratio = out["storage"]["extra_storage_ratio"].get("p50")
    checks.append({"budget": "max_extra_storage_ratio", "value": ratio,
                   "threshold": b["max_extra_storage_ratio"],
                   "pass": ratio is not None and ratio <= b["max_extra_storage_ratio"]})
    nm = sum(mism.values())
    for name, value in (("required_answer_mismatches", nm),
                        ("required_history_root_mismatches", len(hist_fail) + len(wd_fail)),
                        ("required_convergence_root_mismatches", len(conv_fail))):
        checks.append({"budget": name, "value": value, "threshold": b[name],
                       "pass": value <= b[name]})
    checks.append({"budget": "required_excluded_layer_reads", "value": None,
                   "threshold": b["required_excluded_layer_reads"], "pass": None,
                   "note": "checked by `make check` fixtures; real data has no excluded "
                           "layer with distinct content"})
    out["budgets"] = checks

    common = all(c["pass"] for c in checks
                 if c["budget"] in ("max_normalize_p95_s", "max_withdrawal_recompute_p95_s",
                                    "max_extra_storage_ratio", "required_answer_mismatches",
                                    "required_history_root_mismatches",
                                    "required_convergence_root_mismatches"))
    pays = [w["id"] for w in cfg["workloads"]
            if next(c for c in checks if c["budget"] == f"max_break_even_queries[{w['id']}]")
            ["pass"]]
    if out["correctness"]["failures"]:
        rec = "redesign (correctness failure in the normalizer or a view)"
    elif not common or not pays:
        rec = "retain baseline (lazy SelectionRoot-bound views; no normalizer in the pilot)"
    elif set(pays) >= {w["id"] for w in benefit} and len(pays) == len(cfg["workloads"]):
        rec = "proceed with normalization for every measured workload"
    else:
        rec = f"narrow: normalize only for {', '.join(pays)}"
    scored = cfg["status"] == "frozen"
    out["verdict"] = {"scored": scored, "would_recommend": rec,
                      "line": ("SCORED: " if scored else "UNSCORED (draft contract): would ")
                      + rec}
    return out


def render(s, run_id):
    env = s["environment"]
    L = []
    L.append(f"# Experiment 03 — selection versus normalization: run {run_id}\n")
    if not s["verdict"]["scored"]:
        L.append("**UNSCORED.** `config/evaluation-v1.toml` is a draft; nothing below is a "
                 "decision. Budget rows say what *would* pass under the proposed thresholds.\n")
    L.append(f"Verdict line: {s['verdict']['line']}\n")
    w = s["workload"]
    L.append(f"Workload `{w['definition']}`: {w['consumers']} consumer configurations, "
             f"{w['layers']} layers, {w['distinct_sources']} distinct sources "
             f"({w['source_objects']} objects, {w['source_bytes'] / 2**20:.1f} MiB placeholder). "
             f"Producers per instance: {w['producers_per_instance']}. Instances whose producers "
             f"disagree: {w['instances_with_conflicting_facts']}.\n")
    L.append(f"Commit `{env['commit']}`{' (dirty tree)' if env['dirty'] else ''}; "
             f"{env['cpu']}, {env['os']}, Python {env['python']}, one thread, niceness "
             f"{env['niceness']}, load {', '.join(f'{x:.1f}' for x in env['loadavg_start'])} → "
             f"{', '.join(f'{x:.1f}' for x in env['loadavg_end'])}; layout `{env['layout']}`, "
             f"normalization `{env['normalization']}`, encoding `{env['encoding']}`, hash "
             f"`{env['hash']}`; {env['seconds']:.0f} s.\n")

    L.append("## Correctness\n")
    c = s["correctness"]
    L.append(f"- Answer mismatches against the oracle (00's raw facts): "
             f"{c['answer_mismatches'] or 'none'}.")
    L.append(f"- Convergence (`first` clean and `first`→`last` incremental equal to `all`): "
             f"failures {c['convergence_failures'] or 'none'}; distinct SelectionRoots per "
             f"configuration p50 {c['selection_roots_distinct_per_config'].get('p50')}.")
    L.append(f"- Withdrawals, incremental vs clean root: mismatches "
             f"{c['withdrawal_root_mismatches'] or 'none'}.")
    L.append(f"- History replay ({', '.join(c['history_configurations'])}): mismatches "
             f"{c['history_root_mismatches'] or 'none'}.\n")

    L.append("## Workloads (per configuration; break-even in queries of that workload)\n")
    L.append("| Workload | Predeclared benefit | Break-even median (session CPU) | ≤ session | "
             "never | extrapolated | Break-even median (cold CPU) | (cold bytes) | "
             "lazy cold p50 ms | norm. cold p50 ms | lazy session p50 ms | "
             "norm. session p50 ms | lazy cold objects | norm. cold objects |")
    L.append("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for wid, x in s["workloads"].items():
        be = x["break_even_session_s"]
        lp, np_ = x["per_query_p50"]["lazy"], x["per_query_p50"]["normalized"]
        ms = lambda v: _num(v * 1e3 if v is not None else None)  # noqa: E731
        L.append(f"| {wid} | {'yes' if x['expected_benefit'] else 'no'} | "
                 f"{_num(be['median'])} | {be['within_session']}/{x['configs']} | {be['never']} | "
                 f"{be['extrapolated']} | {_num(x['break_even_cold_s']['median'])} | "
                 f"{_num(x['break_even_cold_bytes']['median'])} | {ms(lp['cold_s'])} | "
                 f"{ms(np_['cold_s'])} | {ms(lp['session_s'])} | {ms(np_['session_s'])} | "
                 f"{_num(lp['cold_objects'])} | {_num(np_['cold_objects'])} |")
    L.append("")
    L.append("Session model: one client cache per workload sequence; normalization cost is "
             "the clean `normalize_s`. Past the sampled queries, break-even is extrapolated "
             "from each series' steady state (second half). Cold models: a fresh client per "
             "query; bytes compare normalization's source bytes read against per-query "
             "fetched bytes. *never* = steady-state lazy cost is not above normalized.\n")

    n = s["normalization"]
    L.append("## Normalization cost (clean, per configuration)\n")
    L.append(f"- Time: p50 {_num(n['normalize_s'].get('p50'))} s, p95 "
             f"{_num(n['normalize_s'].get('p95'))} s, max {_num(n['normalize_s'].get('max'))} s.")
    L.append(f"- Source bytes read: p50 {n['bytes_read'].get('p50', 0) / 2**20:.1f} MiB "
             f"({_num(n['objects_read'].get('p50'))} objects); rows read p50 "
             f"{_num(n['rows_read'].get('p50'))}; flat rows p50 name "
             f"{_num(n['name_rows'].get('p50'))}, ref {_num(n['ref_rows'].get('p50'))}.")
    L.append(f"- MERKLE-9 regions reused without decoding: {n['regions_reused']}; regions "
             f"re-normalized: {n['regions_normalized']}; duplicate rows dropped "
             f"{n['duplicate_rows_dropped']}; conflicts {n['conflicts']}.\n")

    L.append("## Withdrawal-driven recomputation\n")
    L.append("| Kind | n | incremental p50 / p95 s | clean p50 s | lazy re-select p50 ms | "
             "leaves re-encoded p50 / max | roots changed |")
    L.append("|---|---|---|---|---|---|---|")
    for kind, x in s["withdrawals"].items():
        L.append(f"| {kind} | {x['n']} | {_num(x['incremental_s'].get('p50'))} / "
                 f"{_num(x['incremental_s'].get('p95'))} | {_num(x['clean_s'].get('p50'))} | "
                 f"{_num((x['lazy_reselect_s'].get('p50') or 0) * 1e3)} | "
                 f"{_num(x['leaves_encoded'].get('p50'))} / {_num(x['leaves_encoded'].get('max'))}"
                 f" | {x['root_changed']} |")
    L.append("")

    st = s["storage"]
    L.append("## Storage, reuse, derivation records\n")
    L.append(f"- New normalized bytes per admitted source byte: p50 "
             f"{_num(st['extra_storage_ratio'].get('p50'))}, max "
             f"{_num(st['extra_storage_ratio'].get('max'))} (placeholder bytes; reused regions "
             "and objects already in the source store are not counted). The instance id "
             "repeated in every flat key is "
             f"{_num(st['instance_infix_share'].get('p50'))} of those bytes at p50.")
    L.append(f"- Normalized bytes already produced by an earlier configuration: "
             f"{st['normalized_bytes_reused_from_earlier_configs']:.1%}; source roots already "
             f"selected by an earlier configuration: "
             f"{st['source_roots_seen_in_earlier_configs']:.1%}.")
    d = s["derivation"]
    L.append(f"- Derivation records: selection descriptor p50 "
             f"{_num(d['selection_descriptor_bytes'].get('p50'))} B; normalization receipt p50 "
             f"{_num(d['normalization_receipt_bytes'].get('p50'))} B (kept beside the "
             "normalized bytes, SEL-4/SEL-5).")
    h = s["history"]
    L.append(f"- History replay: {h['configs']} configurations, steps p50 "
             f"{_num(h['steps'].get('p50'))}, incremental step p50 "
             f"{_num((h['step_s'].get('p50') or 0) * 1e3)} ms.\n")

    L.append("## Proposed budgets\n")
    L.append("| Budget | Value | Threshold | Would |")
    L.append("|---|---|---|---|")
    for c in s["budgets"]:
        would = "—" if c["pass"] is None else ("pass" if c["pass"] else "fail")
        note = f" ({c['note']})" if c.get("note") else ""
        L.append(f"| {c['budget']} | {_num(c['value'])} | {c['threshold']} | {would}{note} |")
    L.append("")
    L.append("## Unmeasured\n")
    for what, why in UNMEASURED:
        L.append(f"- **{what}**: {why}")
    L.append("")
    return "\n".join(L)
