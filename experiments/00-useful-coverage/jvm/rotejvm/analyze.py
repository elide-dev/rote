"""Leave-one-project-out reuse simulation and verdict for the JVM ecosystem.

Same simulation, checks and verdict as rote00/analyze.py, which this module
imports read-only (`answer`, `pct`, `median`, `verdict`). rote00's own
`analyze()` cannot consume JVM runs directly: its graph and cost model are
keyed on Cargo concepts (tool == "rustc"/"rustdoc" units, build scripts,
cargo --timings). The JVM equivalents are:

  * dependency doc unit   one admitted jar (+ sources jar) of a selected
                          component that is not the project's own code;
  * context establishment the measured offline Maven/Elide resolution: the
                          client must know its closure, variants and checksums
                          to compute keys (no build scripts exist on the JVM);
  * W_base                context establishment + every dependency unit's
                          extraction (ClassFacts + doclet for declarations and
                          prefixes; javac+RoteIndex for references);
  * W_reuse               context establishment + the same extraction for the
                          units the store does not cover. JVM dependencies are
                          precompiled jars, so there is no extern-closure
                          compilation to charge on fallback.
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

from rote00 import analyze as rote_analyze

from . import facts as factsmod, manifest, paths

OPS = rote_analyze.OPS
answer = rote_analyze.answer
pct = rote_analyze.pct
median = rote_analyze.median


def load_runs(corpus):
    runs = []
    for project, config in corpus.runs():
        path = factsmod.FACTS / project.id / config.id / "units.json"
        summary = json.loads(path.read_text()) if path.is_file() else None
        runs.append({"project": project.id, "config": config.id, "language": project.language,
                     "resolver": config.resolver, "summary": summary})
    return runs


def ok(run):
    return run["summary"] is not None and run["summary"]["status"] == "ok"


def is_dep(u):
    return u["package"]["kind"] in ("registry", "refused")


def load_facts(run, unit):
    path = factsmod.FACTS / run["project"] / run["config"] / unit["facts"]
    return json.loads(zstd.decompress(path.read_bytes()))


def identity(u):
    return f"{u['package']['name']}@{u['package']['version']}:{u['unit'].rsplit('::', 1)[1]}"


class RunGraph:
    def __init__(self, run):
        self.units = run["summary"]["units"]
        self.by_key = {}
        for u in self.units:
            self.by_key.setdefault(u["key"], u)

    def dependents_scope(self, defining_key):
        """Indexed dependency units whose classpath closure contains `defining_key`."""
        return [u for u in self.units if is_dep(u) and u.get("facts")
                and (u.get("counts") or {}).get("classes_indexed", 0) > 0
                and (u["self_key"] == defining_key or defining_key in u["closure_keys"])]

    def direct(self):
        private_externs = set()
        for u in self.units:
            if u["package"]["kind"] == "private":
                private_externs |= set(u["externs"])
        return [u for u in self.units if is_dep(u) and u["key"] in private_externs]


def interface_key(u):
    """Candidate projection (not jvm-context-v1): the unit's own bytes, MR selection and tools."""
    m = u["material"]
    return factsmod.digest({k: m[k] for k in ("coordinates", "artifact", "artifact_sha256",
                                               "sources_sha256", "mr_selected", "toolchain")})


def work(run, deps, covered_keys):
    ctx = run["summary"]["context"]["user_s"] + run["summary"]["context"]["sys_s"]
    uncovered = [u for u in deps if u["key"] not in covered_keys]
    covered = [u for u in deps if u["key"] in covered_keys]
    base = {"declaration": ctx + sum(u.get("cpu_s") or 0 for u in deps),
            "references": ctx + sum(u.get("refs_cpu_s") or 0 for u in deps)}
    reuse = {"declaration": ctx + sum(u.get("cpu_s") or 0 for u in uncovered),
             "references": ctx + sum(u.get("refs_cpu_s") or 0 for u in uncovered)}
    out = {}
    for op in ("declaration", "references"):
        out[op] = {"base_cpu_s": base[op], "reuse_cpu_s": reuse[op],
                   "avoided_cpu_s": base[op] - reuse[op],
                   "avoided_share": (base[op] - reuse[op]) / base[op] if base[op] else 0.0}
    extraction = sum((u.get("cpu_s") or 0) + (u.get("refs_cpu_s") or 0) for u in deps)
    out["extraction_only_avoided_share"] = (
        sum((u.get("cpu_s") or 0) + (u.get("refs_cpu_s") or 0) for u in covered) / extraction
        if extraction else 0.0)
    out["context_establishment_cpu_s"] = ctx
    out["context_establishment_share"] = ctx / base["declaration"] if base["declaration"] else 0.0
    out["context_establishment_wall_s"] = run["summary"]["context"]["wall_s"]
    out["fallback_units"] = len(uncovered)
    out["sources_bytes_baseline"] = sum(u.get("sources_bytes") or 0 for u in deps)
    out["sources_bytes_avoided"] = sum(u.get("sources_bytes") or 0 for u in covered)
    return out


def sample_queries(graph, cfg, rng, unit_facts):
    deps = [u for u in graph.units if is_dep(u) and u.get("facts")]
    decl_pool = [(u["key"], name) for u in deps for name in sorted(unit_facts[u["key"]]["declarations"])]
    names = sorted({e["path"].rsplit("::", 1)[-1] for u in deps
                    for e in unit_facts[u["key"]]["exports"].values()})
    targets = sorted({o["target"] for u in deps for o in (unit_facts[u["key"]]["references"] or ())
                      if not o["target"].startswith(("toolchain|", "other|", "unresolved|"))})
    q = {"declaration": [], "prefix": [], "references": []}
    if decl_pool:
        q["declaration"] = rng.sample(decl_pool, min(cfg["declaration_per_run"], len(decl_pool)))
    if names:
        for _ in range(cfg["prefix_per_run"]):
            name = rng.choice(names)
            q["prefix"].append(name[:rng.randint(cfg["prefix_min_len"], cfg["prefix_max_len"])])
    if targets:
        q["references"] = rng.sample(targets, min(cfg["references_per_run"], len(targets)))
    return q


def scope_of(op, q, graph, direct):
    if op == "declaration":
        return [graph.by_key[q[0]]]
    if op == "prefix":
        return direct
    return graph.dependents_scope(q.split("|", 1)[0])


def analyze(corpus, evaluation):
    runs = load_runs(corpus)
    good = [r for r in runs if ok(r)]
    graphs = {(r["project"], r["config"]): RunGraph(r) for r in good}

    # 1. Key soundness: equal keys must yield byte-identical facts, corpus-wide.
    by_key = defaultdict(list)
    for r in good:
        for u in r["summary"]["units"]:
            if is_dep(u) and u.get("facts"):
                by_key[u["key"]].append((r, u))
    conflicts = []
    for key, entries in by_key.items():
        parts = defaultdict(set)
        for _, u in entries:
            for part, d in u["facts_part_digests"].items():
                parts[part].add(d)
        bad = sorted(p for p, ds in parts.items() if len(ds) > 1)
        if bad:
            conflicts.append({"key": key, "crate": entries[0][1]["crate"], "parts": bad,
                              "runs": [f"{r['project']}/{r['config']}" for r, _ in entries]})

    # Fragmentation per artifact identity.
    variants = defaultdict(lambda: {"keys": set(), "digests": set(), "runs": set(), "variant_names": set(),
                                    "keys_by_digest": defaultdict(set), "materials": {}})
    part_groups = defaultdict(lambda: defaultdict(set))
    projection = defaultdict(lambda: defaultdict(set))  # interface key -> part -> digests
    for r in good:
        for u in r["summary"]["units"]:
            if not is_dep(u) or not u.get("facts"):
                continue
            ident = identity(u)
            v = variants[ident]
            v["keys"].add(u["key"])
            v["digests"].add(u["facts_digest"])
            v["keys_by_digest"][u["facts_digest"]].add(u["key"])
            v["runs"].add(f"{r['project']}/{r['config']}")
            v["variant_names"].add(u["variant"]["name"] if u["variant"] else None)
            v["materials"][u["key"]] = u["material"]
            for part, d in u["facts_part_digests"].items():
                part_groups[part][(ident, d)].add(u["key"])
                projection[interface_key(u)][part].add(d)
    field_diffs = Counter()
    for v in variants.values():
        mats = list(v["materials"].values())
        for i in range(len(mats)):
            for j in range(i + 1, len(mats)):
                diff = sorted(k for k in mats[i] if mats[i].get(k) != mats[j].get(k))
                field_diffs[",".join(diff) or "none"] += 1
    projection_conflicts = {part: sum(1 for parts in projection.values() if len(parts.get(part, ())) > 1)
                            for part in ("declarations", "exports", "references")}
    frag = {
        "package_crates": len(variants),
        "multi_key": sum(1 for v in variants.values() if len(v["keys"]) > 1),
        "keys": sum(len(v["keys"]) for v in variants.values()),
        "distinct_fact_sets": sum(len(v["digests"]) for v in variants.values()),
        "redundant_keys": sum(len(ks) - 1 for v in variants.values() for ks in v["keys_by_digest"].values()),
        "redundant_keys_by_part": {part: sum(len(ks) - 1 for ks in g.values())
                                   for part, g in part_groups.items()},
        "keys_per_package_crate_max": max((len(v["keys"]) for v in variants.values()), default=0),
        "field_diffs": dict(field_diffs.most_common()),
        "identities_seen_with_multiple_variant_names": sum(1 for v in variants.values()
                                                          if len(v["variant_names"]) > 1),
        "interface_projection": {"keys": len(projection), "conflicts_by_part": projection_conflicts},
    }

    # Reference target kinds, counted one unit at a time: holding every unit's facts at
    # once took over 20 GiB on this corpus (the references lists), and nothing below
    # needs them; the per-run loop loads its own closure and the store's copies lazily.
    unit_source = {}
    target_kinds = Counter()
    for r in good:
        for u in r["summary"]["units"]:
            if is_dep(u) and u.get("facts") and u["key"] not in unit_source:
                unit_source[u["key"]] = (r, u)
                for o in load_facts(r, u)["references"] or ():
                    target_kinds[target_kind(o["target"])] += 1

    qcfg = evaluation["queries"]
    per_run, mismatches = [], []
    for r in runs:
        rid = f"{r['project']}/{r['config']}"
        if not ok(r):
            ctx = (r["summary"] or {}).get("context") or {}
            per_run.append({"run": rid, "status": "failed", "exit": ctx.get("exit"),
                            "reason": ctx.get("failed_at_lock") or ctx.get("error")})
            continue
        graph = graphs[(r["project"], r["config"])]
        store, store_iface, store_sha = {}, {}, set()
        for other in good:
            if other["project"] == r["project"]:
                continue
            for u in other["summary"]["units"]:
                if is_dep(u) and u.get("facts"):
                    store.setdefault(u["key"], (other, u))
                    store_iface.setdefault(interface_key(u), (other, u))
                    store_sha.add(u["package"]["checksum"])
        deps = [u for u in graph.units if is_dep(u)]
        admitted = [u for u in deps if u["package"]["kind"] == "registry"]
        covered = [u for u in admitted if u["key"] in store and u.get("facts")]
        covered_keys = {u["key"] for u in covered}
        for u in covered:
            src_run, src_unit = store[u["key"]]
            if src_unit["facts_digest"] != u["facts_digest"]:
                mismatches.append({"run": rid, "crate": u["crate"], "key": u["key"],
                                   "store_from": f"{src_run['project']}/{src_run['config']}",
                                   "parts": [p for p in u["facts_part_digests"]
                                             if u["facts_part_digests"][p] != src_unit["facts_part_digests"].get(p)]})
        store_cache = {}

        def store_facts(key):
            if key not in store_cache:
                src_run, src_unit = store[key]
                store_cache[key] = load_facts(src_run, src_unit)
            return store_cache[key]

        local_facts = {u["key"]: load_facts(r, u) for u in graph.units if is_dep(u) and u.get("facts")}
        rng = random.Random(f"{qcfg['seed']}:{rid}")
        queries = sample_queries(graph, qcfg, rng, local_facts)
        direct = graph.direct()
        op_cov, fractions_by_op, answer_mismatch = {}, {}, 0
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
                    full += 1
                    if answer(op, q, scope, lambda k: local_facts[k]) != answer(op, q, scope, store_facts):
                        answer_mismatch += 1
            op_cov[op] = full / len(queries[op]) if queries[op] else None
            fractions_by_op[op] = statistics.fmean(fractions) if fractions else None
        # Unscored candidate: the interface projection for declarations only.
        iface_covered = [u for u in admitted if u.get("facts") and interface_key(u) in store_iface]
        iface_keys = {u["key"] for u in iface_covered}
        iface_decl = [q for q in queries["declaration"] if q[0] in iface_keys]
        iface_mismatch = 0
        for u in iface_covered:
            _, src_unit = store_iface[interface_key(u)]
            for part in ("declarations", "exports"):
                if src_unit["facts_part_digests"][part] != u["facts_part_digests"][part]:
                    iface_mismatch += 1
        w = work(r, deps, covered_keys)
        by_lang = defaultdict(lambda: [0, 0])
        for u in deps:
            by_lang[u.get("language")][0] += 1
            by_lang[u.get("language")][1] += u["key"] in covered_keys
        per_run.append({
            "run": rid, "status": "ok", "resolver": r["resolver"], "language": r["language"],
            "dependency_doc_units": len(deps), "admitted": len(admitted), "refused": len(deps) - len(admitted),
            "covered": len(covered), "unit_coverage": len(covered) / len(deps) if deps else None,
            "unit_coverage_by_language": {k: {"units": v[0], "covered": v[1]} for k, v in sorted(by_lang.items())},
            "direct_dependency_units": len(direct),
            "query_counts": {op: len(queries[op]) for op in OPS},
            "query_coverage": op_cov, "mean_scope_coverage": fractions_by_op,
            "answer_mismatches": answer_mismatch, "work": w,
            "fetched_facts_bytes": sum(store[u["key"]][1]["facts_zst_bytes"] for u in covered),
            # Upper bound for any key: the same jar bytes were produced by another project.
            "identity_ceiling": sum(1 for u in deps if u["package"]["checksum"] in store_sha) / len(deps)
            if deps else None,
            "interface_projection": {
                "unit_coverage": len(iface_covered) / len(deps) if deps else None,
                "declaration_query_coverage": len(iface_decl) / len(queries["declaration"])
                if queries["declaration"] else None,
                "declaration_or_export_part_mismatches": iface_mismatch},
            "_queries": queries, "_direct": [u["key"] for u in direct],
        })
        local_facts.clear()   # this run's closure and the store's copies: released before the next run
        store_cache.clear()
    latency = measure_latency(good, graphs, per_run, unit_source, evaluation)
    for row in per_run:
        row.pop("_queries", None)
        row.pop("_direct", None)
    return {"runs": per_run, "conflicts": conflicts, "mismatches": mismatches, "fragmentation": frag,
            "health": health(unit_source),
            "latency": latency, "reference_targets": dict(target_kinds.most_common()),
            "resolver_divergence": resolver_divergence(good),
            "version_overlap": version_overlap(good),
            "variants": {k: {"keys": len(v["keys"]), "fact_sets": len(v["digests"]), "runs": len(v["runs"])}
                         for k, v in sorted(variants.items())}}


def target_kind(target):
    head, _, rest = target.partition("|")
    if head == "toolchain":
        return "toolchain (JDK platform class for the keyed --release)"
    if head == "unresolved":
        return "unresolved by javac (missing from the closure)"
    if head.startswith("unproduced:"):
        return "unproduced artifact"
    if head == "other":
        return "unrecognized"
    return "exact local (src position)" if rest.startswith("src:") else "exact item (unit key + symbol)"


def health(unit_source):
    """Extraction health over distinct keys (each counted once, as produced)."""
    h = Counter()
    for _, u in unit_source.values():
        c = u["counts"]
        h["units"] += 1
        h[f"language:{u.get('language')}"] += 1
        h["declarations"] += c["declarations"]
        h["documented_declarations"] += c["documented"]
        h["doclet_elements"] += c["doclet_elements"]
        h["doclet_joined"] += c["doclet_joined"]
        h["doclet_source_only"] += c["doclet_source_only"]
        h["kotlin_metadata_errors"] += c["kotlin_metadata_errors"]
        h["references"] += c["references"]
        h["unresolved_references"] += c["unresolved_references"]
        if u.get("java_files"):
            h["units_with_java_sources"] += 1
            h["doclet_nonzero_exit"] += (u.get("doclet_exit") or 0) != 0
            h["doclet_no_output"] += c["doclet_elements"] == 0
            h["javac_nonzero_exit"] += (u.get("refs_exit") or 0) != 0
            h["javac_error_lines"] += u.get("refs_errors") or 0
        if u.get("encoding") == "ISO-8859-1":
            h["encoding_fallback"] += 1
        if u.get("sources_via"):
            h[f"sources_via:{u['sources_via']}"] += 1
        elif u.get("sources_bytes") is None:
            h["no_sources_jar"] += 1
        if u.get("multi_release"):
            h["multi_release"] += 1
    return dict(sorted(h.items()))


def version_overlap(good):
    """How many dependency modules and module versions occur in more than one project."""
    modules, versions = defaultdict(set), defaultdict(set)
    for r in good:
        for u in r["summary"]["units"]:
            if is_dep(u):
                modules[u["package"]["name"]].add(r["project"])
                versions[(u["package"]["name"], u["package"]["version"])].add(r["project"])
    shared = sorted(m for m, ps in modules.items() if len(ps) > 1)
    return {"modules": len(modules), "modules_in_2plus_projects": len(shared),
            "module_versions": len(versions),
            "module_versions_in_2plus_projects": sum(1 for ps in versions.values() if len(ps) > 1),
            "versions_of_shared_modules": {m: sorted({v for (n, v) in versions if n == m}) for m in shared}}


def resolver_divergence(good):
    """Per project: identities and keys shared between its Elide and Maven runs at the same JVM."""
    by_project = defaultdict(dict)
    for r in good:
        by_project[r["project"]][r["config"]] = r
    out = {}
    for project, cfgs in sorted(by_project.items()):
        elide = [r for c, r in cfgs.items() if r["resolver"] == "elide" and r["summary"]["jvm"] == 21
                  and r["summary"]["usage"] == "java-runtime" and r["summary"]["environment"] == "standard-jvm"]
        maven = [r for c, r in cfgs.items() if r["resolver"] == "maven"]
        if not elide or not maven:
            continue
        g = {identity(u): u["key"] for u in elide[0]["summary"]["units"] if is_dep(u)}
        m = {identity(u): u["key"] for u in maven[0]["summary"]["units"] if is_dep(u)}
        shared = set(g) & set(m)
        out[project] = {"elide_units": len(g), "maven_units": len(m), "shared_identities": len(shared),
                        "shared_keys": sum(1 for i in shared if g[i] == m[i]),
                        "elide_only": sorted(set(g) - set(m)), "maven_only": sorted(set(m) - set(g))}
    return out


def measure_latency(good, graphs, per_run, unit_source, evaluation):
    reps = evaluation["simulation"]["repetitions"]
    by_run = {row["run"]: row for row in per_run if row["status"] == "ok"}
    samples = {op: {"warm": [], "cold": []} for op in OPS}
    for r in good:
        row = by_run[f"{r['project']}/{r['config']}"]
        graph = graphs[(r["project"], r["config"])]
        direct = [graph.by_key[k] for k in row["_direct"]]
        paths_of = {}
        for u in graph.units:
            if is_dep(u) and u.get("facts"):
                src_r, src_u = unit_source[u["key"]]
                paths_of[u["key"]] = factsmod.FACTS / src_r["project"] / src_r["config"] / src_u["facts"]
        warm = {}

        def cold_load(key):
            return json.loads(zstd.decompress(paths_of[key].read_bytes()))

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
                answer(op, q, scope, cold_load)
                samples[op]["cold"].append((time.perf_counter() - t0) * 1000)
    out = {}
    for op in OPS:
        out[op] = {}
        for mode in ("warm", "cold"):
            v = samples[op][mode]
            out[op][mode] = {"n": len(v), "p50_ms": pct(v, 0.5), "p95_ms": pct(v, 0.95),
                             "p99_ms": pct(v, 0.99), "max_ms": max(v) if v else None}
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
        "cpu": run(["sysctl", "-n", "machdep.cpu.brand_string"]), "cpu_count": os.cpu_count(),
        "memory_bytes": run(["sysctl", "-n", "hw.memsize"]), "python": sys.version.split()[0],
        "evaluation": evaluation["revision"], "status": evaluation["status"],
        "config_sha256": hashlib.sha256(manifest.EVALUATION.read_bytes()).hexdigest(),
        "corpus_revision": paths.corpus_revision(),
        "corpus_sha256": hashlib.sha256(manifest.corpus_path().read_bytes()).hexdigest(),
        "locks_sha256": _tree_digest(paths.locks_dir()),
    }


def _tree_digest(root):
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        if p.is_file():
            h.update(str(p.relative_to(root)).encode() + b"\0" + p.read_bytes() + b"\0")
    return h.hexdigest()


def main():
    evaluation = manifest.load_evaluation()
    corpus = manifest.load_corpus()
    result = analyze(corpus, evaluation)
    result["environment"] = environment(evaluation)
    first = next((r["summary"] for r in load_runs(corpus) if r["summary"]), None)
    result["toolchain"] = {**(first or {}).get("toolchain", {}), "tools": (first or {}).get("tools")}
    result["verdict"] = rote_analyze.verdict(result, evaluation)
    result["build"] = build_stats()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = paths.RESULTS / f"{stamp}-{(result['environment']['commit'] or 'nogit')[:8]}"
    out.mkdir(parents=True)
    (out / "summary.json").write_text(json.dumps(result, indent=1, sort_keys=True, default=list))
    from . import report
    (out / "report.md").write_text(report.render(result, evaluation))
    # evaluation-v2: the producer-backfill store, with v1's store beside it.
    from . import backfill, report_v2
    ev2 = manifest.load_evaluation(manifest.EVALUATION_V2)
    v2 = backfill.analyze(corpus, evaluation, ev2, result)
    if v2.get("status") == "ok":
        v2["verdicts"] = report_v2.verdicts(v2, result, ev2)
    v2["environment"] = {**result["environment"], "evaluation": ev2["revision"], "status": ev2["status"],
                         "config_sha256": hashlib.sha256(manifest.EVALUATION_V2.read_bytes()).hexdigest(),
                         "producer_lock_sha256": _tree_digest(paths.CORPUS / "producer")}
    (out / "v2-summary.json").write_text(json.dumps(v2, indent=1, sort_keys=True, default=list))
    (out / "v2-report.md").write_text(report_v2.render(v2, result, ev2, v2["environment"]))
    print(f"analysis written to {out.relative_to(paths.HERE)}")
    print((out / "report.md").read_text())
    print((out / "v2-report.md").read_text())


def build_stats():
    def size(p):
        return sum(f.stat().st_size for f in p.rglob("*") if f.is_file()) if p.exists() else 0
    return {"bytes": {name: size(getattr(paths, name.upper())) for name in
                      ("elide_m2", "m2", "sources", "runs", "facts", "tools")},
            "producer_bytes": size(paths.BUILD / "producer")}
