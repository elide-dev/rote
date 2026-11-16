"""Leave-one-project-out reuse simulation, correctness verdicts, and the report.

Inputs are the per-run fact summaries written by facts.py. Nothing here
re-extracts; everything measured is derived from recorded invocations and
facts, plus query latency measured against the on-disk fact store.

Accounting (CPU seconds unless stated):
  * private units (the consumer's own crates) are excluded from both sides;
  * W_base   = rustc units for dependencies and build scripts, plus dependency
               rustdoc units (declaration/prefix) or their link-to-definition
               replays (references);
  * W_reuse  = context establishment (every build script compile, its host
               build-dependencies, and build-script execution: their outputs
               are key inputs) + local fallback for uncovered units (their
               rustdoc work plus the rustc units in their extern closure);
  * build-script execution comes from Cargo's timing report (wall seconds).
"""

import hashlib
import json
import os
import platform
import random
import statistics
import subprocess
import sys
import time
from collections import Counter, defaultdict
from compression import zstd
from datetime import datetime, timezone

from . import facts as factsmod, manifest, paths

OPS = ("declaration", "prefix", "references")


# ------------------------------------------------------------------ loading

def load_runs(corpus):
    runs = []
    for project, config in corpus.runs():
        run_dir = paths.RUNS / project.id / config.id
        units_path = factsmod.FACTS / project.id / config.id / "units.json"
        run = json.loads((run_dir / "run.json").read_text()) if (run_dir / "run.json").is_file() \
            else None
        summary = json.loads(units_path.read_text()) if units_path.is_file() else None
        runs.append({"project": project.id, "config": config.id, "target": config.target,
                     "run": run, "summary": summary,
                     "build_script_wall_s": build_script_wall(run_dir)})
    return runs


def build_script_wall(run_dir):
    path = run_dir / "cargo-timing.html"
    if not path.is_file():
        return None
    text = path.read_text()
    start = text.index("UNIT_DATA = ") + len("UNIT_DATA = ")
    data = json.loads(text[start:text.index("];", start) + 1])
    return sum(u["duration"] for u in data if u["mode"] == "run-custom-build")


def redundant_by_part(good):
    """Per fact part, keys whose part digest equals another key's (same package)."""
    groups = defaultdict(lambda: defaultdict(set))
    for r in good:
        for u in r["summary"]["units"]:
            if not is_dep_doc(u) or not u.get("facts"):
                continue
            ident = f"{u['package'].get('name')}@{u['package'].get('version')}:{u['crate']}"
            for part, d in u["facts_part_digests"].items():
                groups[part][(ident, d)].add(u["key"])
    return {part: sum(len(ks) - 1 for ks in g.values()) for part, g in groups.items()}


def target_kind(target):
    head, _, rest = target.partition("|")
    if head == "toolchain":
        return "toolchain (exact for the pinned toolchain)"
    if head == "url":
        return "html_root_url link (version, not context)"
    if head.startswith("crate:"):
        return "non-extern crate (unkeyed)"
    if head.startswith("unproduced:"):
        return "unproduced artifact"
    if head == "other":
        return "unrecognized"
    return "exact local (src range)" if rest.startswith("src:") else "exact item"


def ok(run):
    return run["run"] is not None and run["run"]["rustdoc"]["exit"] == 0 and run["summary"]


def is_build_script(u):
    return u["tool"] == "rustc" and (u["crate"] or "").startswith("build_script_")


def is_dep_doc(u):
    return u["tool"] == "rustdoc" and u["package"].get("kind") in ("registry", "refused")


def load_facts(run, unit):
    path = factsmod.FACTS / run["project"] / run["config"] / unit["facts"]
    return json.loads(zstd.decompress(path.read_bytes()))


# ------------------------------------------------------------------ closure

class RunGraph:
    def __init__(self, run):
        self.units = run["summary"]["units"]
        self.by_key = {}
        for u in self.units:
            self.by_key.setdefault(u["key"], u)
        self.rustc_by_key = {u["key"]: u for u in self.units if u["tool"] == "rustc"}

    def rustc_closure(self, unit):
        """rustc units transitively needed to run `unit` (its extern closure)."""
        seen = set()
        stack = [k for k in unit["externs"] if k in self.rustc_by_key]
        while stack:
            key = stack.pop()
            if key in seen:
                continue
            seen.add(key)
            stack.extend(k for k in self.rustc_by_key[key]["externs"] if k in self.rustc_by_key)
        return seen

    def dependents_scope(self, defining_key):
        """Dependency doc units whose extern closure contains `defining_key`."""
        out = []
        for u in self.units:
            if not is_dep_doc(u):
                continue
            if u.get("self_key") == defining_key or defining_key in self.rustc_closure(u):
                out.append(u)
        return out


def cpu(units):
    return sum(u["cpu_s"] for u in units)


def work(run, graph, covered_keys):
    """Baseline and reuse work for one run under a given covered-key set."""
    units = graph.units
    deps = [u for u in units if is_dep_doc(u)]
    build_scripts = [u for u in units if is_build_script(u)]
    bs_wall = run["build_script_wall_s"] or 0.0
    # Baseline: every non-private rustc unit + dependency rustdoc units.
    nonprivate_rustc = [u for u in units if u["tool"] == "rustc"
                        and u["package"].get("kind") != "private"]
    base_rustc = cpu(nonprivate_rustc) + bs_wall
    base = {"declaration": base_rustc + cpu(deps),
            "references": base_rustc + sum(u.get("refs_cpu_s") or 0 for u in deps)}
    # Context establishment: build scripts, their build-deps, and their runs.
    ctx_keys = set()
    for bs in build_scripts:
        ctx_keys.add(bs["key"])
        ctx_keys |= graph.rustc_closure(bs)
    ctx = sum(graph.rustc_by_key[k]["cpu_s"] for k in ctx_keys if k in graph.rustc_by_key) \
        + bs_wall
    uncovered = [u for u in deps if u["key"] not in covered_keys]
    fb_keys = set()
    for u in uncovered:
        fb_keys |= graph.rustc_closure(u)
    fb_rustc = sum(graph.rustc_by_key[k]["cpu_s"] for k in fb_keys - ctx_keys)
    reuse = {"declaration": ctx + fb_rustc + cpu(uncovered),
             "references": ctx + fb_rustc + sum(u.get("refs_cpu_s") or 0 for u in uncovered)}
    out = {}
    for op in ("declaration", "references"):
        out[op] = {"base_cpu_s": base[op], "reuse_cpu_s": reuse[op],
                   "avoided_cpu_s": base[op] - reuse[op],
                   "avoided_share": (base[op] - reuse[op]) / base[op] if base[op] else 0.0}
    out["context_establishment_cpu_s"] = ctx
    out["context_establishment_share"] = ctx / base["declaration"] if base["declaration"] else 0
    out["build_script_run_wall_s"] = bs_wall
    out["fallback_units"] = len(uncovered)
    return out


# ------------------------------------------------------------------ queries

def sample_queries(run, graph, cfg, rng, unit_facts):
    deps = [u for u in graph.units if is_dep_doc(u) and u.get("facts")]
    decl_pool = [(u["key"], name) for u in deps for name in sorted(unit_facts[u["key"]]
                                                                   ["declarations"])]
    names = sorted({e["path"].rsplit("::", 1)[-1] for u in deps
                    for e in unit_facts[u["key"]]["exports"].values()})
    targets = sorted({o["target"] for u in deps for o in (unit_facts[u["key"]]["references"]
                                                          or ()) if not
                      o["target"].startswith(("toolchain|", "other|"))})
    q = {"declaration": [], "prefix": [], "references": []}
    if decl_pool:
        q["declaration"] = rng.sample(decl_pool, min(cfg["declaration_per_run"], len(decl_pool)))
    if names:
        for _ in range(cfg["prefix_per_run"]):
            name = rng.choice(names)
            length = rng.randint(cfg["prefix_min_len"], cfg["prefix_max_len"])
            q["prefix"].append(name[:length])
    if targets:
        q["references"] = rng.sample(targets, min(cfg["references_per_run"], len(targets)))
    return q


def direct_dep_docs(graph):
    """Dependency doc units the consumer can name: externs of its private crates."""
    private_externs = set()
    for u in graph.units:
        if u["package"].get("kind") == "private" and u["tool"] == "rustdoc":
            private_externs |= set(u["externs"])
    return [u for u in graph.units if is_dep_doc(u) and u.get("self_key") in private_externs]


def refused(missing):
    """An incomplete answer: some scope unit has no facts for the operation."""
    return {"refused": "facts not produced", "units": sorted(missing)}


def is_refused(ans):
    return isinstance(ans, dict) and "refused" in ans


def answer(op, query, scope_units, facts_of):
    """Answer one query over `scope_units`; a refusal when facts are missing.

    A unit whose references were never produced (`references` is None) makes a
    references answer incomplete. It is refused, never answered as empty.
    """
    if op == "declaration":
        key, name = query
        facts = facts_of(key)
        if facts is None:
            return refused([key])
        return facts["declarations"].get(name)
    if op == "prefix":
        hits = []
        missing = []
        for u in scope_units:
            facts = facts_of(u["key"])
            if facts is None:
                missing.append(u["crate"])
                continue
            for e in facts["exports"].values():
                if e["path"].rsplit("::", 1)[-1].startswith(query):
                    hits.append((u["crate"], e["path"], e["kind"]))
        return refused(missing) if missing else sorted(hits)
    hits = []
    missing = []
    for u in scope_units:
        facts = facts_of(u["key"])
        if facts is None or facts.get("references") is None:
            missing.append(u["crate"])
            continue
        for o in facts["references"]:
            if o["target"] == query:
                hits.append((u["crate"], o["file"], o["line"], o["col"], o["len"]))
    return refused(missing) if missing else sorted(hits)


def pct(values, q):
    if not values:
        return None
    values = sorted(values)
    idx = min(len(values) - 1, max(0, round(q * (len(values) - 1))))
    return values[idx]


# ------------------------------------------------------------------ main analysis

def analyze(corpus, evaluation):
    runs = load_runs(corpus)
    good = [r for r in runs if ok(r)]
    graphs = {(r["project"], r["config"]): RunGraph(r) for r in good}

    # Global key soundness: equal keys must yield identical facts.
    by_key = defaultdict(list)
    for r in good:
        for u in r["summary"]["units"]:
            if u["tool"] == "rustdoc" and u.get("facts"):
                by_key[u["key"]].append((r["project"], r["config"], u))
    conflicts = []
    for key, entries in by_key.items():
        parts = defaultdict(set)
        for _, _, u in entries:
            for part, d in u["facts_part_digests"].items():
                parts[part].add(d)
        bad = [p for p, ds in parts.items() if len(ds) > 1]
        if bad:
            conflicts.append({"key": key, "crate": entries[0][2]["crate"], "parts": bad,
                              "runs": [f"{p}/{c}" for p, c, _ in entries]})

    # Fragmentation: distinct keys and distinct fact digests per package/crate.
    variants = defaultdict(lambda: {"keys": set(), "digests": set(), "runs": set(),
                                    "field_diffs": Counter(), "keys_by_digest": defaultdict(set)})
    materials = defaultdict(dict)
    for r in good:
        for u in r["summary"]["units"]:
            if not is_dep_doc(u) or not u.get("facts"):
                continue
            pkg = u["package"]
            ident = f"{pkg.get('name')}@{pkg.get('version')}:{u['crate']}"
            v = variants[ident]
            v["keys"].add(u["key"])
            v["digests"].add(u["facts_digest"])
            v["keys_by_digest"][u["facts_digest"]].add(u["key"])
            v["runs"].add(f"{r['project']}/{r['config']}")
            materials[ident][u["key"]] = (u["material"], tuple(sorted(u["externs"])))
    for ident, mats in materials.items():
        items = list(mats.values())
        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                (ma, ea), (mb, eb) = items[i], items[j]
                diff = [k for k in ma if ma.get(k) != mb.get(k)]
                if ea != eb:
                    diff.append("externs")
                variants[ident]["field_diffs"][",".join(sorted(diff)) or "none"] += 1
    frag = {
        "package_crates": len(variants),
        "multi_key": sum(1 for v in variants.values() if len(v["keys"]) > 1),
        "keys": sum(len(v["keys"]) for v in variants.values()),
        "distinct_fact_sets": sum(len(v["digests"]) for v in variants.values()),
        # Keys whose facts were byte-identical to another key's facts for the
        # same package: the context distinction did not matter to these facts.
        "redundant_keys": sum(len(ks) - 1 for v in variants.values()
                              for ks in v["keys_by_digest"].values()),
        "redundant_keys_by_part": redundant_by_part(good),
        "keys_per_package_crate_max": max((len(v["keys"]) for v in variants.values()), default=0),
        "field_diffs": dict(sum((v["field_diffs"] for v in variants.values()), Counter())
                            .most_common()),
    }

    # Unit facts cache (also the "store").
    unit_facts = {}
    unit_source = {}
    for r in good:
        for u in r["summary"]["units"]:
            if u["tool"] == "rustdoc" and u.get("facts") and u["key"] not in unit_facts:
                unit_facts[u["key"]] = load_facts(r, u)
                unit_source[u["key"]] = (r, u)

    target_kinds = Counter()
    for key, u_facts in unit_facts.items():
        for o in u_facts["references"] or ():
            target_kinds[target_kind(o["target"])] += 1

    qcfg = evaluation["queries"]
    per_run = []
    mismatches = []
    for r in runs:
        rid = f"{r['project']}/{r['config']}"
        if not ok(r):
            per_run.append({"run": rid, "status": "failed",
                            "exit": r["run"]["rustdoc"]["exit"] if r["run"] else None})
            continue
        graph = graphs[(r["project"], r["config"])]
        # Leave-one-project-out store: facts digests produced by other projects.
        store = {}
        for other in good:
            if other["project"] == r["project"]:
                continue
            for u in other["summary"]["units"]:
                if u["tool"] == "rustdoc" and u.get("facts") and is_dep_doc(u):
                    store.setdefault(u["key"], (other, u))
        deps = [u for u in graph.units if is_dep_doc(u)]
        admitted = [u for u in deps if u["package"].get("kind") == "registry"]
        covered = [u for u in admitted if u["key"] in store and u.get("facts")]
        covered_keys = {u["key"] for u in covered}
        # Correctness of reused facts against this run's own extraction.
        for u in covered:
            src_run, src_unit = store[u["key"]]
            if src_unit["facts_digest"] != u["facts_digest"]:
                mismatches.append({"run": rid, "crate": u["crate"], "key": u["key"],
                                   "store_from": f"{src_run['project']}/{src_run['config']}",
                                   "parts": [p for p in u["facts_part_digests"]
                                             if u["facts_part_digests"][p] !=
                                             src_unit["facts_part_digests"].get(p)]})
        store_cache = {}

        def store_facts(key):
            # Facts exactly as the other project produced them, never this run's.
            if key not in store_cache:
                src_run, src_unit = store[key]
                store_cache[key] = load_facts(src_run, src_unit)
            return store_cache[key]

        rng = random.Random(f"{qcfg['seed']}:{rid}")
        local_facts = {}
        for u in graph.units:
            if u["tool"] == "rustdoc" and u.get("facts"):
                local_facts[u["key"]] = load_facts(r, u)
        queries = sample_queries(r, graph, qcfg, rng, local_facts)
        direct = direct_dep_docs(graph)
        op_cov = {}
        answer_mismatch = 0
        refusals = Counter()
        partial_scope_fraction = {}
        for op in OPS:
            full = 0
            fractions = []
            for q in queries[op]:
                if op == "declaration":
                    scope = [graph.by_key[q[0]]]
                elif op == "prefix":
                    scope = direct
                else:
                    scope = graph.dependents_scope(q.split("|", 1)[0])
                if not scope:
                    fractions.append(1.0)
                    full += 1
                    continue
                cov = [u for u in scope if u["key"] in covered_keys]
                fractions.append(len(cov) / len(scope))
                if len(cov) == len(scope):
                    expected = answer(op, q, scope, local_facts.get)
                    got = answer(op, q, scope, store_facts)
                    if expected != got:
                        answer_mismatch += 1
                    if is_refused(got):
                        refusals[op] += 1  # incomplete: not an answer without fallback
                    else:
                        full += 1
            n = len(queries[op])
            op_cov[op] = full / n if n else None
            partial_scope_fraction[op] = statistics.fmean(fractions) if fractions else None
        w = work(r, graph, covered_keys)
        fetched = sum(store[u["key"]][1]["facts_zst_bytes"] for u in covered)
        per_run.append({
            "run": rid, "status": "ok", "target": r["target"],
            "dependency_doc_units": len(deps), "admitted": len(admitted),
            "refused": len(deps) - len(admitted), "covered": len(covered),
            "unit_coverage": len(covered) / len(deps) if deps else None,
            "direct_dependency_units": len(direct),
            "query_counts": {op: len(queries[op]) for op in OPS},
            "query_coverage": op_cov, "mean_scope_coverage": partial_scope_fraction,
            "answer_mismatches": answer_mismatch, "work": w,
            "refused_answers": {op: refusals[op] for op in OPS},
            "fetched_facts_bytes": fetched,
            "baseline_cargo_wall_s": r["run"]["rustdoc"]["wall_s"],
            "env_dep_findings": len(r["summary"]["env_dep_findings"]),
            "_queries": queries, "_scope_direct": [u["key"] for u in direct],
        })
    latency = measure_latency(good, graphs, per_run, unit_source, evaluation)
    for row in per_run:
        row.pop("_queries", None)
        row.pop("_scope_direct", None)
    return {"runs": per_run, "conflicts": conflicts, "mismatches": mismatches,
            "fragmentation": frag, "latency": latency,
            "reference_targets": dict(target_kinds.most_common()),
            "variants": {k: {"keys": len(v["keys"]), "fact_sets": len(v["digests"]),
                             "runs": len(v["runs"])} for k, v in sorted(variants.items())}}


def measure_latency(good, graphs, per_run, unit_source, evaluation):
    """Warm: facts already decoded in memory. Cold: decompress+parse per query."""
    reps = evaluation["simulation"]["repetitions"]
    by_run = {row["run"]: row for row in per_run if row["status"] == "ok"}
    samples = {op: {"warm": [], "cold": []} for op in OPS}
    for r in good:
        rid = f"{r['project']}/{r['config']}"
        row = by_run[rid]
        graph = graphs[(r["project"], r["config"])]
        direct = [graph.by_key[k] for k in row["_scope_direct"]]
        paths_of = {}
        for u in graph.units:
            if u["tool"] == "rustdoc" and u.get("facts"):
                src_r, src_u = unit_source[u["key"]]
                paths_of[u["key"]] = (factsmod.FACTS / src_r["project"] / src_r["config"] /
                                      src_u["facts"])
        warm_cache = {}

        def cold_load(key):
            return json.loads(zstd.decompress(paths_of[key].read_bytes()))

        def warm_load(key):
            if key not in warm_cache:
                warm_cache[key] = cold_load(key)
            return warm_cache[key]

        for op in OPS:
            for q in row["_queries"][op][:50]:
                if op == "declaration":
                    scope = [graph.by_key[q[0]]]
                elif op == "prefix":
                    scope = direct
                else:
                    scope = graph.dependents_scope(q.split("|", 1)[0])
                answer(op, q, scope, warm_load)  # populate
                for _ in range(reps):
                    t0 = time.perf_counter()
                    answer(op, q, scope, warm_load)
                    samples[op]["warm"].append((time.perf_counter() - t0) * 1000)
                t0 = time.perf_counter()
                answer(op, q, scope, cold_load)
                samples[op]["cold"].append((time.perf_counter() - t0) * 1000)
    out = {}
    for op in OPS:
        out[op] = {}
        for mode in ("warm", "cold"):
            values = samples[op][mode]
            out[op][mode] = {"n": len(values), "p50_ms": pct(values, 0.5),
                             "p95_ms": pct(values, 0.95), "p99_ms": pct(values, 0.99),
                             "max_ms": max(values) if values else None}
    return out


# ------------------------------------------------------------------ verdict and report

def median(values):
    values = [v for v in values if v is not None]
    return statistics.median(values) if values else None


def verdict(result, evaluation):
    b = evaluation["budgets"]
    ok_runs = [r for r in result["runs"] if r["status"] == "ok"]
    failed_share = 1 - len(ok_runs) / len(result["runs"])
    checks = {
        "min_unit_coverage": (median(r["unit_coverage"] for r in ok_runs), ">=",
                              b["min_unit_coverage"]),
        "min_query_coverage_declaration": (median(r["query_coverage"]["declaration"]
                                                  for r in ok_runs), ">=",
                                           b["min_query_coverage_declaration"]),
        "min_query_coverage_prefix": (median(r["query_coverage"]["prefix"] for r in ok_runs),
                                      ">=", b["min_query_coverage_prefix"]),
        "min_query_coverage_references": (median(r["query_coverage"]["references"]
                                                 for r in ok_runs), ">=",
                                          b["min_query_coverage_references"]),
        "min_avoided_extraction_share": (median(r["work"]["declaration"]["avoided_share"]
                                                for r in ok_runs), ">=",
                                         b["min_avoided_extraction_share"]),
        "max_context_establishment_share": (median(r["work"]["context_establishment_share"]
                                                   for r in ok_runs), "<=",
                                            b["max_context_establishment_share"]),
        "max_warm_query_p95_ms": (max(result["latency"][op]["warm"]["p95_ms"] or 0
                                      for op in OPS), "<=", b["max_warm_query_p95_ms"]),
        "max_cold_query_p95_ms": (max(result["latency"][op]["cold"]["p95_ms"] or 0
                                      for op in OPS), "<=", b["max_cold_query_p95_ms"]),
        "max_fetched_bytes_per_run_mib": (max((r["fetched_facts_bytes"] for r in ok_runs),
                                              default=0) / 2**20, "<=",
                                          b["max_fetched_bytes_per_run_mib"]),
        "max_failed_run_share": (failed_share, "<=", b["max_failed_run_share"]),
        "required_answer_mismatches": (len(result["mismatches"]) +
                                       sum(r["answer_mismatches"] for r in ok_runs), "<=",
                                       b["required_answer_mismatches"]),
    }
    out = {}
    for name, (value, op, threshold) in checks.items():
        passed = value is not None and (value >= threshold if op == ">=" else value <= threshold)
        out[name] = {"value": value, "op": op, "threshold": threshold, "pass": passed}
    return out


def environment(evaluation):
    def run(cmd):
        try:
            return subprocess.run(cmd, capture_output=True, text=True, cwd=paths.HERE).stdout.strip()
        except OSError:
            return None
    return {
        "commit": run(["git", "rev-parse", "HEAD"]),
        "dirty": bool(run(["git", "status", "--porcelain", "--", "."])),
        "os": platform.platform(), "machine": platform.machine(),
        "cpu": run(["sysctl", "-n", "machdep.cpu.brand_string"]),
        "cpu_count": os.cpu_count(),
        "memory_bytes": run(["sysctl", "-n", "hw.memsize"]),
        "python": sys.version.split()[0],
        "evaluation": evaluation["revision"], "status": evaluation["status"],
        "config_sha256": hashlib.sha256((paths.CONFIG / "evaluation-v1.toml").read_bytes())
        .hexdigest(),
        "corpus_sha256": hashlib.sha256((paths.CORPUS / "projects-v1.toml").read_bytes())
        .hexdigest(),
    }


def main():
    evaluation = manifest.load_evaluation()
    corpus = manifest.load_corpus()
    result = analyze(corpus, evaluation)
    result["environment"] = environment(evaluation)
    result["toolchain"] = next((r["run"]["toolchain"] for r in load_runs(corpus) if r["run"]),
                               None)
    result["verdict"] = verdict(result, evaluation)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = paths.RESULTS / f"{stamp}-{(result['environment']['commit'] or 'nogit')[:8]}"
    out.mkdir(parents=True)
    (out / "summary.json").write_text(json.dumps(result, indent=1, sort_keys=True, default=list))
    from . import report
    (out / "report.md").write_text(report.render(result, evaluation))
    print(f"analysis written to {out.relative_to(paths.HERE)}")
    print((out / "report.md").read_text())
    # evaluation-v2 candidates, from the same extraction and store.
    from . import v2
    v2_result = v2.run(corpus, result, out)
    print((out / "v2-report.md").read_text())
    # evaluation-v2 producer-backfill store (primary model), same queries.
    from . import backfill
    backfill.run(corpus, result, v2_result, out)
    print((out / "backfill-report.md").read_text())
