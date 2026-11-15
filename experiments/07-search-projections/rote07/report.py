"""Summary and report for `make run`. Correctness and ranking quality stay separate."""

from . import index, metrics

UNMEASURED = [
    ("Vector (embedding) search",
     "no pinned local embedding model or inference runtime in this harness; the harness is "
     "stdlib-only Python 3.14 and hosted APIs are excluded. Needs a pinned small model "
     "downloaded in `build` plus a locked runtime (open decision)."),
    ("Source-pattern (regular expression) search",
     "00's facts carry declarations, spans and reference coordinates but no source text, so "
     "there is no source payload with exact content bindings to match against (SEARCH-2, "
     "SEARCH-6). The verified .crate archives in 00's build/downloads could supply it."),
    ("Cold per-query latency and on-disk layout",
     "the index is in memory; no byte layout from 02 is applied. Reported instead: rebuild from "
     "projections (SEARCH-18 restart) and parsing the serialized components."),
    ("Sharding, failed shards, cross-shard score combination (SEARCH-22)",
     "one in-process index; no shards."),
    ("Concurrent queries during maintenance; incremental lag and suppression delay under load",
     "change sets and queries run sequentially in one process; suppression delay is the "
     "withdrawal's apply time plus the next query."),
    ("Re-exported paths as search keys",
     "00's `exports` facet is not projected; a re-exported path (`regex_automata::Input`) is "
     "found only by its defining path or name."),
    ("Methods, fields and impl members as subjects",
     "00's declarations are rustdoc's pathed items; members appear only as #anchor reference "
     "targets, which are kept distinct and not bound to a subject."),
    ("Human or paraphrased relevance judgments",
     "judgments come from string equality on facts (see judgments.py); `doc` queries reuse the "
     "target's own words, an upper bound for lexical matching."),
    ("Snippets and payload retrieval bytes",
     "payloads store terms and display metadata, not original documentation text."),
    ("Version selection policy (SEARCH-13)",
     "every admitted version is served; duplicate effects are measured instead."),
    ("Interrupted backfill, stale completions, purge and late replay protocol",
     "the inventory protocol is 04's; this harness applies only admitted change sets."),
]


def per_config_bytes(size, confs):
    base = sum(v["zst_bytes"] for k, v in size.items() if k != "total" and not k.startswith("postings."))
    out = {}
    for name, conf in confs.items():
        out[name] = base + sum(size[f"postings.{f}"]["zst_bytes"] for f in index.FIELDS
                               if conf["weights"].get(f))
    return out


def summarize(cfg, env, manifest, build, size, facts_zst, det, qual, exact, rel, maint, queries,
              judge_cpu):
    b = cfg["budgets"]
    confs = cfg["configs"]
    failures = []
    if exact["exact_name"]["mismatches"] > b["required_exact_mismatches"]:
        failures.append(f"exact-name mismatches: {exact['exact_name']['mismatches']}")
    if exact["refs_to_decl"]["mismatches"] > b["required_exact_mismatches"]:
        failures.append(f"refs-to-declaration mismatches: {exact['refs_to_decl']['mismatches']}")
    if exact["bindings"]["errors"] > b["required_binding_errors"]:
        failures.append(f"hit binding errors: {exact['bindings']['errors']}")
    deterministic = det["other_order_equal"] and det["projection"]["mismatches"] == 0
    if b["required_deterministic"] and not deterministic:
        failures.append(f"nondeterministic index or projection: {det}")
    conv = sum(sum(r["mismatch"].values()) + r["answer_mismatches"] for r in maint)
    if conv > b["required_convergence_mismatches"]:
        failures.append(f"maintenance diverged from clean rebuild: {conv} mismatches")
    leaks = sum(r.get("suppression_leaks", 0) for r in maint)
    if leaks > b["required_suppression_leaks"]:
        failures.append(f"withdrawn units leaked into answers: {leaks}")
    stale = sum(r["stale_cursor_accepted"] for r in maint)
    if stale > b["required_stale_cursor_accepted"]:
        failures.append(f"stale cursors accepted: {stale}")

    def m(conf, qtype, key, split="test"):
        return qual[conf][f"{qtype}/{split}"]["metrics"][key]

    names = list(confs)
    gains = {}
    for cur in names:
        base = confs[cur].get("compare_to")
        if base:
            gains[cur] = {"vs": base} | {t: m(cur, t, "mrr") - m(base, t, "mrr")
                                         for t in cfg["queries"]["types"]}
    bytes_by_conf = per_config_bytes(size, confs)
    updates = [r["apply_cpu_s"] for r in maint]
    suppress = [r["suppression_s"] for r in maint if "suppression_s" in r]
    shared = {
        "max_update_cpu_p95_s": (metrics.pct(updates, 0.95), lambda v: v <= b["max_update_cpu_p95_s"]),
        "max_withdraw_suppression_s": (max(suppress) if suppress else None,
                                       lambda v: v <= b["max_withdraw_suppression_s"]),
    }
    verdicts = {k: {"value": v, "pass": (v is not None and ok(v))} for k, (v, ok) in shared.items()}
    by_conf = {}
    for c in names:
        checks = {
            "min_mrr_name": (m(c, "name", "mrr"), lambda v: v >= b["min_mrr_name"]),
            "min_mrr_path": (m(c, "path", "mrr"), lambda v: v >= b["min_mrr_path"]),
            "min_recall10_words": (m(c, "words", "recall@10"), lambda v: v >= b["min_recall10_words"]),
            "min_mrr_doc": (m(c, "doc", "mrr"), lambda v: v >= b["min_mrr_doc"]),
            "max_warm_query_p95_ms": (qual[c]["_all"]["latency_ms"]["p95"],
                                      lambda v: v <= b["max_warm_query_p95_ms"]),
            "max_index_bytes_per_entry": (bytes_by_conf[c] / build["entries"],
                                          lambda v: v <= b["max_index_bytes_per_entry"]),
        }
        if c in gains:
            best = max(v for k, v in gains[c].items() if k != "vs")
            checks["min_field_gain_mrr"] = (best, lambda v: v >= b["min_field_gain_mrr"])
        by_conf[c] = {k: {"value": v, "pass": ok(v)} for k, (v, ok) in checks.items()}
    shared_ok = all(v["pass"] for v in verdicts.values())
    chosen = next((c for c in names if shared_ok and all(v["pass"] for v in by_conf[c].values())), None)
    if failures:
        outcome = "reject implementation (correctness)"
    elif chosen:
        outcome = f"proceed with {chosen} (smallest configuration meeting every budget)"
    else:
        missed = {c: [k for k, v in by_conf[c].items() if not v["pass"]] for c in names}
        outcome = "narrow/redesign: no single configuration meets every budget; missed " + \
            "; ".join(f"{c}: {', '.join(v) or 'shared budgets'}" for c, v in missed.items())
    return {
        "experiment": "07-search-projections", "revision": cfg["revision"], "status": cfg["status"],
        "scored": cfg["status"] == "frozen", "environment": env,
        "corpus": manifest["counts"] | {"views": len(manifest["views"]),
                                         "facts_zst_bytes": facts_zst},
        "build": build, "sizes": size, "bytes_by_config": bytes_by_conf,
        "determinism": det, "quality": qual, "field_gain_mrr_test": gains,
        "exact": exact, "relationships": rel, "maintenance": maint,
        "queries": {"count": len(queries), "judgment_cpu_s": judge_cpu},
        "verdicts": verdicts, "verdicts_by_config": by_conf,
        "integrity_failures": failures, "outcome_if_scored": outcome,
        "unmeasured": UNMEASURED,
    }


def f(x, digits=3):
    if x is None:
        return "—"
    if isinstance(x, float):
        return f"{x:.{digits}f}"
    return str(x)


def mib(n):
    return f"{n / 2**20:.1f} MiB"


def render(r):
    env = r["environment"]
    b = r["build"]
    out = [f"# Experiment 07 — search projections: {'SCORED' if r['scored'] else 'UNSCORED'} run", "",
           f"Contract `{env['config']}` is **{r['status']}**" +
           ("." if r["scored"] else ": no decision follows from this run."), "",
           f"- commit `{env['commit']}`{' (dirty tree)' if env['dirty'] else ''}; Python {env['python']}; "
           f"{env['cpu']} ({env['cpu_count']} CPUs); {env['os']}",
           f"- profile `{env['profile']}` identity `{env['profile_id'][:16]}` (sha256 placeholder); "
           f"projections manifest `{env['projections_digest'][:16]}`",
           f"- corpus: {r['corpus']['units']} public units, {r['corpus']['entries']} entries, "
           f"{r['corpus']['occurrences']} reference occurrences; 00 facts {mib(r['corpus']['facts_zst_bytes'])} zst",
           f"- single process, nice {env['nice']}, load {env['loadavg_start'][0]:.1f} → {env['loadavg_end'][0]:.1f}; "
           f"elapsed {env['elapsed_s']:.0f} s; peak RSS {env['peak_rss_bytes'] / 2**20:.0f} MiB", ""]
    if r["integrity_failures"]:
        out += ["## INTEGRITY FAILURES", ""] + [f"- {x}" for x in r["integrity_failures"]] + [""]
    e = r["exact"]
    d = r["determinism"]
    out += ["## Correctness (independent of ranking)", "",
            "| Check | Result |", "| --- | --- |",
            f"| exact name vs raw-fact reference | {e['exact_name']['mismatches']} mismatches in "
            f"{e['exact_name']['queries']} queries ({e['exact_name']['negative']} negative; "
            f"{e['exact_name']['negative_nonempty']} negative non-empty) |",
            f"| references to a declaration vs raw scan | {e['refs_to_decl']['mismatches']} mismatches in "
            f"{e['refs_to_decl']['subjects']} subjects ({e['refs_to_decl']['empty_answers']} empty; "
            f"answer size p50 {f(e['refs_to_decl']['answer_size'].get('p50'))}, max "
            f"{f(e['refs_to_decl']['answer_size'].get('max'))}) |",
            f"| hit bindings (top-10 entries) vs raw facts | {e['bindings']['errors']} errors in "
            f"{e['bindings']['checked']} entries |",
            f"| index equal under another admission order | {d['other_order_equal']} (digest `{d['index_digest'][:16]}`) |",
            f"| re-projection from raw facts | {d['projection']['mismatches']} mismatches in "
            f"{d['projection']['reprojected']} units |",
            f"| maintenance convergence with clean rebuild | "
            f"{sum(sum(x['mismatch'].values()) + x['answer_mismatches'] for x in r['maintenance'])} mismatches "
            f"over {len(r['maintenance'])} change sets |",
            f"| withdrawn units in answers | {sum(x.get('suppression_leaks', 0) for x in r['maintenance'])} |",
            f"| stale cursors accepted | {sum(x['stale_cursor_accepted'] for x in r['maintenance'])} |", ""]

    out += ["## Ranking quality (groups = package@version, path, kind)", "",
            "Test split (held out); dev split in summary.json. MRR / recall@10 / nDCG@10 / success@1.", "",
            "| Query type | n | " + " | ".join(r["quality"]) + " |",
            "| --- | --- | " + " | ".join("---" for _ in r["quality"]) + " |"]
    first = next(iter(r["quality"].values()))
    for cell in [k for k in first if k.endswith("/test")]:
        row = [cell.split("/")[0], str(first[cell]["n"])]
        for c in r["quality"]:
            mm = r["quality"][c][cell]["metrics"]
            row.append(f"{mm['mrr']:.3f} / {mm['recall@10']:.3f} / {mm['ndcg@10']:.3f} / {mm['recall@1']:.3f}")
        out.append("| " + " | ".join(row) + " |")
    out += ["", "Field gain in test MRR over the `compare_to` configuration:", ""]
    out += [f"- {c} vs {g['vs']}: " + ", ".join(f"{t} {v:+.3f}" for t, v in g.items() if t != "vs")
            for c, g in r["field_gain_mrr_test"].items()]
    out += [""]
    out += ["Duplicate effects in the top 10 (test, last configuration): entries per hit / "
            "cross-version duplicate slots / empty result share:", ""]
    last = list(r["quality"])[-1]
    for cell in [k for k in first if k.endswith("/test")]:
        mm = r["quality"][last][cell]["metrics"]
        out.append(f"- {cell.split('/')[0]}: {mm['entries_per_hit_top10']:.2f} / "
                   f"{mm['cross_version_dup_slots_top10']:.2f} / {mm['empty']:.3f}")
    out += ["", "## Costs", "",
            f"- projection (corpus production, `make build`): {b['projection_cpu_s']:.1f} s CPU",
            f"- index construction: {b['cpu_s']:.2f} s CPU ({b['entries_per_cpu_s']:.0f} entries/s); "
            f"{b['entries']} entries over {b['payloads']} payloads "
            f"({b['entries'] / b['payloads']:.2f} entries per payload); {b['ref_targets']} reference targets",
            f"- serialize {b['serialize_cpu_s']:.2f} s, parse serialized {b['parse_serialized_cpu_s']:.2f} s CPU", "",
            "| Component | canonical bytes | zstd-3 bytes |", "| --- | --- | --- |"]
    for k, v in r["sizes"].items():
        out.append(f"| {k} | {v['bytes']:,} | {v['zst_bytes']:,} |")
    out += ["", "| Configuration | index zst bytes (incl. refs) | bytes/entry | warm p50 / p95 / p99 ms | "
            "lists p95 | postings read p95 |", "| --- | --- | --- | --- | --- | --- |"]
    for c, q in r["quality"].items():
        lat = q["_all"]["latency_ms"]
        cells = [v for k, v in q.items() if k.endswith("/all")]
        lists = max(v["lists"].get("p95") or 0 for v in cells)
        reads = max(v["postings_read"].get("p95") or 0 for v in cells)
        out.append(f"| {c} | {r['bytes_by_config'][c]:,} | {r['bytes_by_config'][c] / b['entries']:.0f} | "
                   f"{lat['p50']:.2f} / {lat['p95']:.2f} / {lat['p99']:.2f} | {lists} | {reads} |")
    out += ["", f"references-to-declaration latency p50 / p95: "
                f"{f(e['refs_to_decl']['latency_ms'].get('p50'))} / {f(e['refs_to_decl']['latency_ms'].get('p95'))} ms", ""]
    rel = r["relationships"]
    out += ["## Relationship coverage (exact source bindings)", "",
            f"{rel['occurrences']:,} occurrences; {rel['entries_with_references']:,} of {rel['entries']:,} "
            f"entries are referenced at least once; {rel['units_without_references']} units without references.", "",
            "| Target | occurrences | share |", "| --- | --- | --- |"]
    for k, v in rel["categories"].items():
        out.append(f"| {k} | {v:,} | {v / rel['occurrences']:.3f} |")
    out += ["", "## Maintenance (each change set against a clean rebuild)", "",
            "| Change set | units | apply CPU s | clean CPU s | postings written / removed | "
            "occurrences + / − | mismatches | suppression s |",
            "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    for x in r["maintenance"]:
        w = x["work"]
        out.append(f"| {x['label']} | +{x['units_admitted']} −{x['units_withdrawn']} | {x['apply_cpu_s']:.3f} | "
                   f"{x['clean_cpu_s']:.2f} | {w['postings_written']:,} / {w['postings_removed']:,} | "
                   f"{w['occurrences_added']:,} / {w['occurrences_removed']:,} | "
                   f"{sum(x['mismatch'].values()) + x['answer_mismatches']} | {f(x.get('suppression_s'))} |")
    out += ["", "## Draft budgets", "", "| Budget | Value | Pass |", "| --- | --- | --- |"]
    for k, v in r["verdicts"].items():
        out.append(f"| {k} | {f(v['value'])} | {'yes' if v['pass'] else 'NO'} |")
    names = list(r["verdicts_by_config"])
    keys = sorted({k for v in r["verdicts_by_config"].values() for k in v})
    out += ["", "| Budget (per configuration, test split) | " + " | ".join(names) + " |",
            "| --- | " + " | ".join("---" for _ in names) + " |"]
    for k in keys:
        cells = []
        for c in names:
            v = r["verdicts_by_config"][c].get(k)
            cells.append("—" if v is None else f"{f(v['value'])} {'yes' if v['pass'] else 'NO'}")
        out.append(f"| {k} | " + " | ".join(cells) + " |")
    out += ["", f"Outcome if this contract were frozen: **{r['outcome_if_scored']}**." +
            ("" if r["scored"] else " Not a decision: the contract is a draft."), "",
            "## Unmeasured", ""]
    out += [f"- **{k}**: {v}" for k, v in r["unmeasured"]]
    return "\n".join(out) + "\n"
