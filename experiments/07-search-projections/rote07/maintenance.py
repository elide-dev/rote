"""Index maintenance on the real corpus: every change set against a clean rebuild.

The approach is experiment 04's: drive a seeded sequence of change sets over
real units, and after each one compare every logical component of the
incrementally maintained index with an index rebuilt from scratch from the
admitted projections alone (SEARCH-18, SEARCH-27, CHANGE-6). Ranked results,
exact-name and references answers for sampled queries must also be equal.

Sequence: admission in `admission_batches` random batches (late targets
arise naturally: a unit's references arrive before or after their targets);
withdrawal of the packages with the most units, then random packages; then
re-admission of one withdrawn package. Before each change set a cursor is
opened; after it, the cursor must be refused (SEARCH-14). After a withdrawal,
no answer may contain a withdrawn entry or occurrence (suppression).
"""

import gc
import random
import time

from . import index

SUPPRESSION_NAMES = 50


def plan(projections, m):
    rng = random.Random(m["seed"])
    keys = sorted(projections)
    order = keys[:]
    rng.shuffle(order)
    n = m["admission_batches"]
    steps = [{"label": f"admit batch {i + 1}/{n}", "kind": "admission",
              "admit": order[i * len(order) // n:(i + 1) * len(order) // n], "withdraw": []}
             for i in range(n)]
    packages = {}
    for k in keys:
        p = projections[k]["package"]
        packages.setdefault(f"{p['name']}@{p['version']}", []).append(k)
    by_size = sorted(packages, key=lambda p: (-len(packages[p]), p))
    chosen = by_size[:m["withdraw_top"]]
    rest = sorted(set(packages) - set(chosen))
    chosen += rng.sample(rest, m["withdraw_random"])
    for p in chosen:
        steps.append({"label": f"withdraw {p} ({len(packages[p])} units)", "kind": "withdrawal",
                      "admit": [], "withdraw": packages[p], "package": p})
    for p in chosen[-m["readmit"]:] if m["readmit"] else []:
        steps.append({"label": f"re-admit {p}", "kind": "readmission",
                      "admit": packages[p], "withdraw": [], "package": p})
    return steps


def compare_answers(incr, clean, queries, conf, top_k, rng):
    mism = 0
    for q in queries:
        if incr.search(q["query"], conf, top_k)["hits"] != clean.search(q["query"], conf, top_k)["hits"]:
            mism += 1
    eids = sorted(clean.entries)
    for eid in rng.sample(eids, min(len(eids), len(queries))):
        if incr.refs_to(eid) != clean.refs_to(eid):
            mism += 1
        name = clean.entries[eid][1].rsplit("::", 1)[-1]
        if incr.exact_name(name) != clean.exact_name(name):
            mism += 1
    return mism


def suppression(incr, withdrawn_units, names, queries, conf, top_k):
    """Leaks of withdrawn units into any answer, and time until the first clean answer."""
    leaks = 0
    for name in names:
        leaks += sum(1 for e in incr.exact_name(name) if e.split("|", 1)[0] in withdrawn_units)
    for q in queries:
        for _, _, eids in incr.search(q["query"], conf, top_k)["hits"]:
            leaks += sum(1 for e in eids if e.split("|", 1)[0] in withdrawn_units)
    for t, d in incr.refs.items():
        leaks += sum(1 for u in d if u in withdrawn_units)
    return leaks


def run(projections, cfg, confs, queries):
    m = cfg["maintenance"]
    rng = random.Random(f"{m['seed']}:queries")
    # the configuration using the most fields, so every postings list is compared
    conf_id = max(confs, key=lambda c: (sum(1 for w in confs[c]["weights"].values() if w), c))
    conf = confs[conf_id]
    top_k = 10
    incr = index.Index()
    admitted = set()
    records = []
    for step in plan(projections, m):
        sample_q = rng.sample(queries, min(len(queries), m["queries_per_step"]))
        cursor = incr.open_cursor(sample_q[0]["query"], conf_id, 10)
        withdrawn_names = []
        for k in step["withdraw"]:
            withdrawn_names += [e.rsplit("|", 2)[1].rsplit("::", 1)[-1]
                                for e in incr.units[k]["entries"]]
        gc.collect()
        gc.disable()
        t0, w0 = time.process_time(), time.perf_counter()
        work = incr.apply(admit=[projections[k] for k in step["admit"]], withdraw=step["withdraw"])
        apply_cpu, apply_wall = time.process_time() - t0, time.perf_counter() - w0
        gc.enable()
        admitted |= set(step["admit"])
        admitted -= set(step["withdraw"])
        rec = {"label": step["label"], "kind": step["kind"], "units_admitted": len(step["admit"]),
               "units_withdrawn": len(step["withdraw"]), "work": work,
               "apply_cpu_s": apply_cpu, "apply_wall_s": apply_wall,
               "entries_live": len(incr.entries), "payloads_live": len(incr.payloads)}
        try:
            incr.page(cursor, conf)
            rec["stale_cursor_accepted"] = 1
        except index.RestartRequired:
            rec["stale_cursor_accepted"] = 0
        if step["withdraw"]:
            names = sorted(set(withdrawn_names))
            names = random.Random(step["label"]).sample(names, min(len(names), SUPPRESSION_NAMES))
            w0 = time.perf_counter()
            first = incr.search(sample_q[0]["query"], conf, top_k)
            rec["suppression_s"] = apply_wall + (time.perf_counter() - w0)
            gone = set(step["withdraw"])
            rec["suppression_leaks"] = suppression(incr, gone, names, sample_q, conf, top_k) + sum(
                1 for _, _, eids in first["hits"] for e in eids if e.split("|", 1)[0] in gone)
        gc.collect()
        t0 = time.process_time()
        clean = index.build(projections, order=sorted(admitted))
        rec["clean_cpu_s"] = time.process_time() - t0
        rec["mismatch"] = index.compare(incr, clean)
        rec["answer_mismatches"] = compare_answers(incr, clean, sample_q, conf, top_k, rng)
        del clean
        records.append(rec)
        print(f"  maintenance {step['label']}: apply {apply_cpu:.2f} s, clean {rec['clean_cpu_s']:.2f} s, "
              f"mismatches {sum(rec['mismatch'].values()) + rec['answer_mismatches']}", flush=True)
    return records
