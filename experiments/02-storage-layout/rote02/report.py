"""Aggregate run measurements, apply the (draft) budgets, render the report.

A draft contract produces an UNSCORED report: verdict rows say "would pass" or
"would fail" and no decision is claimed.
"""

from collections import Counter, defaultdict

from .stats import dist

HOVER_OPS = ("hover", "hover-absent")

UNMEASURED = [
    ("Codec byte sizes", "every byte figure is placeholder-json-v0; 01 decides the codec. "
     "Object, request, round-trip and rewrite counts do not depend on it."),
    ("Network latency and transfer time", "objects are served in-process; round trips and "
     "requests are counts for a network model, not timings."),
    ("Delivery layer (STORE-14..17, 23, 28, 32)", "representations, compression frames, packs, "
     "delivery directories and delta packs are not built; only canonical objects are."),
    ("Native-implementation memory", "encoder peak is Python tracemalloc on the largest units "
     "only; client peak memory is not measured."),
    ("Content hash (DEC-2)", "sha256-placeholder stands in for the undecided hash."),
    ("References by target (MODEL-7 out-reference tables)", "occurrences are keyed by owning "
     "declaration; 'who references X' needs a separate facet that no candidate builds."),
    ("Anchor-relative occurrence spans (MODEL-6)", "occurrences keep 00's absolute file "
     "line/column; an edit above a declaration therefore rewrites occurrence keys, which "
     "anchor tables would avoid."),
    ("Visibility runs (STORE-10 exported/internal)", "00's facts are public-only; one run."),
    ("Second language profile (PERF-7)", "Rust/Cargo facts only."),
    ("Partition-table use by clients", "aligned clients do not consult the partition table "
     "for lookups; its bytes are counted in bootstrap and metadata."),
]


def _num(v, d=1):
    if v is None:
        return "—"
    if isinstance(v, float):
        return f"{v:.{d}f}"
    return str(v)


def summarize(cfg, env, lays, unit_rows, samples, refused, store, nondeterministic,
              fixture_rows, manifest):
    ids = [l.id for l in lays]
    comparable = {r["key"] for r in unit_rows if all(i in r["layouts"] for i in ids)}
    out = {"revision": cfg["revision"], "status": cfg["status"], "environment": env,
           "workload": {"definition": manifest["definition"], "units": len(unit_rows),
                        "comparable_units": len(comparable), "totals": manifest["totals"]},
           "layouts": {}, "fixtures": fixture_rows}
    failures = Counter()
    for lay in lays:
        rows = [r["layouts"][lay.id] for r in unit_rows if r["key"] in comparable]
        size = Counter()
        by_role, obj_role = Counter(), Counter()
        for s in rows:
            for k in ("bytes", "objects", "metadata_bytes", "empty_range_descriptors",
                      "encode_ms"):
                size[k] += s[k]
            by_role.update(s["bytes_by_role"])
            obj_role.update(s["objects_by_role"])
        lsamples = [s for s in samples if s["layout"] == lay.id and s["unit"] in comparable]
        ops = {}
        for op in sorted({s["op"] for s in lsamples}) + ["hover-all"]:
            ss = [s for s in lsamples if (s["op"] in HOVER_OPS if op == "hover-all"
                                          else s["op"] == op)]
            ops[op] = {m: dist([s[m] for s in ss]) for m in
                       ("requests", "round_trips", "bytes", "validated", "cold_ms",
                        "lookup_ms", "rows")}
            ops[op]["mismatches"] = sum(s["mismatch"] for s in ss)
            ops[op]["unknown"] = sum(s["status"] == "unknown" for s in ss)
        edits = defaultdict(list)
        for s in rows:
            for kind, e in (s.get("edits") or {}).items():
                edits[kind].append(e)
        edit_out = {}
        for kind, es in sorted(edits.items()):
            edit_out[kind] = {m: dist([e[m] for e in es if e[m] is not None]) for m in
                              ("new_objects", "new_bytes", "logical_bytes", "amplification",
                               "records_cut", "leaves_encoded", "inc_ms", "clean_ms")}
            edit_out[kind]["root_mismatches"] = sum(e["root_mismatch"] for e in es)
            edit_out[kind]["answer_mismatches"] = sum(e["answer_mismatches"] for e in es)
        mism = sum(o["mismatches"] for k, o in ops.items() if k != "hover-all")
        root_mism = sum(e["root_mismatches"] for e in edit_out.values())
        edit_ans = sum(e["answer_mismatches"] for e in edit_out.values())
        dropped = sum(s["row_count_mismatch"] for s in rows)
        fx_mism = sum(v.get("query_mismatches", 0) +
                      sum(e["root_mismatch"] + e["answer_mismatches"]
                          for e in v.get("edits", {}).values())
                      for f in fixture_rows.values() for k, v in f.items() if k == lay.id)
        failures[lay.id] = mism + root_mism + edit_ans + dropped + fx_mism + \
            nondeterministic.get(lay.id, 0)
        distinct = store[lay.id]
        out["layouts"][lay.id] = {
            "identity": lay.identity, "role": lay.role, "simplicity": lay.simplicity,
            "profile": lay.profile,
            "refused_units": refused[lay.id],
            "size": {**size, "metadata_share": size["metadata_bytes"] / size["bytes"]
                     if size["bytes"] else None,
                     "bytes_by_role": dict(by_role), "objects_by_role": dict(obj_role),
                     "store_distinct_objects": len(distinct),
                     "store_distinct_bytes": sum(distinct.values()),
                     "bootstrap_bytes": dist([s["bootstrap_bytes"] for s in rows]),
                     "max_depth": max((s["max_depth"] for s in rows), default=None),
                     "encode_peak_bytes": dist([s["encode_peak_bytes"] for s in rows
                                                if "encode_peak_bytes" in s])},
            "queries": ops, "edits": edit_out,
            "correctness": {"answer_mismatches": mism, "incremental_root_mismatches":
                            root_mism, "edit_answer_mismatches": edit_ans,
                            "nondeterministic_roots": nondeterministic.get(lay.id, 0),
                            "dropped_rows": dropped, "fixture_failures": fx_mism},
        }
    out["correctness_failures"] = {k: v for k, v in failures.items() if v}
    out["verdict"] = verdicts(cfg, out)
    out["decision"] = decision(cfg, out)
    out["unmeasured"] = [{"what": a, "why": b} for a, b in UNMEASURED]
    return out


def _get(d, *path):
    for p in path:
        if d is None:
            return None
        d = d.get(p)
    return d


def verdicts(cfg, out):
    b = cfg["budgets"]
    res = {}
    for lid, L in out["layouts"].items():
        q, e, c = L["queries"], L["edits"], L["correctness"]
        boot = _get(L, "size", "bootstrap_bytes", "p95")
        doc_kib = _get(e, "doc_edit", "new_bytes", "p95")
        checks = [
            ("max_hover_round_trips_p95", _get(q, "hover-all", "round_trips", "p95"), "<="),
            ("max_hover_requests_p95", _get(q, "hover-all", "requests", "p95"), "<="),
            ("max_cold_hover_p95_ms", _get(q, "hover-all", "cold_ms", "p95"), "<="),
            ("max_prefix_round_trips_p95", _get(q, "prefix", "round_trips", "p95"), "<="),
            ("max_bootstrap_p95_kib", None if boot is None else boot / 1024, "<="),
            ("max_metadata_share", L["size"]["metadata_share"], "<="),
            ("max_doc_edit_new_objects_p95", _get(e, "doc_edit", "new_objects", "p95"), "<="),
            ("max_doc_edit_new_kib_p95", None if doc_kib is None else doc_kib / 1024, "<="),
            ("max_structural_edit_new_objects_p95", max(
                (_get(e, k, "new_objects", "p95") for k in ("insert", "delete", "rename")
                 if _get(e, k, "new_objects", "p95") is not None), default=None), "<="),
            ("max_refused_units", len(L["refused_units"]), "<="),
            ("required_answer_mismatches", c["answer_mismatches"] + c["edit_answer_mismatches"]
             + c["fixture_failures"], "<="),
            ("required_incremental_root_mismatches", c["incremental_root_mismatches"], "<="),
            ("required_nondeterministic_roots", c["nondeterministic_roots"], "<="),
            ("required_dropped_rows", c["dropped_rows"], "<="),
        ]
        res[lid] = {name: {"value": v, "threshold": b[name], "op": op,
                           "pass": None if v is None else v <= b[name]}
                    for name, v, op in checks}
    return res


def decision(cfg, out):
    d = cfg["decision"]
    L = out["layouts"]
    base, cand = L.get(d["baseline"]), L.get(d["candidate"])
    result = {"baseline": d["baseline"], "candidate": d["candidate"]}
    if base and cand:
        def gain(path):
            a, b = _get(cand, *path), _get(base, *path)
            return None if a is None or not b else 1 - a / b
        hover_gain = gain(("queries", "hover-all", "requests", "mean"))
        doc_gain = gain(("edits", "doc_edit", "new_objects", "mean"))
        byte_cost = -gain(("size", "bytes"))
        edit_costs = {k: -gain(("edits", k, "new_objects", "mean"))
                      for k in ("insert", "delete", "rename")
                      if gain(("edits", k, "new_objects", "mean")) is not None}
        retain = (max(hover_gain or 0, doc_gain or 0) >= d["alignment_min_gain"]
                  and byte_cost <= d["alignment_max_byte_cost"]
                  and all(v <= d["alignment_max_edit_cost"] for v in edit_costs.values()))
        result.update({"hover_requests_gain": hover_gain, "doc_edit_objects_gain": doc_gain,
                       "byte_cost": byte_cost, "structural_edit_cost": edit_costs,
                       "alignment_would_be_retained": retain})
    passing = [lid for lid, v in out["verdict"].items()
               if all(c["pass"] for c in v.values())]
    passing.sort(key=lambda lid: (L[lid]["simplicity"], L[lid]["size"]["bytes"]))
    result["layouts_meeting_all_budgets"] = passing
    result["simplest_meeting_budgets"] = passing[0] if passing else None
    return result


# ------------------------------------------------------------------ render

def render(r, cfg):
    scored = cfg["status"] == "frozen"
    env = r["environment"]
    L = r["layouts"]
    ids = list(L)
    lines = []
    add = lines.append
    add("# Experiment 02 — storage layout report")
    add("")
    if scored:
        add(f"**Scored run** against `{r['revision']}` (frozen).")
    else:
        add(f"**UNSCORED.** `{r['revision']}` has status `{r['status']}`; thresholds are "
            "proposals and this report makes no acceptance claim.")
    add("")
    add(f"- Commit `{env['commit']}`{' (dirty tree)' if env['dirty'] else ''}; config "
        f"`{env['config']}` sha256 `{env['config_sha256'][:16]}`")
    add(f"- Workload `{env['workload']}` digest `{env['workload_digest'][:16]}`: "
        f"{r['workload']['units']} units from experiment 00, "
        f"{r['workload']['comparable_units']} encoded by every layout")
    add(f"- Host: {env['cpu']}, {env['cpu_count']} CPUs, {env['os']}; Python "
        f"{env['python']}, single thread; load average {env['loadavg_start'][0]:.1f} → "
        f"{env['loadavg_end'][0]:.1f}; {env['elapsed_s']:.0f} s")
    add(f"- Encoding **`{env['encoding']}`** and hash **`{env['hash']}`** are placeholders. "
        "Byte figures are placeholder bytes, not codec sizes.")
    add("")
    add("Layout identities:")
    add("")
    for lid in ids:
        add(f"- `{L[lid]['identity']}` — {L[lid]['role']}")
    add("")
    add("## Verdict against the draft budgets")
    add("")
    add("| Check | Threshold | " + " | ".join(f"`{i}`" for i in ids) + " |")
    add("| --- | --- |" + " ---: |" * len(ids))
    names = list(next(iter(r["verdict"].values())))
    for name in names:
        cells = []
        for lid in ids:
            v = r["verdict"][lid][name]
            mark = "" if v["pass"] is None else ("" if v["pass"] else " ✗")
            cells.append(f"{_num(v['value'], 2)}{mark}")
        add(f"| `{name}` | {v['op']} {v['threshold']} | " + " | ".join(cells) + " |")
    add("")
    add("✗ = would fail. " + ("" if scored else "Unscored: nothing here is a decision."))
    add("")
    dec = r["decision"]
    add("## Alignment and selection (proposed rule, unscored)" if not scored else
        "## Alignment and selection")
    add("")
    if "byte_cost" in dec:
        add(f"`{dec['candidate']}` against `{dec['baseline']}` on the same units:")
        add("")
        add(f"- hover requests (mean) gain: {_num(dec['hover_requests_gain'], 3)}; "
            f"doc-edit new objects (mean) gain: {_num(dec['doc_edit_objects_gain'], 3)}")
        add(f"- total placeholder bytes cost: {_num(dec['byte_cost'], 3)}; structural edit "
            "new-object cost: " + ", ".join(f"{k} {_num(v, 3)}" for k, v in
                                            dec["structural_edit_cost"].items()))
        add(f"- alignment would be retained under the proposed rule: "
            f"**{dec['alignment_would_be_retained']}**")
    add(f"- layouts meeting every proposed budget: "
        f"{', '.join(f'`{x}`' for x in dec['layouts_meeting_all_budgets']) or 'none'}; "
        f"simplest: `{dec['simplest_meeting_budgets']}`")
    add("")
    add("## Correctness")
    add("")
    add("| Layout | Answer mismatches | Edit answer mismatches | Incremental ≠ clean | "
        "Nondeterministic | Dropped rows | Fixture failures | Refused units |")
    add("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for lid in ids:
        c = L[lid]["correctness"]
        add(f"| `{lid}` | {c['answer_mismatches']} | {c['edit_answer_mismatches']} | "
            f"{c['incremental_root_mismatches']} | {c['nondeterministic_roots']} | "
            f"{c['dropped_rows']} | {c['fixture_failures']} | "
            f"{len(L[lid]['refused_units'])} |")
    add("")
    add("Answers are compared with a logical oracle over the unit's records, including "
        "complete-negative answers for absent keys. Every fetched object is checked against "
        "its parent's ObjectId and length; descriptor tiling, counts, coverage and leaf row "
        "bounds are validated on the path consumed.")
    add("")
    add("## Size and metadata (comparable units, placeholder bytes)")
    add("")
    add("| Layout | Total MiB | Objects | Leaves | Routing nodes | Metadata share | "
        "Empty range descs | Store-distinct MiB | Bootstrap p50/p95 KiB | Max depth | "
        "Encode s |")
    add("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | ---: | ---: |")
    for lid in ids:
        s = L[lid]["size"]
        b = s["bootstrap_bytes"]
        add(f"| `{lid}` | {s['bytes'] / 2**20:.1f} | {s['objects']} | "
            f"{s['objects_by_role'].get('leaf', 0)} | {s['objects_by_role'].get('node', 0)} | "
            f"{s['metadata_share']:.3f} | {s['empty_range_descriptors']} | "
            f"{s['store_distinct_bytes'] / 2**20:.1f} | "
            f"{b['p50'] / 1024:.1f} / {b['p95'] / 1024:.1f} | {s['max_depth']} | "
            f"{s['encode_ms'] / 1e3:.1f} |")
    add("")
    add("Metadata = routing nodes, facet roots, partition root, unit root and shared "
        "dictionaries. Store-distinct counts each ObjectId once across all units "
        "(leaves carry no unit identity, so equal leaves in different contexts share).")
    add("")
    add("## Cold lookups (per query, after the one bootstrap round trip)")
    add("")
    add("| Layout | Op | n | Requests p50/p95/max | Round trips p95/max | KiB fetched p50/p95 "
        "| Cold ms p50/p95/max | Unknown |")
    add("| --- | --- | ---: | --- | --- | --- | --- | ---: |")
    for lid in ids:
        for op, o in L[lid]["queries"].items():
            if op == "hover-all" or not o["requests"].get("n"):
                continue
            rq, rt, by, ms = o["requests"], o["round_trips"], o["bytes"], o["cold_ms"]
            add(f"| `{lid}` | {op} | {rq['n']} | {rq['p50']}/{rq['p95']}/{rq['max']} | "
                f"{rt['p95']}/{rt['max']} | {by['p50'] / 1024:.1f}/{by['p95'] / 1024:.1f} | "
                f"{ms['p50']:.2f}/{ms['p95']:.2f}/{ms['max']:.1f} | {o['unknown']} |")
    add("")
    add("## Edits (sampled units; new objects a client holding the old version must fetch)")
    add("")
    add("| Layout | Edit | n | New objects p50/p95/max | New KiB p50/p95 | Amplification p50/p95 "
        "| Records re-cut p50/p95 | Incr. / clean ms p50 |")
    add("| --- | --- | ---: | --- | --- | --- | --- | --- |")
    for lid in ids:
        for kind, e in L[lid]["edits"].items():
            no, nb, am, rc = e["new_objects"], e["new_bytes"], e["amplification"], \
                e["records_cut"]
            add(f"| `{lid}` | {kind} | {no['n']} | {no['p50']}/{no['p95']}/{no['max']} | "
                f"{nb['p50'] / 1024:.1f}/{nb['p95'] / 1024:.1f} | "
                f"{_num(am.get('p50'))}/{_num(am.get('p95'))} | {rc['p50']}/{rc['p95']} | "
                f"{e['inc_ms']['p50']:.1f} / {e['clean_ms']['p50']:.1f} |")
    add("")
    add("Amplification = bytes of new objects / bytes of the rows the edit added or removed.")
    add("")
    add("## Synthetic extremes")
    add("")
    add("Objects per layout, or the refusal reason. Edits: new objects for an insert at the "
        "front, an insert just before the first forced cut, and a doc edit.")
    add("")
    add("| Fixture | " + " | ".join(f"`{i}`" for i in ids) + " |")
    add("| --- |" + " --- |" * len(ids))
    for name, rows in r["fixtures"].items():
        cells = []
        for lid in ids:
            v = rows.get(lid, {})
            if v.get("status") == "refused":
                cells.append(f"refused: {v['reason']}")
                continue
            e = v.get("edits", {})
            ed = "/".join(str(e[k]["new_objects"]) if k in e else "–" for k in
                          ("insert-at-front", "insert-near-forced-cut", "doc_edit"))
            bad = v.get("query_mismatches", 0)
            cells.append(f"{v['objects']} obj, {v['bytes'] / 1024:.0f} KiB; edits {ed}"
                         + (f"; **{bad} mismatches**" if bad else "")
                         + (f"; {v['unknown_answers']} unknown" if v.get("unknown_answers")
                            else ""))
        add(f"| {name} | " + " | ".join(cells) + " |")
    add("")
    add("## Encoder memory")
    add("")
    for lid in ids:
        m = L[lid]["size"]["encode_peak_bytes"]
        if m.get("n"):
            add(f"- `{lid}`: Python tracemalloc peak over the {m['n']} largest units: p50 "
                f"{m['p50'] / 2**20:.1f} MiB, max {m['max'] / 2**20:.1f} MiB")
    add("")
    add("## Unmeasured")
    add("")
    for u in r["unmeasured"]:
        add(f"- **{u['what']}**: {u['why']}")
    add("")
    return "\n".join(lines)
