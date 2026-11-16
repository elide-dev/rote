"""evaluation-v2: partial answers, interface projection, published build-script outputs.

Reads the same build/runs and build/facts as evaluation-v1 and draws the same
queries (same seed). Each candidate in the contract is a combination of three
switches; `exact` is the v1 method under v2 accounting. See
config/evaluation-v2.toml for the definitions this module implements.
"""

import hashlib
import json
import os
import random
import statistics
import time
from collections import Counter, defaultdict
from compression import zstd

from . import analyze, buildscripts, facts as factsmod, manifest, paths, projection

OPS = analyze.OPS


def loo_candidates(ev):
    """Candidates over the leave-one-project-out store (the producer-backfill
    candidates of the same contract are evaluated by rote00/backfill.py)."""
    return {n: c for n, c in ev["candidates"].items()
            if c.get("store", "leave-one-project-out") == "leave-one-project-out"}


# ------------------------------------------------------------------ loading

def timing_units(run_dir):
    path = run_dir / "cargo-timing.html"
    if not path.is_file():
        return None
    text = path.read_text()
    start = text.index("UNIT_DATA = ") + len("UNIT_DATA = ")
    return json.loads(text[start:text.index("];", start) + 1])


def unit_graph(run_dir):
    path = run_dir / "unit-graph.json"
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def load_projected(run, unit):
    path = factsmod.FACTS / run["project"] / run["config"] / unit["projected_facts"]
    return json.loads(zstd.decompress(path.read_bytes()))


def sha256_throughput():
    """Bytes per CPU second for SHA-256 on this host (verification model)."""
    buf = os.urandom(1 << 20) * 64
    t0 = time.process_time()
    hashlib.sha256(buf).digest()
    return len(buf) / max(time.process_time() - t0, 1e-9)


def key_computation(project, config, run, rows):
    """CPU seconds to compute this configuration's exact and projected keys."""
    t0 = time.process_time()
    _, _, _, units, _, _ = factsmod.load_run(project, config)
    exact = time.process_time() - t0
    if not any("projected_key" in r for r in rows):
        return exact, None
    cfgs = factsmod.target_cfgs(run, sorted({r["target"] for r in rows}))
    projection.scan_package.cache_clear()
    t0 = time.process_time()
    projector = projection.Projector(cfgs, factsmod.package_dir_of(units),
                                     run["toolchain"]["rustc"])
    projector.keys(rows)
    return exact, time.process_time() - t0


# ------------------------------------------------------------------ per-run helpers

class Closures:
    """Memoized rustc extern closures and reference scopes for one run."""

    def __init__(self, graph):
        self.graph = graph
        self.memo = {}
        self.deps = [u for u in graph.units if analyze.is_dep_doc(u)]
        self.scopes = {}

    def of(self, unit):
        k = (unit["tool"], unit["key"])
        if k not in self.memo:
            self.memo[k] = frozenset(self.graph.rustc_closure(unit))
        return self.memo[k]

    def dependents_scope(self, defining_key):
        if defining_key not in self.scopes:
            self.scopes[defining_key] = [u for u in self.deps if u.get("self_key") == defining_key
                                         or defining_key in self.of(u)]
        return self.scopes[defining_key]

    def cost(self, units, op):
        """Local extraction CPU for `units`: their doc work plus their rmeta closures."""
        closure = set()
        doc = 0.0
        for u in units:
            closure |= self.of(u)
            doc += (u.get("refs_cpu_s") or 0.0) if op == "references" else u["cpu_s"]
        rustc = self.graph.rustc_by_key
        return doc + sum(rustc[k]["cpu_s"] for k in closure if k in rustc)


def build_script_context(graph, closures, bs_wall, records, covered_bks):
    """rustc keys and wall seconds a client spends on build scripts.

    With `covered_bks` None every build script is compiled and run (v1). With a
    set, a run whose BK is covered is fetched; everything else stays local.
    """
    bs_rows = [u for u in graph.units if analyze.is_build_script(u)]
    if covered_bks is None:
        local_compile = {u["key"] for u in bs_rows}
        run_wall = bs_wall
    else:
        covered = [r for r in records if r["bk"] in covered_bks]
        local = [r for r in records if r["bk"] not in covered_bks]
        skip = {r["compile_key"] for r in covered} - {r["compile_key"] for r in local}
        local_compile = {u["key"] for u in bs_rows} - skip
        attributed = sum(r["wall_s"] or 0.0 for r in records)
        # Wall time Cargo did not attribute to a matched run stays local.
        run_wall = sum(r["wall_s"] or 0.0 for r in local) + max(0.0, bs_wall - attributed)
    keys = set(local_compile)
    for k in local_compile:
        if k in graph.rustc_by_key:
            keys |= closures.of(graph.rustc_by_key[k])
    cpu = sum(graph.rustc_by_key[k]["cpu_s"] for k in keys if k in graph.rustc_by_key)
    return keys, cpu, run_wall


def work(graph, closures, deps, decl_cov, refs_cov, ctx_keys, ctx_cpu):
    """v1's work model with separate covered sets for declaration and references facets."""
    nonprivate = [u for u in graph.units if u["tool"] == "rustc"
                  and u["package"].get("kind") != "private"]
    out = {}
    for op, covered, doc_cost in (("declaration", decl_cov, lambda u: u["cpu_s"]),
                                  ("references", refs_cov,
                                   lambda u: u.get("refs_cpu_s") or 0.0)):
        base = analyze.cpu(nonprivate) + ctx_cpu["bs_wall_total"] + sum(doc_cost(u) for u in deps)
        uncovered = [u for u in deps if u["key"] not in covered]
        fb = set()
        for u in uncovered:
            fb |= closures.of(u)
        fb_cpu = sum(graph.rustc_by_key[k]["cpu_s"] for k in fb - ctx_keys)
        reuse = ctx_cpu["total"] + fb_cpu + sum(doc_cost(u) for u in uncovered)
        out[op] = {"base_cpu_s": base, "reuse_cpu_s": reuse, "avoided_cpu_s": base - reuse,
                   "avoided_share": (base - reuse) / base if base else 0.0,
                   "fallback_units": len(uncovered)}
    base = out["declaration"]["base_cpu_s"]
    out["context_establishment_cpu_s"] = ctx_cpu["total"]
    out["context_establishment_share"] = ctx_cpu["total"] / base if base else 0.0
    out["context_components"] = {k: v for k, v in ctx_cpu.items() if k != "bs_wall_total"}
    return out


# ------------------------------------------------------------------ analysis

def analyze_v2(corpus, ev, v1_result):
    runs = analyze.load_runs(corpus)
    good = [r for r in runs if analyze.ok(r)]
    graphs = {(r["project"], r["config"]): analyze.RunGraph(r) for r in good}
    projects = {p.id: p for p in corpus.projects}
    configs = {(p.id, c.id): c for p, c in corpus.runs()}
    has_projection = all("projected_key" in u for r in good for u in r["summary"]["units"]
                         if u["tool"] == "rustdoc")
    throughput = sha256_throughput()

    # Build-script runs per configuration.
    bs = {}
    bs_problems = Counter()
    for r in good:
        rid = f"{r['project']}/{r['config']}"
        run_dir = paths.RUNS / r["project"] / r["config"]
        graph = unit_graph(run_dir)
        bs[rid] = buildscripts.runs(graph, r["summary"]["units"], timing_units(run_dir)) \
            if graph else []
        for rec in bs[rid]:
            if rec["problem"]:
                bs_problems[rec["problem"]] += 1
    bs_conflicts = buildscripts.soundness(bs)

    # Projection soundness: one projected key, one set of projected parts.
    proj_groups, proj_conflicts = projection.soundness(
        (f"{r['project']}/{r['config']}", u) for r in good for u in r["summary"]["units"]
        if analyze.is_dep_doc(u) and u.get("projected_facts"))
    exact_doc_keys = {u["key"] for r in good for u in r["summary"]["units"]
                      if analyze.is_dep_doc(u) and u.get("facts")}
    proj_stats = {"measured": has_projection, "exact_keys": len(exact_doc_keys),
                  "projected_keys": len(proj_groups),
                  "projected_keys_merging_exact": sum(1 for g in proj_groups.values()
                                                      if len(g["exact"]) > 1),
                  "conflicts": proj_conflicts}

    cands = loo_candidates(ev)
    qcfg = ev["queries"]
    per_run = []
    mismatches = defaultdict(list)
    for r in runs:
        rid = f"{r['project']}/{r['config']}"
        if not analyze.ok(r):
            per_run.append({"run": rid, "status": "failed"})
            continue
        graph = graphs[(r["project"], r["config"])]
        closures = Closures(graph)
        rows = graph.units
        deps = closures.deps
        admitted = [u for u in deps if u["package"].get("kind") == "registry"]
        others = [o for o in good if o["project"] != r["project"]]

        # Leave-one-project-out stores.
        store_exact, store_proj, store_bk = {}, {}, {}
        for o in others:
            orid = f"{o['project']}/{o['config']}"
            for u in o["summary"]["units"]:
                if analyze.is_dep_doc(u) and u.get("facts"):
                    store_exact.setdefault(u["key"], (o, u))
                    if u.get("projected_facts"):
                        store_proj.setdefault(u["projected_key"], (o, u))
            for rec in bs.get(orid, ()):
                if rec["bk"] and rec["outputs"] is not None:
                    store_bk.setdefault(rec["bk"], (orid, rec))

        covered_exact = {u["key"] for u in admitted if u.get("facts") and u["key"] in store_exact}
        for u in admitted:
            if u["key"] in covered_exact:
                src = store_exact[u["key"]][1]
                if src["facts_digest"] != u["facts_digest"]:
                    mismatches["exact"].append({"run": rid, "crate": u["crate"]})

        # Projection: covered facets, ambiguity, reuse correctness.
        cache = {}

        def cached(tag, key, loader):
            if (tag, key) not in cache:
                cache[(tag, key)] = loader()
            return cache[(tag, key)]

        covered_proj = set()
        ambiguous_units = 0
        if has_projection:
            _, ambiguous = projection.inverse({u["key"]: u["projected_key"] for u in rows
                                               if u["tool"] == "rustc"})
            for u in admitted:
                if not u.get("projected_facts") or u["projected_key"] not in store_proj:
                    continue
                o, src = store_proj[u["projected_key"]]
                if src["projected_part_digests"] != u["projected_part_digests"]:
                    mismatches["projection"].append({"run": rid, "crate": u["crate"],
                                                     "store_from": f"{o['project']}/{o['config']}"})
                pf = cached("sp", u["projected_key"], lambda o=o, src=src: load_projected(o, src))
                if projection.ambiguous_tokens(pf, ambiguous):
                    ambiguous_units += 1
                    continue
                covered_proj.add(u["key"])

        # Build-script outputs.
        records = bs[rid]
        covered_bks = set()
        for rec in records:
            if rec["bk"] in store_bk:
                src_rid, src = store_bk[rec["bk"]]
                if rec["outputs"] != src["outputs"]:
                    mismatches["build-scripts"].append({"run": rid, "package": rec["package"],
                                                        "store_from": src_rid})
                covered_bks.add(rec["bk"])
        fetched_out_dir = [rec["out_dir_bytes"] for rec in records if rec["bk"] in covered_bks]
        out_dir_unmeasured = sum(1 for rec in records if rec["bk"] in covered_bks
                                 and rec["out_dir_bytes"] is None
                                 and (rec["outputs"] or {}).get("out_dir_digest")
                                 not in (None, projection.EMPTY_TREE))
        out_dir_bytes = sum(b for b in fetched_out_dir if b)

        # Client-side charges.
        run_rec = r["run"]
        ug = run_rec.get("unit_graph")
        planning = (ug["user_s"] + ug["sys_s"]) if ug else None
        keys_exact, keys_proj = key_computation(projects[r["project"]],
                                                configs[(r["project"], r["config"])],
                                                run_rec, rows)
        bs_wall = r["build_script_wall_s"] or 0.0

        # Queries: identical draw to v1.
        rng = random.Random(f"{qcfg['seed']}:{rid}")
        local_exact = {}
        for u in rows:
            if u["tool"] == "rustdoc" and u.get("facts"):
                local_exact[u["key"]] = analyze.load_facts(r, u)
        queries = analyze.sample_queries(r, graph, qcfg, rng, local_exact)
        direct = analyze.direct_dep_docs(graph)
        local_proj = {}
        if has_projection:
            for u in deps:
                if u.get("projected_facts"):
                    local_proj[u["key"]] = load_projected(r, u)

        def store_exact_facts(key):
            o, src = store_exact[key]
            return cached("se", key, lambda: analyze.load_facts(o, src))

        by_key = {u["key"]: u for u in deps}

        def store_proj_facts(key):
            pk = by_key[key]["projected_key"]
            o, src = store_proj[pk]
            return cached("sp", pk, lambda: load_projected(o, src))

        row = {"run": rid, "status": "ok", "target": r["target"],
               "dependency_doc_units": len(deps), "admitted": len(admitted),
               "covered_exact": len(covered_exact), "covered_projected": len(covered_proj),
               "ambiguous_projected_units": ambiguous_units,
               "build_script_runs": len(records),
               "build_script_runs_registry": sum(1 for x in records
                                                 if x["package"]["kind"] == "registry"),
               "build_script_runs_covered": sum(1 for x in records if x["bk"] in covered_bks),
               "build_script_runs_unkeyed": sum(1 for x in records if x["bk"] is None
                                                and x["package"]["kind"] == "registry"),
               "out_dir_bytes_fetched": out_dir_bytes,
               "out_dir_bytes_unmeasured_runs": out_dir_unmeasured,
               "planning_cpu_s": planning, "key_cpu_s": keys_exact,
               "projected_key_cpu_s": keys_proj, "candidates": {}}

        for name, c in cands.items():
            proj = c["projection"] and has_projection
            if c["projection"] and not has_projection:
                row["candidates"][name] = {"unmeasured": "no projected facts in build/facts"}
                continue
            decl_cov = covered_proj if proj else covered_exact
            refs_cov = covered_exact
            if c["build_script_outputs"]:
                ctx_keys, bs_cpu, run_wall = build_script_context(graph, closures, bs_wall,
                                                                  records, covered_bks)
                verify = out_dir_bytes / throughput
            else:
                ctx_keys, bs_cpu, run_wall = build_script_context(graph, closures, bs_wall,
                                                                  records, None)
                verify = 0.0
            key_cpu = keys_exact + ((keys_proj or 0.0) if proj else 0.0)
            ctx_cpu = {"build_script_rustc_cpu_s": bs_cpu, "build_script_run_wall_s": run_wall,
                       "planning_cpu_s": planning, "key_computation_cpu_s": key_cpu,
                       "verification_cpu_s": verify, "bs_wall_total": bs_wall}
            ctx_cpu["total"] = bs_cpu + run_wall + (planning or 0.0) + key_cpu + verify
            w = work(graph, closures, deps, decl_cov, refs_cov, ctx_keys, ctx_cpu)

            op_full, op_served, op_local_share, refusals, answer_mismatch = {}, {}, {}, \
                Counter(), 0
            for op in OPS:
                covered = refs_cov if op == "references" else decl_cov
                use_proj = proj and op != "references"
                local_of = (lambda k: local_proj.get(k)) if use_proj else local_exact.get
                store_of = store_proj_facts if use_proj else store_exact_facts
                full = 0
                served, local_shares = [], []
                for q in queries[op]:
                    if op == "declaration":
                        scope = [graph.by_key[q[0]]]
                    elif op == "prefix":
                        scope = direct
                    else:
                        scope = closures.dependents_scope(q.split("|", 1)[0])
                    if not scope:
                        full += 1
                        served.append(1.0)
                        local_shares.append(0.0)
                        continue
                    uncovered = [u for u in scope if u["key"] not in covered]
                    if c["partial_answers"]:
                        share = closures.cost(uncovered, op) / (closures.cost(scope, op) or 1.0) \
                            if uncovered else 0.0
                    else:
                        share = 1.0 if uncovered else 0.0
                    if uncovered and not c["partial_answers"]:
                        served.append(0.0)
                        local_shares.append(1.0)
                        continue
                    expected = analyze.answer(op, q, scope, local_of)
                    got = analyze.answer(op, q, scope,
                                         lambda k: store_of(k) if k in covered else local_of(k))
                    if expected != got:
                        answer_mismatch += 1
                    if analyze.is_refused(got):
                        refusals[op] += 1
                        served.append(0.0)
                        local_shares.append(1.0)
                        continue
                    if not uncovered:
                        full += 1
                    served.append(1.0 - share)
                    local_shares.append(share)
                n = len(queries[op])
                op_full[op] = full / n if n else None
                op_served[op] = statistics.fmean(served) if served else None
                op_local_share[op] = statistics.median(local_shares) if local_shares else None
            if proj:
                fetched = sum(store_proj[by_key[k]["projected_key"]][1]["projected_zst_bytes"]
                              for k in decl_cov) \
                    + sum(store_exact[k][1]["facts_zst_bytes"] for k in refs_cov)
            else:
                fetched = sum(store_exact[k][1]["facts_zst_bytes"] for k in covered_exact)
            if c["build_script_outputs"]:
                fetched += out_dir_bytes
            row["candidates"][name] = {
                "unit_coverage": len(decl_cov) / len(deps) if deps else None,
                "unit_coverage_references": len(refs_cov) / len(deps) if deps else None,
                "query_coverage_all_or_nothing": op_full,
                "query_coverage": op_served if c["partial_answers"] else op_full,
                "median_query_local_work_share": op_local_share,
                "refused_answers": dict(refusals), "answer_mismatches": answer_mismatch,
                "work": w, "fetched_bytes": fetched,
                "context_unmeasured": [k for k, v in (("planning", planning),) if v is None]
                + (["verification bytes"] if c["build_script_outputs"] and out_dir_unmeasured
                   else []),
            }
        row["_queries"] = queries
        row["_direct"] = [u["key"] for u in direct]
        per_run.append(row)

    latency = {"exact": v1_result["latency"]}
    if has_projection:
        latency["projection"] = measure_latency_projected(good, graphs, per_run, ev)
    for row in per_run:
        row.pop("_queries", None)
        row.pop("_direct", None)
    return {"runs": per_run, "projection": proj_stats,
            "build_scripts": {"conflicts": bs_conflicts, "problems": dict(bs_problems),
                              "sha256_bytes_per_cpu_s": throughput},
            "mismatches": {k: v for k, v in mismatches.items()}, "latency": latency}


def measure_latency_projected(good, graphs, per_run, ev):
    """v1's latency method with declaration/prefix served from projected facts.

    Cold adds the client's ambiguity scan over each projected unit's facts.
    """
    reps = ev["simulation"]["repetitions"]
    by_run = {row["run"]: row for row in per_run if row["status"] == "ok"}
    first = {}
    for r in good:
        for u in r["summary"]["units"]:
            if u["tool"] == "rustdoc" and u.get("projected_facts"):
                first.setdefault(u["projected_key"], (r, u))
    samples = {op: {"warm": [], "cold": []} for op in ("declaration", "prefix")}
    admission = []
    for r in good:
        rid = f"{r['project']}/{r['config']}"
        row = by_run[rid]
        graph = graphs[(r["project"], r["config"])]
        _, ambiguous = projection.inverse({u["key"]: u["projected_key"] for u in graph.units
                                           if u["tool"] == "rustc"})
        direct = [graph.by_key[k] for k in row["_direct"]]
        path_of = {}
        for u in graph.units:
            if u["tool"] == "rustdoc" and u.get("projected_facts"):
                src_r, src_u = first[u["projected_key"]]
                path_of[u["key"]] = (factsmod.FACTS / src_r["project"] / src_r["config"] /
                                     src_u["projected_facts"])
        warm = {}

        def cold_load(key):
            return json.loads(zstd.decompress(path_of[key].read_bytes()))

        # The ambiguity check runs once per fetched unit when the client admits
        # it, not per query; timed separately.
        for key in sorted(path_of):
            text = zstd.decompress(path_of[key].read_bytes()).decode()
            t0 = time.perf_counter()
            projection.HEX_KEY.findall(text)
            admission.append((time.perf_counter() - t0) * 1000)

        def warm_load(key):
            if key not in warm:
                warm[key] = cold_load(key)
            return warm[key]

        for op in samples:
            for q in row["_queries"][op][:50]:
                scope = [graph.by_key[q[0]]] if op == "declaration" else direct
                analyze.answer(op, q, scope, warm_load)
                for _ in range(reps):
                    t0 = time.perf_counter()
                    analyze.answer(op, q, scope, warm_load)
                    samples[op]["warm"].append((time.perf_counter() - t0) * 1000)
                t0 = time.perf_counter()
                analyze.answer(op, q, scope, cold_load)
                samples[op]["cold"].append((time.perf_counter() - t0) * 1000)
    out = {}
    for op, modes in samples.items():
        out[op] = {m: {"n": len(v), "p50_ms": analyze.pct(v, 0.5), "p95_ms": analyze.pct(v, 0.95),
                       "p99_ms": analyze.pct(v, 0.99), "max_ms": max(v) if v else None}
                   for m, v in modes.items()}
    out["_admission_scan_ms"] = {"n": len(admission), "p50_ms": analyze.pct(admission, 0.5),
                                 "p95_ms": analyze.pct(admission, 0.95),
                                 "max_ms": max(admission) if admission else None}
    return out


# ------------------------------------------------------------------ verdict

def verdict(result, ev, name):
    b = ev["budgets"]
    c = ev["candidates"][name]
    rows = [r for r in result["runs"] if r["status"] == "ok"]
    cand = [r["candidates"][name] for r in rows]
    if any("unmeasured" in x for x in cand):
        return {"unmeasured": next(x["unmeasured"] for x in cand if "unmeasured" in x)}
    failed_share = 1 - len(rows) / len(result["runs"])
    lat = dict(result["latency"]["exact"])
    if c["projection"]:
        lat.update({k: v for k, v in result["latency"]["projection"].items()
                    if not k.startswith("_")})
    conflicts = 0
    if c["projection"]:
        conflicts += len(result["projection"]["conflicts"]) + \
            len(result["mismatches"].get("projection", ()))
    if c["build_script_outputs"]:
        conflicts += len(result["build_scripts"]["conflicts"]) + \
            len(result["mismatches"].get("build-scripts", ()))
    conflicts += len(result["mismatches"].get("exact", ()))
    med = analyze.median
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
        "max_failed_run_share": (failed_share, "<=", b["max_failed_run_share"]),
        "required_answer_mismatches": (sum(x["answer_mismatches"] for x in cand) + conflicts,
                                       "<=", b["required_answer_mismatches"]),
    }
    out = {}
    for check, (value, op, threshold) in checks.items():
        passed = value is not None and (value >= threshold if op == ">=" else value <= threshold)
        out[check] = {"value": value, "op": op, "threshold": threshold, "pass": passed}
    return out


def run(corpus, v1_result, out_dir):
    ev = manifest.load_evaluation(manifest.EVALUATION_V2)
    result = analyze_v2(corpus, ev, v1_result)
    result["environment"] = dict(v1_result["environment"],
                                 evaluation=ev["revision"], status=ev["status"],
                                 config_sha256=hashlib.sha256(manifest.EVALUATION_V2.read_bytes())
                                 .hexdigest())
    result["toolchain"] = v1_result.get("toolchain")
    result["verdicts"] = {name: verdict(result, ev, name) for name in loo_candidates(ev)}
    (out_dir / "v2-summary.json").write_text(json.dumps(result, indent=1, sort_keys=True,
                                                        default=list))
    from . import report
    (out_dir / "v2-report.md").write_text(report.render_v2(result, ev))
    return result
