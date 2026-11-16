"""Leave-one-project-out reuse simulation, correctness verdicts and report (npm).

Same simulation, checks, query draw and verdict as rote00/analyze.py, which
this module imports read-only (`answer`, `is_refused`, `pct`, `median`,
`verdict`). Only the work model differs, because the local baseline is one
TypeScript program per configuration instead of one rustc/rustdoc invocation
per crate:

  * W_base  = program creation (parse + resolution) + bind of every file +
              checker initialization + fact extraction of every dependency
              unit (declarations/exports for declaration and prefix,
              references for references);
  * W_reuse = context establishment (the planner's resolution walk + key
              computation, both measured) + local fallback for uncovered
              units: parse + bind of every file in their closure (their
              files, their transitive externs, every global-environment unit
              and its externs, and the lib files), the program's resolution
              overhead in proportion to that parse work, checker
              initialization, and their fact extraction.
  * Installing packages (download + unpack) is needed on both sides and is
    reported, not charged.

CPU seconds come from process.cpuUsage() inside the extractor. The checker is
lazy: work it does for one unit's extraction is cached for later units, so
per-unit extraction CPU depends on order (units are extracted in install-path
order). Run-level totals are not affected.
"""

import hashlib
import json
import platform
import random
import statistics
import subprocess
import sys
import time
import os
from collections import Counter, defaultdict
from compression import zstd
from datetime import datetime, timezone

from rote00 import analyze as rote

from . import keys, manifest, paths

OPS = rote.OPS


# ------------------------------------------------------------------ loading

def load_runs(corpus):
    runs = []
    for project, config in corpus.runs():
        run_path = paths.RUNS / project.id / config.id / "run.json"
        units_path = paths.FACTS / project.id / config.id / "units.json"
        run = json.loads(run_path.read_text()) if run_path.is_file() else None
        summary = json.loads(units_path.read_text()) if units_path.is_file() else None
        runs.append({"project": project.id, "config": config.id,
                     "target": summary["target"] if summary else None,
                     "run": run, "summary": summary})
    return runs


def ok(run):
    return run["run"] is not None and run["run"]["exit"] == 0 and run["summary"] is not None


def is_dep_doc(u):
    return u["tool"] == "tsdoc" and u["package"].get("kind") in ("registry", "refused")


def load_facts(run, unit):
    path = paths.FACTS / run["project"] / run["config"] / unit["facts"]
    return json.loads(zstd.decompress(path.read_bytes()))


# ------------------------------------------------------------------ closure

class RunGraph:
    def __init__(self, run):
        s = run["summary"]
        self.summary = s
        self.units = s["units"]
        self.by_key = {}
        for u in self.units:
            if u["tool"] == "tsdoc" and u["key"] is not None:
                self.by_key.setdefault(u["key"], u)
        self.tsc = {u["key"]: u for u in self.units if u["tool"] == "tsc"}
        self.deps = [u for u in self.units if is_dep_doc(u)]
        env_units = [u["key"] for u in self.units if u["tool"] == "tsc" and u.get("ambient")]
        self.env = frozenset(self._close(env_units))
        self.memo = {}
        self.scopes = {}
        prog = s["program"]
        self.parse_total = prog["parse_cpu_s"]
        self.overhead = max(0.0, prog["create_cpu_s"] - prog["parse_cpu_s"])
        self.checker_init = prog["checker_init_cpu_s"]
        self.lib = s["lib_cpu_s"]

    def _close(self, start):
        seen, stack = set(), list(start)
        while stack:
            k = stack.pop()
            if k in seen or k not in self.tsc:
                continue
            seen.add(k)
            stack.extend(self.tsc[k]["externs"])
        return seen

    def closure(self, unit):
        """tsc keys whose files a local program for `unit` must load."""
        if unit["key"] is None:
            return frozenset()
        if unit["key"] not in self.memo:
            self.memo[unit["key"]] = frozenset(self._close([unit["key"]])) | self.env
        return self.memo[unit["key"]]

    def dependents_scope(self, defining_key):
        if defining_key not in self.scopes:
            self.scopes[defining_key] = [u for u in self.deps if u.get("facts") and (
                u["key"] == defining_key or defining_key in self.closure(u))]
        return self.scopes[defining_key]

    def cost(self, units, op):
        """Local CPU to extract `units`' facts for `op` in a fresh program."""
        units = [u for u in units if u.get("facts")]
        if not units:
            return 0.0
        files = set()
        for u in units:
            files |= self.closure(u)
        parse = sum(self.tsc[k]["parse_cpu_s"] for k in files)
        bind = sum(self.tsc[k]["bind_cpu_s"] for k in files)
        share = parse / self.parse_total if self.parse_total else 0.0
        doc = sum((u.get("refs_cpu_s") or 0.0) if op == "references" else u["cpu_s"]
                  for u in units)
        return parse + bind + self.lib + self.overhead * share + self.checker_init + doc


def baseline(graph, op):
    prog = graph.summary["program"]
    docs = sum((u.get("refs_cpu_s") or 0.0) if op == "references" else u["cpu_s"]
               for u in graph.deps if u.get("facts"))
    return prog["create_cpu_s"] + prog["bind_cpu_s"] + prog["checker_init_cpu_s"] + docs


def key_computation_cpu(project, config):
    """CPU seconds to recompute this configuration's keys from the extractor's graph."""
    ex = json.loads((paths.RUNS / project / config / "extract.json").read_text())
    install = json.loads((paths.PROJECTS / project / "install.json").read_text())
    t0 = time.process_time()
    packages = {r["path"]: r for r in install["packages"]}
    options = keys.semantic_options(ex["resolved_options"], str(paths.PROJECTS / project))
    units = {u["unit"]: {"externs": u["externs"], "ambient": u["ambient"]} for u in ex["units"]}
    keys.compute(units, packages, ex["typescript"], options, ex["lib_files"])
    return time.process_time() - t0


def work(graph, covered_keys, ctx):
    out = {}
    uncovered = [u for u in graph.deps if u.get("facts") and u["key"] not in covered_keys]
    for op in ("declaration", "references"):
        base = baseline(graph, op)
        reuse = ctx["total"] + graph.cost(uncovered, op)
        out[op] = {"base_cpu_s": base, "reuse_cpu_s": reuse, "avoided_cpu_s": base - reuse,
                   "avoided_share": (base - reuse) / base if base else 0.0}
    base = out["declaration"]["base_cpu_s"]
    out["context_establishment_cpu_s"] = ctx["total"]
    out["context_establishment_share"] = ctx["total"] / base if base else 0.0
    out["context_components"] = {k: v for k, v in ctx.items() if k != "total"}
    out["fallback_units"] = len(uncovered)
    return out


# ------------------------------------------------------------------ queries

def sample_queries(graph, cfg, rng, unit_facts):
    """rote00.analyze.sample_queries, with npm units (identical draw logic)."""
    deps = [u for u in graph.deps if u.get("facts")]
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
    """Typed units the consumer can name from its own files (its direct deps or their @types)."""
    return [u for u in graph.deps if u.get("direct") and u.get("facts")]


def scope_of(op, q, graph, direct):
    if op == "declaration":
        return [graph.by_key[q[0]]]
    if op == "prefix":
        return direct
    return graph.dependents_scope(q.split("|", 1)[0])


# ------------------------------------------------------------------ answering

_REF_INDEX = {}


def _ref_view(facts, target):
    """`facts` with references pre-filtered to `target` (same answer, indexed)."""
    if facts is None or facts.get("references") is None:
        return facts
    idx = _REF_INDEX.get(id(facts))
    if idx is None or idx[0] is not facts:
        by = defaultdict(list)
        for o in facts["references"]:
            by[o["target"]].append(o)
        idx = (facts, by)
        _REF_INDEX[id(facts)] = idx
    return {"references": idx[1].get(target, [])}


def answer(op, q, scope, facts_of):
    """rote00.analyze.answer; references queries read a per-target index of each unit."""
    if op != "references":
        return rote.answer(op, q, scope, facts_of)
    return rote.answer(op, q, scope, lambda k: _ref_view(facts_of(k), q))


# ------------------------------------------------------------------ analysis

def fragmentation(good):
    variants = defaultdict(lambda: {"keys": set(), "skeys": set(), "digests": set(),
                                    "runs": set(), "projects": set(),
                                    "keys_by_digest": defaultdict(set)})
    materials = defaultdict(dict)
    by_part = defaultdict(lambda: defaultdict(set))
    for r in good:
        for u in r["summary"]["units"]:
            if not is_dep_doc(u) or not u.get("facts"):
                continue
            ident = f"{u['package']['name']}@{u['package']['version']}"
            v = variants[ident]
            v["keys"].add(u["key"])
            v["skeys"].add(u["skey"])
            v["digests"].add(u["facts_digest"])
            v["keys_by_digest"][u["facts_digest"]].add(u["key"])
            v["runs"].add(f"{r['project']}/{r['config']}")
            v["projects"].add(r["project"])
            materials[ident][u["key"]] = u["material"]
            for part, d in u["facts_part_digests"].items():
                by_part[part][(ident, d)].add(u["key"])
    diffs = Counter()
    for ident, mats in materials.items():
        items = list(mats.values())
        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                a, b = items[i], items[j]
                diffs[",".join(sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k)))
                      or "none"] += 1
    return {
        "package_identities": len(variants),
        "multi_project_identities": sum(1 for v in variants.values() if len(v["projects"]) > 1),
        "multi_key": sum(1 for v in variants.values() if len(v["keys"]) > 1),
        "keys": sum(len(v["keys"]) for v in variants.values()),
        "structural_keys": sum(len(v["skeys"]) for v in variants.values()),
        "distinct_fact_sets": sum(len(v["digests"]) for v in variants.values()),
        "redundant_keys": sum(len(ks) - 1 for v in variants.values()
                              for ks in v["keys_by_digest"].values()),
        "redundant_keys_by_part": {p: sum(len(ks) - 1 for ks in g.values())
                                   for p, g in by_part.items()},
        "keys_per_identity_max": max((len(v["keys"]) for v in variants.values()), default=0),
        "field_diffs": dict(diffs.most_common()),
    }


def findings(good):
    out = Counter()
    contributors = Counter()
    env_types_node = defaultdict(set)
    for r in good:
        s = r["summary"]
        for u in s["units"]:
            if u["tool"] == "tsc":
                if u.get("ambient"):
                    contributors[f"{u['crate']}@{u['package']['version']}"] += 1
                    for reason in u["ambient"]:
                        out[f"env contributor reason: {reason}"] += 1
                    if u["crate"] == "@types/node":
                        env_types_node[u["package"]["version"]].add(r["project"])
                if u.get("component_size", 1) > 1:
                    out["units in dependency cycles"] += 1
                continue
            if u.get("facts_error") == "untyped":
                out["untyped direct dependencies (refused)"] += 1
                continue
            if not u.get("facts"):
                continue
            out["dependency units"] += 1
            if u["package"]["admission"] == "bundled":
                out["bundled units (refused: no own integrity)"] += 1
            out["deep-import-only files (excluded from facts)"] += u.get("deep_import_only_files", 0)
            out["exports subpath patterns not enumerated"] += \
                u.get("entry_patterns_not_enumerated", 0)
            out["untyped imports inside typed units"] += len(u.get("untyped_imports") or ())
            out["unresolved exports"] += u["counts"]["unresolved_exports"]
            if not u.get("planned", True):
                out["units the planner missed"] += 1
    return {"counts": dict(sorted(out.items())), "env_contributors": dict(contributors.most_common()),
            "types_node_versions": {v: sorted(p) for v, p in sorted(env_types_node.items())}}


def reference_target_kinds(unit_facts):
    kinds = Counter()
    for f in unit_facts.values():
        for o in f["references"] or ():
            t = o["target"]
            head, _, rest = t.partition("|")
            if head == "toolchain":
                kinds["toolchain (lib files of the pinned compiler)"] += 1
            elif head == "other":
                kinds["unresolved name"] += 1
            elif " & " in t:
                kinds["merged declarations (several sites)"] += 1
            elif rest.startswith("src:"):
                kinds["exact local (src range)"] += 1
            else:
                kinds["exact declaration"] += 1
    return dict(kinds.most_common())


def analyze(corpus, evaluation):
    runs = load_runs(corpus)
    good = [r for r in runs if ok(r)]
    graphs = {(r["project"], r["config"]): RunGraph(r) for r in good}

    by_key = defaultdict(list)
    for r in good:
        for u in r["summary"]["units"]:
            if u["tool"] == "tsdoc" and u.get("facts"):
                by_key[u["key"]].append((r["project"], r["config"], u))
    conflicts = []
    for key, entries in by_key.items():
        parts = defaultdict(set)
        for _, _, u in entries:
            for part, d in u["facts_part_digests"].items():
                parts[part].add(d)
        bad = [p for p, ds in parts.items() if len(ds) > 1]
        if bad:
            conflicts.append({"key": key, "package": entries[0][2]["crate"], "parts": bad,
                              "runs": [f"{p}/{c}" for p, c, _ in entries]})

    unit_facts, unit_source = {}, {}
    for r in good:
        for u in r["summary"]["units"]:
            if u["tool"] == "tsdoc" and u.get("facts") and u["key"] not in unit_facts:
                unit_facts[u["key"]] = load_facts(r, u)
                unit_source[u["key"]] = (r, u)

    qcfg = evaluation["queries"]
    per_run, mismatches = [], []
    for r in runs:
        rid = f"{r['project']}/{r['config']}"
        _REF_INDEX.clear()
        if not ok(r):
            per_run.append({"run": rid, "status": "failed",
                            "exit": r["run"]["exit"] if r["run"] else None})
            continue
        graph = graphs[(r["project"], r["config"])]
        store = {}
        for other in good:
            if other["project"] == r["project"]:
                continue
            for u in other["summary"]["units"]:
                if is_dep_doc(u) and u.get("facts"):
                    store.setdefault(u["key"], (other, u))
        deps = graph.deps
        admitted = [u for u in deps if u["package"].get("kind") == "registry"]
        covered = [u for u in admitted if u.get("facts") and u["key"] in store]
        covered_keys = {u["key"] for u in covered}
        for u in covered:
            src_run, src_unit = store[u["key"]]
            if src_unit["facts_digest"] != u["facts_digest"]:
                mismatches.append({"run": rid, "package": u["crate"], "key": u["key"],
                                   "store_from": f"{src_run['project']}/{src_run['config']}"})
        store_cache = {}

        def store_facts(key, store=store, cache=store_cache):
            if key not in cache:
                src_run, src_unit = store[key]
                cache[key] = load_facts(src_run, src_unit)
            return cache[key]

        rng = random.Random(f"{qcfg['seed']}:{rid}")
        local_facts = {u["key"]: load_facts(r, u) for u in deps if u.get("facts")}
        queries = sample_queries(graph, qcfg, rng, local_facts)
        direct = direct_dep_docs(graph)
        op_cov, mean_scope, refusals, answer_mismatch = {}, {}, Counter(), 0
        for op in OPS:
            full, fractions = 0, []
            for q in queries[op]:
                scope = scope_of(op, q, graph, direct)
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
                    if rote.is_refused(got):
                        refusals[op] += 1
                    else:
                        full += 1
            n = len(queries[op])
            op_cov[op] = full / n if n else None
            mean_scope[op] = statistics.fmean(fractions) if fractions else None
        key_cpu = key_computation_cpu(r["project"], r["config"])
        plan_cpu = r["summary"]["plan"]["cpu_s"]
        ctx = {"planning_cpu_s": plan_cpu, "key_computation_cpu_s": key_cpu,
               "total": plan_cpu + key_cpu}
        w = work(graph, covered_keys, ctx)
        fetched = sum(store[u["key"]][1]["facts_zst_bytes"] for u in covered)
        untyped = [u for u in deps if u.get("facts_error") == "untyped"]
        per_run.append({
            "run": rid, "status": "ok", "target": r["target"],
            "dependency_doc_units": len(deps), "admitted": len(admitted),
            "refused": len(deps) - len(admitted), "untyped_direct": len(untyped),
            "covered": len(covered),
            "unit_coverage": len(covered) / len(deps) if deps else None,
            "direct_dependency_units": len(direct),
            "env_contributors": sum(1 for u in graph.units if u["tool"] == "tsc"
                                    and u.get("ambient")),
            "query_counts": {op: len(queries[op]) for op in OPS},
            "query_coverage": op_cov, "mean_scope_coverage": mean_scope,
            "answer_mismatches": answer_mismatch, "work": w,
            "refused_answers": {op: refusals[op] for op in OPS},
            "fetched_facts_bytes": fetched,
            "baseline_wall_s": r["run"]["wall_s"],
            "install": r["summary"]["install"],
            "env_dep_findings": 0,
            "_queries": queries, "_direct": [u["key"] for u in direct],
        })
    latency = measure_latency(good, graphs, per_run, unit_source, evaluation)
    result = {"runs": per_run, "conflicts": conflicts, "mismatches": mismatches,
              "fragmentation": fragmentation(good), "latency": latency,
              "findings": findings(good),
              "reference_targets": reference_target_kinds(unit_facts)}
    return result, good, graphs


def measure_latency(good, graphs, per_run, unit_source, evaluation):
    """rote00's method: warm = decoded in memory; cold = decompress + parse per query."""
    reps = evaluation["simulation"]["repetitions"]
    by_run = {row["run"]: row for row in per_run if row["status"] == "ok"}
    samples = {op: {"warm": [], "cold": []} for op in OPS}
    for r in good:
        row = by_run[f"{r['project']}/{r['config']}"]
        graph = graphs[(r["project"], r["config"])]
        direct = [graph.by_key[k] for k in row["_direct"]]
        path_of = {}
        for u in graph.deps:
            if u.get("facts"):
                src_r, src_u = unit_source[u["key"]]
                path_of[u["key"]] = (paths.FACTS / src_r["project"] / src_r["config"] /
                                     src_u["facts"])
        warm = {}

        def cold_load(key):
            return json.loads(zstd.decompress(path_of[key].read_bytes()))

        def warm_load(key):
            if key not in warm:
                warm[key] = cold_load(key)
            return warm[key]

        for op in OPS:
            for q in row["_queries"][op][:50]:
                scope = scope_of(op, q, graph, direct)
                answer(op, q, scope, warm_load)
                for _ in range(reps):
                    t0 = time.perf_counter()
                    answer(op, q, scope, warm_load)
                    samples[op]["warm"].append((time.perf_counter() - t0) * 1000)
                t0 = time.perf_counter()
                rote.answer(op, q, scope, cold_load)
                samples[op]["cold"].append((time.perf_counter() - t0) * 1000)
    return {op: {mode: {"n": len(v), "p50_ms": rote.pct(v, 0.5), "p95_ms": rote.pct(v, 0.95),
                        "p99_ms": rote.pct(v, 0.99), "max_ms": max(v) if v else None}
                 for mode, v in samples[op].items()} for op in OPS}


# ------------------------------------------------------------------ main

def environment(evaluation):
    def run(cmd):
        try:
            return subprocess.run(cmd, capture_output=True, text=True,
                                  cwd=paths.HERE).stdout.strip()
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
        "config_sha256": hashlib.sha256(manifest.EVALUATION.read_bytes()).hexdigest(),
        "config_v2_sha256": hashlib.sha256(manifest.EVALUATION_V2.read_bytes()).hexdigest(),
        "corpus_sha256": hashlib.sha256(manifest.CORPUS.read_bytes()).hexdigest(),
        "tools_lock_sha256": hashlib.sha256((paths.TOOLS / "package-lock.json").read_bytes())
        .hexdigest(),
    }


def main():
    evaluation = manifest.load_evaluation()
    corpus = manifest.load_corpus()
    result, good, graphs = analyze(corpus, evaluation)
    result["environment"] = environment(evaluation)
    result["toolchain"] = next((r["run"]["toolchain"] for r in load_runs(corpus) if r["run"]),
                               None)
    result["verdict"] = rote.verdict(result, evaluation)
    from . import v2
    result["v2"] = v2.run(corpus, evaluation, result, good, graphs)
    from . import backfill
    result["backfill"] = backfill.run(corpus, evaluation, result, good, graphs)
    for row in result["runs"]:
        row.pop("_queries", None)
        row.pop("_direct", None)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = paths.RESULTS / f"{stamp}-{(result['environment']['commit'] or 'nogit')[:8]}"
    out.mkdir(parents=True)
    (out / "summary.json").write_text(json.dumps(result, indent=1, sort_keys=True, default=list))
    from . import report
    (out / "report.md").write_text(report.render(result, evaluation))
    print(f"analysis written to {out.relative_to(paths.HERE)}")
    print((out / "report.md").read_text())
