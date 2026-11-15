"""evaluation-v2 candidates on the npm corpus (unscored; reported next to v1).

Uses rote00/v2.py's definitions where they carry over, and the same queries
(same seed) as v1:

  * partial: a query's scope is served from reused facts for covered units
    and local extraction of the rest; every sampled query's merged answer is
    compared with the fully local answer. Coverage is the mean served share
    of scope work, 1 - cost(uncovered scope) / cost(scope), with this
    ecosystem's cost model (analyze.RunGraph.cost).
  * projection (`observed-env-v1`, this ecosystem's analogue of rote00's
    interface projection): the exact key's global environment (every unit
    that declares globals or augments modules) is replaced by the
    contributors the unit's facts actually resolve into, plus the names the
    unit failed to resolve, and every extern key by its projected key
    (recursively; cycles by component). Facts are re-expressed with projected
    keys. Justification: in a unit's facts the environment is visible only
    through name resolution; a contributor that is never a resolution target
    can change the facts only by declaring a name the unit left unresolved
    (kept in the key) or by merging into a symbol the unit resolves (then it
    is a target, hence observed). Soundness is measured, not assumed: every
    projected-key collision across the corpus must carry identical projected
    facts. A client must pick, among published variants of a structural key,
    the one whose observed contributors match its own and check that its
    other contributors declare none of the unresolved names; that client-side
    check is NOT measured here, so projection coverage is an upper bound.
  * build-scripts: not applicable. npm has no step that must run before
    declarations can be read (no build scripts; lifecycle scripts were not
    run and no selected package declares one).
"""

import hashlib
import json
import random
import re
import statistics
from collections import Counter, defaultdict
from compression import zstd

from rote00 import analyze as rote

from . import analyze, keys, paths

OPS = rote.OPS
SCHEME = "observed-env-v1"
HEX = re.compile(r"[0-9a-f]{64}")
CANDIDATES = {
    "exact": {"partial_answers": False, "projection": False},
    "partial": {"partial_answers": True, "projection": False},
    "projection": {"partial_answers": False, "projection": True},
    "combined": {"partial_answers": True, "projection": True},
}


def facts_text(run, unit):
    path = paths.FACTS / run["project"] / run["config"] / unit["facts"]
    return zstd.decompress(path.read_bytes()).decode()


def project_run(run):
    """Projected key per unit of one run, and projected facts text per exact key."""
    s = run["summary"]
    docs = [u for u in s["units"] if u["tool"] == "tsdoc" and u.get("facts")]
    texts = {u["key"]: facts_text(run, u) for u in docs}
    env_keys = {u["key"] for u in s["units"] if u["tool"] == "tsc" and u.get("ambient")}
    observed, unresolved, edges = {}, {}, {}
    for u in docs:
        found = set(HEX.findall(texts[u["key"]]))
        observed[u["key"]] = sorted((found & env_keys) - {u["key"]})
        unresolved[u["key"]] = sorted(set(re.findall(r'other\|unresolved:([^"\\]+)',
                                                     texts[u["key"]])))
        edges[u["key"]] = sorted(set(u["externs"]) | set(observed[u["key"]]))
    by_key = {u["key"]: u for u in docs}
    base = {"scheme": SCHEME, "compiler": s["typescript"], "options": s["semantic_options"],
            "lib": s["lib_files"]}
    pk = {}
    for comp in keys.sccs(sorted(by_key), {k: [e for e in v if e in by_key]
                                           for k, v in edges.items()}):
        members = set(comp)
        rows = []
        for k in comp:
            u = by_key[k]
            ident = keys.identity(u["package"] | {"kind": u["package"]["admission"]})
            ext = [[n, "self" if e in members else pk.get(e, "unproduced")]
                   for n, e in zip(u["extern_names"], u["externs"])]
            rows.append({"package": ident, "externs": sorted(ext),
                         "observed_env": sorted("self" if e in members else pk.get(e, "?")
                                                for e in observed[k]),
                         "unresolved": unresolved[k]})
        if len(comp) == 1:
            pk[comp[0]] = keys.h(dict(base, **rows[0]))
            continue
        digest = keys.h(dict(base, component=sorted(rows, key=keys.canonical)))
        for k, row in zip(comp, rows):
            pk[k] = keys.h({"component": digest, "member": row["package"]})
    pattern = re.compile("|".join(re.escape(k) for k in sorted(pk, key=len, reverse=True))) \
        if pk else None
    projected = {}
    for k, text in texts.items():
        ptext = pattern.sub(lambda m: pk[m.group(0)], text) if pattern else text
        projected[k] = ptext
    return pk, projected, observed


def served_share(graph, scope, covered, op, partial):
    uncovered = [u for u in scope if u["key"] not in covered]
    if not uncovered:
        return 0.0
    if not partial:
        return 1.0
    total = graph.cost(scope, op)
    return graph.cost(uncovered, op) / total if total else 1.0


def run(corpus, evaluation, v1, good, graphs):
    qcfg = evaluation["queries"]
    proj = {}
    for r in good:
        rid = f"{r['project']}/{r['config']}"
        pk, ptexts, observed = project_run(r)
        proj[rid] = {"pk": pk, "texts": ptexts, "observed": observed,
                     "digest": {k: hashlib.sha256(t.encode()).hexdigest()
                                for k, t in ptexts.items()}}
    # Soundness: one projected key, one projected fact set, across the corpus.
    groups = defaultdict(lambda: {"digests": set(), "exact": set(), "runs": set()})
    for r in good:
        rid = f"{r['project']}/{r['config']}"
        for u in r["summary"]["units"]:
            if analyze.is_dep_doc(u) and u.get("facts"):
                g = groups[proj[rid]["pk"][u["key"]]]
                g["digests"].add(proj[rid]["digest"][u["key"]])
                g["exact"].add(u["key"])
                g["runs"].add(rid)
    conflicts = [{"projected_key": k, "runs": sorted(g["runs"])}
                 for k, g in groups.items() if len(g["digests"]) > 1]
    observed_sizes = [len(v) for p in proj.values() for v in p["observed"].values()]
    stats = {"scheme": SCHEME, "exact_keys": len({k for g in groups.values() for k in g["exact"]}),
             "projected_keys": len(groups),
             "projected_keys_merging_exact": sum(1 for g in groups.values() if len(g["exact"]) > 1),
             "projected_keys_across_projects": sum(
                 1 for g in groups.values() if len({x.split("/")[0] for x in g["runs"]}) > 1),
             "conflicts": conflicts,
             "units_observing_no_env": sum(1 for n in observed_sizes if n == 0),
             "units": len(observed_sizes)}

    rows_by_run = {row["run"]: row for row in v1["runs"] if row["status"] == "ok"}
    per_run = []
    mismatches = Counter()
    for r in good:
        rid = f"{r['project']}/{r['config']}"
        row1 = rows_by_run[rid]
        analyze._REF_INDEX.clear()
        graph = graphs[(r["project"], r["config"])]
        deps = graph.deps
        admitted = [u for u in deps if u["package"].get("kind") == "registry" and u.get("facts")]
        others = [o for o in good if o["project"] != r["project"]]
        store_exact, store_proj = {}, {}
        for o in others:
            orid = f"{o['project']}/{o['config']}"
            for u in o["summary"]["units"]:
                if analyze.is_dep_doc(u) and u.get("facts"):
                    store_exact.setdefault(u["key"], (o, u))
                    store_proj.setdefault(proj[orid]["pk"][u["key"]], (orid, u))
        p = proj[rid]
        inverse = defaultdict(set)
        for k, v in p["pk"].items():
            inverse[v].add(k)
        ambiguous = {v for v, ks in inverse.items() if len(ks) > 1}
        covered_exact = {u["key"] for u in admitted if u["key"] in store_exact}
        covered_proj, ambiguous_units = set(), 0
        for u in admitted:
            pkey = p["pk"][u["key"]]
            if pkey not in store_proj:
                continue
            orid, src = store_proj[pkey]
            if proj[orid]["digest"][src["key"]] != p["digest"][u["key"]]:
                mismatches["projection"] += 1
            if set(HEX.findall(proj[orid]["texts"][src["key"]])) & ambiguous:
                ambiguous_units += 1
                continue
            covered_proj.add(u["key"])
        local_exact = {u["key"]: analyze.load_facts(r, u) for u in deps if u.get("facts")}
        local_proj = {k: json.loads(t) for k, t in p["texts"].items()}
        cache = {}

        def store_exact_facts(key):
            if ("e", key) not in cache:
                o, src = store_exact[key]
                cache[("e", key)] = analyze.load_facts(o, src)
            return cache[("e", key)]

        def store_proj_facts(key):
            pkey = p["pk"][key]
            if ("p", pkey) not in cache:
                orid, src = store_proj[pkey]
                cache[("p", pkey)] = json.loads(proj[orid]["texts"][src["key"]])
            return cache[("p", pkey)]

        def to_proj(op, q):
            if op == "declaration":
                return (q[0], q[1])
            if op == "references":
                return HEX.sub(lambda m: p["pk"].get(m.group(0), m.group(0)), q)
            return q

        rng = random.Random(f"{qcfg['seed']}:{rid}")
        qs = analyze.sample_queries(graph, qcfg, rng, local_exact)
        direct = analyze.direct_dep_docs(graph)
        row = {"run": rid, "status": "ok", "covered_exact": len(covered_exact),
               "covered_projected": len(covered_proj), "ambiguous_projected_units": ambiguous_units,
               "dependency_doc_units": len(deps), "candidates": {}}
        for name, c in CANDIDATES.items():
            covered = covered_proj if c["projection"] else covered_exact
            served, local_shares, full, refusals, bad = {}, {}, {}, Counter(), 0
            for op in OPS:
                use_proj = c["projection"] and op != "references"
                cov = covered if op != "references" else covered_exact
                local_of = local_proj.get if use_proj else local_exact.get
                store_of = store_proj_facts if use_proj else store_exact_facts
                vals, shares, nfull = [], [], 0
                for q in qs[op]:
                    scope = analyze.scope_of(op, q, graph, direct)
                    if not scope:
                        vals.append(1.0)
                        shares.append(0.0)
                        nfull += 1
                        continue
                    share = served_share(graph, scope, cov, op, c["partial_answers"])
                    uncovered = [u for u in scope if u["key"] not in cov]
                    if uncovered and not c["partial_answers"]:
                        vals.append(0.0)
                        shares.append(1.0)
                        continue
                    pq = to_proj(op, q) if use_proj else q
                    expected = analyze.answer(op, pq, scope, local_of)
                    got = analyze.answer(op, pq, scope,
                                      lambda k: store_of(k) if k in cov else local_of(k))
                    if expected != got:
                        bad += 1
                    if rote.is_refused(got):
                        refusals[op] += 1
                        vals.append(0.0)
                        shares.append(1.0)
                        continue
                    if not uncovered:
                        nfull += 1
                    vals.append(1.0 - share)
                    shares.append(share)
                n = len(qs[op])
                full[op] = nfull / n if n else None
                served[op] = statistics.fmean(vals) if vals else None
                local_shares[op] = statistics.median(shares) if shares else None
            ctx = {"planning_cpu_s": row1["work"]["context_components"]["planning_cpu_s"],
                   "key_computation_cpu_s":
                       row1["work"]["context_components"]["key_computation_cpu_s"],
                   "total": row1["work"]["context_establishment_cpu_s"]}
            w = analyze.work(graph, covered, ctx)
            wr = analyze.work(graph, covered_exact, ctx)
            w["references"] = wr["references"]
            if c["projection"]:
                fetched = sum(len(zstd.compress(proj[store_proj[p["pk"][k]][0]]["texts"]
                                                [store_proj[p["pk"][k]][1]["key"]].encode(), 19))
                              for k in covered)
            else:
                fetched = sum(store_exact[k][1]["facts_zst_bytes"] for k in covered)
            row["candidates"][name] = {
                "unit_coverage": len(covered) / len(deps) if deps else None,
                "query_coverage_all_or_nothing": full,
                "query_coverage": served if c["partial_answers"] else full,
                "median_query_local_work_share": local_shares,
                "refused_answers": dict(refusals), "answer_mismatches": bad,
                "work": w, "fetched_bytes": fetched,
                "context_unmeasured": (["client variant selection (observed-env check)"]
                                       if c["projection"] else []),
            }
        per_run.append(row)
    failed = [row for row in v1["runs"] if row["status"] != "ok"]
    result = {"runs": per_run + failed, "projection": stats,
              "mismatches": dict(mismatches), "latency": {"exact": v1["latency"]},
              "build_scripts": "not applicable to npm (see module docstring)"}
    result["verdicts"] = {}
    for name, c in CANDIDATES.items():
        result["verdicts"][name] = verdict(result, evaluation, name, c, v1)
    return result


def verdict(result, ev, name, c, v1):
    b = ev["budgets"]
    rows = [r for r in result["runs"] if r.get("status") == "ok"]
    cand = [r["candidates"][name] for r in rows]
    med = rote.median
    conflicts = len(v1["conflicts"]) + len(v1["mismatches"])
    if c["projection"]:
        conflicts += len(result["projection"]["conflicts"]) + result["mismatches"].get(
            "projection", 0)
    lat = v1["latency"]
    checks = {
        "min_unit_coverage": (med(x["unit_coverage"] for x in cand), ">=", b["min_unit_coverage"]),
        **{f"min_query_coverage_{op}": (med(x["query_coverage"][op] for x in cand), ">=",
                                        b[f"min_query_coverage_{op}"]) for op in OPS},
        "min_avoided_extraction_share": (med(x["work"]["declaration"]["avoided_share"]
                                             for x in cand), ">=",
                                         b["min_avoided_extraction_share"]),
        "max_context_establishment_share": (med(x["work"]["context_establishment_share"]
                                                for x in cand), "<=",
                                            b["max_context_establishment_share"]),
        "max_warm_query_p95_ms": (max(v["warm"]["p95_ms"] or 0 for v in lat.values()), "<=",
                                  b["max_warm_query_p95_ms"]),
        "max_cold_query_p95_ms": (max(v["cold"]["p95_ms"] or 0 for v in lat.values()), "<=",
                                  b["max_cold_query_p95_ms"]),
        "max_fetched_bytes_per_run_mib": (max(x["fetched_bytes"] for x in cand) / 2**20, "<=",
                                          b["max_fetched_bytes_per_run_mib"]),
        "max_failed_run_share": (1 - len(rows) / len(result["runs"]), "<=",
                                 b["max_failed_run_share"]),
        "required_answer_mismatches": (sum(x["answer_mismatches"] for x in cand) + conflicts,
                                       "<=", b["required_answer_mismatches"]),
    }
    return {k: {"value": v, "op": op, "threshold": t,
                "pass": v is not None and (v >= t if op == ">=" else v <= t)}
            for k, (v, op, t) in checks.items()}
