"""Summary and report for `make run`."""

import math
import statistics
from collections import defaultdict

from .derive import CANDIDATES, LAYERS

CONTROLS = ("old-edges",)

UNMEASURED = [
    ("Version bumps between consecutive published releases on real data",
     "00's corpus pins one lockfile per project; covered only by fixtures (tests/). "
     "Needs predecessor project versions extracted by 00's pipeline (network in build)."),
    ("Codec/layout bytes of derived layers",
     "01 has not chosen a codec and 02's byte-aware layout is not applied to derived "
     "layers; work is reported in logical counts only."),
    ("Foreground interference and concurrent queries",
     "transitions and queries run sequentially in one process; no concurrent load."),
    ("Per-strategy peak memory",
     "only the whole process's peak RSS is recorded (all strategies resident at once)."),
    ("Text/vector search postings and embeddings (SEARCH-19..27)",
     "no search projection profile exists yet; only exported-name prefix postings and "
     "who-references postings are maintained."),
    ("Re-export (exports target) resolution",
     "export targets are kept as unit-local facts and are not re-bound when their "
     "target unit changes."),
    ("Schema or references-recipe upgrade over historical artifacts",
     "only a resolver upgrade is exercised; a new references recipe would need re-extraction "
     "(00's rustdoc pipeline)."),
    ("Withdrawal during an in-flight query/pagination on real data",
     "covered by a fixture test (stale cursor rejected), not measured at scale."),
    ("Timing precision for small transitions",
     "most incremental transitions take milliseconds against a ~0.3 s clean rebuild; "
     "shares near 1.0 on the smallest admissions mostly reflect fixed per-transition overhead."),
]


def pct(values, q):
    if not values:
        return None
    v = sorted(values)
    return v[min(len(v), max(1, math.ceil(q * len(v)))) - 1]


def dist(values):
    if not values:
        return {"n": 0}
    return {"n": len(values), "p50": statistics.median(values), "p95": pct(values, 0.95),
            "max": max(values), "mean": statistics.fmean(values)}


def eligible(rec, p):
    return (rec["status"] == "applied" and rec["kind"] != "setup" and rec["current"].get(p)
            and p in rec["work"] and rec["cpu_s"].get("clean", 0) > 0)


def summarize(cfg, env, manifest, scenarios, queries):
    strategies = {}
    failures = []
    for p in CANDIDATES + CONTROLS:
        layer_mm = defaultdict(int)
        first = None
        stale = false_complete = reconciled = not_current = 0
        cpu_share, answer_share, binding_share, lag = [], [], [], []
        by_kind = defaultdict(lambda: defaultdict(list))
        for name, recs in scenarios.items():
            for rec in recs:
                if not rec["current"].get(p):
                    not_current += 1
                    continue
                mm = rec["mismatch"][p]
                for layer, n in mm.items():
                    layer_mm[layer] += n
                if sum(mm.values()) and first is None:
                    first = {"scenario": name, "id": rec["id"], "label": rec["label"], "layers": mm}
                stale += rec["audit"][p]["stale"]
                false_complete += rec["audit"][p]["false_complete"]
                if p in rec["work"]:
                    reconciled += rec["work"][p]["reconciled"]
                if not eligible(rec, p):
                    continue
                w, c = rec["work"][p], rec["work"]["clean"]
                cs = rec["cpu_s"][p] / rec["cpu_s"]["clean"]
                ans = w["answers_recomputed"] / c["answers_recomputed"] if c["answers_recomputed"] else None
                grp = w["groups_resolved"] / c["groups_resolved"] if c["groups_resolved"] else None
                cpu_share.append(cs)
                lag.append(rec["cpu_s"][p])
                if ans is not None:
                    answer_share.append(ans)
                if grp is not None:
                    binding_share.append(grp)
                k = by_kind[rec["kind"]]
                k["cpu_share"].append(cs)
                k["lag_s"].append(rec["cpu_s"][p])
                if ans is not None:
                    k["answer_share"].append(ans)
                if grp is not None:
                    k["binding_share"].append(grp)
        strategies[p] = {
            "layer_mismatches": dict(layer_mm), "mismatches": sum(layer_mm.values()),
            "first_divergence": first, "stale": stale, "false_complete": false_complete,
            "reconciliations": reconciled, "not_current_steps": not_current,
            "cpu_share": dist(cpu_share), "answer_share": dist(answer_share),
            "binding_share": dist(binding_share), "update_lag_s": dist(lag),
            "by_kind": {k: {m: dist(v) for m, v in ms.items()} for k, ms in sorted(by_kind.items())},
        }
    for name, recs in scenarios.items():
        for rec in recs:
            if rec["audit"]["clean"] != {"stale": 0, "false_complete": 0}:
                failures.append(f"clean oracle audit failed at {name}/{rec['id']}: {rec['audit']['clean']}")
    b = cfg["budgets"]
    verdicts = {}
    for p in CANDIDATES:
        s = strategies[p]
        checks = {
            "required_layer_mismatches": (s["mismatches"], s["mismatches"] <= b["required_layer_mismatches"]),
            "required_stale_entries": (s["stale"], s["stale"] <= b["required_stale_entries"]),
            "required_false_complete": (s["false_complete"], s["false_complete"] <= b["required_false_complete"]),
            "max_cpu_share_median": (s["cpu_share"].get("p50"), (s["cpu_share"].get("p50") or 0) <= b["max_cpu_share_median"]),
            "max_cpu_share_p95": (s["cpu_share"].get("p95"), (s["cpu_share"].get("p95") or 0) <= b["max_cpu_share_p95"]),
            "max_answer_share_median": (s["answer_share"].get("p50"), (s["answer_share"].get("p50") or 0) <= b["max_answer_share_median"]),
            "max_update_lag_p95_s": (s["update_lag_s"].get("p95"), (s["update_lag_s"].get("p95") or 0) <= b["max_update_lag_p95_s"]),
        }
        verdicts[p] = {k: {"value": v, "pass": ok} for k, (v, ok) in checks.items()}
        for k in ("required_layer_mismatches", "required_stale_entries", "required_false_complete"):
            if not verdicts[p][k]["pass"]:
                failures.append(f"{p}: {k} = {verdicts[p][k]['value']}")
    control_detected = all(strategies[c]["mismatches"] > 0 for c in CONTROLS)
    if b.get("required_control_detected") and not control_detected:
        failures.append("old-edges control was not detected: the oracle comparison lacks power")
    correct = {p: all(verdicts[p][k]["pass"] for k in verdicts[p] if k.startswith("required")) for p in CANDIDATES}
    cost = {p: all(verdicts[p][k]["pass"] for k in verdicts[p] if k.startswith("max")) for p in CANDIDATES}
    if correct["unit"] and cost["unit"]:
        outcome = "retain conservative (unit) invalidation"
    elif correct["selective"] and cost["selective"]:
        outcome = "adopt selective invalidation"
    else:
        outcome = "narrow/redesign"
    clean_cpu = [r["cpu_s"]["clean"] for recs in scenarios.values() for r in recs
                 if r["status"] == "applied" and r["kind"] != "setup"]
    producer = {}
    for name, recs in scenarios.items():
        producer[name] = {
            "incremental_cpu_s": sum(r["producer_cpu_s"] for r in recs),
            "clean_per_transition_cpu_s": sum(r["clean_production_cpu_s"] for r in recs
                                              if r["status"] == "applied" and r["kind"] != "setup"),
        }
    return {
        "experiment": "04-incremental-invalidation", "revision": cfg["revision"],
        "status": cfg["status"], "scored": cfg["status"] == "frozen",
        "environment": env, "workload": manifest["counts"],
        "strategies": strategies, "verdicts": verdicts, "control_detected": control_detected,
        "outcome_if_scored": outcome,
        "clean_meets_lag_budget": (pct(clean_cpu, 0.95) or 0) <= b["max_update_lag_p95_s"],
        "producer": producer, "clean_cpu_s": dist(clean_cpu),
        "integrity_failures": failures, "unmeasured": UNMEASURED,
        "transitions": {name: [{k: r[k] for k in ("id", "label", "kind", "status", "refused",
                                                  "entered", "left", "facet_added", "presence",
                                                  "cpu_s", "work", "current", "oracle",
                                                  "producer_cpu_s", "clean_production_cpu_s",
                                                  "cpu_s_samples")}
                               | {"mismatch": {p: sum(m.values()) for p, m in r["mismatch"].items()}}
                               for r in recs]
                        for name, recs in scenarios.items()},
    }


def f(x, digits=3):
    if x is None:
        return "—"
    if isinstance(x, float):
        return f"{x:.{digits}f}"
    return str(x)


def render(r):
    env = r["environment"]
    out = [f"# Experiment 04 — incremental invalidation: {'SCORED' if r['scored'] else 'UNSCORED'} run",
           "",
           f"Contract `{env['config']}` is **{r['status']}**" +
           ("." if r["scored"] else ": no decision follows from this run."),
           "",
           f"- commit `{env['commit']}`{' (dirty tree)' if env['dirty'] else ''}; Python {env['python']}; "
           f"{env['cpu']} ({env['cpu_count']} CPUs); {env['os']}",
           f"- workload `{env['workload']}` (manifest sha256 `{env['workload_digest'][:16]}`): "
           f"{r['workload']['units']} units, {r['workload']['reference_groups']} reference groups, "
           f"{r['workload']['occurrences']} occurrences; {env['views']} views, {env['queries']} queries",
           f"- single process, nice {env['nice']}, load {env['loadavg_start'][0]:.1f} → {env['loadavg_end'][0]:.1f}; "
           f"{env['repetitions']} repetitions (median CPU); elapsed {env['elapsed_s']:.0f} s; peak RSS {env['peak_rss_bytes'] / 2**20:.0f} MiB (all strategies resident)",
           "",
           "## Correctness (every layer, after every transition, against the clean rebuild)",
           "",
           f"Counts are summed over all {env['repetitions']} repetitions.", "",
           "| Strategy | Layer mismatches | Stale | False complete | Reconciliations | First divergence |",
           "| --- | --- | --- | --- | --- | --- |"]
    for p, s in r["strategies"].items():
        fd = s["first_divergence"]
        fdt = "—" if fd is None else f"{fd['scenario']} `{fd['id']}` {fd['label']}: " + \
            ", ".join(f"{k} {v}" for k, v in fd["layers"].items() if v)
        label = p + (" (control, known-unsound)" if p in CONTROLS else "")
        out.append(f"| {label} | {s['mismatches']} | {s['stale']} | {s['false_complete']} | "
                   f"{s['reconciliations']} | {fdt} |")
    out += ["", f"Control detected by the oracle comparison: **{r['control_detected']}**.", "",
            "## Cost against the clean rebuild (per applied transition, setup excluded)", "",
            f"Clean rebuild CPU per transition: median {f(r['clean_cpu_s'].get('p50'))} s, "
            f"p95 {f(r['clean_cpu_s'].get('p95'))} s. The clean rebuild alone "
            f"{'meets' if r['clean_meets_lag_budget'] else 'misses'} `max_update_lag_p95_s` at this store size.", "",
            "| Strategy | CPU share p50 / p95 / max | Answers recomputed share p50 | Binding groups share p50 / p95 | Update lag p50 / p95 (s) |",
            "| --- | --- | --- | --- | --- |"]
    for p, s in r["strategies"].items():
        c, a, g, l = s["cpu_share"], s["answer_share"], s["binding_share"], s["update_lag_s"]
        out.append(f"| {p} | {f(c.get('p50'))} / {f(c.get('p95'))} / {f(c.get('max'))} | {f(a.get('p50'))} | "
                   f"{f(g.get('p50'))} / {f(g.get('p95'))} | {f(l.get('p50'), 4)} / {f(l.get('p95'), 4)} |")
    out += ["", "By transition kind (CPU share p50; answers share p50):", "",
            "| Kind | " + " | ".join(r["strategies"]) + " |",
            "| --- |" + " --- |" * len(r["strategies"])]
    kinds = sorted({k for s in r["strategies"].values() for k in s["by_kind"]})
    for k in kinds:
        cells = []
        for s in r["strategies"].values():
            bk = s["by_kind"].get(k)
            cells.append("—" if not bk else f"{f(bk['cpu_share'].get('p50'))}; {f(bk.get('answer_share', {}).get('p50'))}")
        out.append(f"| {k} | " + " | ".join(cells) + " |")
    out += ["", "## Draft budgets (UNSCORED)", "", "| Budget | " + " | ".join(r["verdicts"]) + " |",
            "| --- |" + " --- |" * len(r["verdicts"])]
    for k in next(iter(r["verdicts"].values())):
        out.append(f"| `{k}` | " + " | ".join(
            f"{f(v[k]['value'])} {'pass' if v[k]['pass'] else '**fail**'}" for v in r["verdicts"].values()) + " |")
    out += ["", f"Outcome under the draft decision rule (not a decision): **{r['outcome_if_scored']}**.", "",
            "## Producer extraction (00's measured rustdoc CPU)", ""]
    for name, p in r["producer"].items():
        out.append(f"- {name}: incremental production {p['incremental_cpu_s']:.0f} s in total, against "
                   f"{p['clean_per_transition_cpu_s']:.0f} s for a clean re-production after every applied transition.")
    out += ["", "## Transitions", ""]
    for name, recs in r["transitions"].items():
        out += [f"### {name}", "",
                "| # | Transition | Status | In/Out | Clean s | unit share | selective share | sel. re-resolved groups | answers sel/unit/clean | unresolved pairs | mismatches |",
                "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
        for i, rec in enumerate(recs):
            cs = rec["cpu_s"].get("clean", 0)

            def share(p):
                if p not in rec["cpu_s"] or not cs:
                    return "—" if p in rec["cpu_s"] or rec["status"] != "applied" else "missed"
                return f(rec["cpu_s"][p] / cs)
            w = rec["work"]
            ans = "/".join(str(w[p]["answers_recomputed"]) if p in w else "—" for p in ("selective", "unit", "clean"))
            mm = ", ".join(f"{p} {n}" for p, n in rec["mismatch"].items() if n) or "0"
            refused = f" (refused {len(rec['refused'])})" if rec["refused"] else ""
            out.append(f"| {i} | {rec['label']} | {rec['status']}{refused} | {rec['entered']}/{rec['left']} | {f(cs)} | "
                       f"{share('unit')} | {share('selective')} | {w.get('selective', {}).get('groups_reresolved', '—')} | "
                       f"{ans} | {rec['oracle']['unresolved_pairs']} | {mm} |")
        out.append("")
    out += ["## Unmeasured", ""] + [f"- **{a}**: {b}" for a, b in r["unmeasured"]]
    if r["integrity_failures"]:
        out += ["", "## Integrity/correctness failures", ""] + [f"- {x}" for x in r["integrity_failures"]]
    return "\n".join(out) + "\n"
