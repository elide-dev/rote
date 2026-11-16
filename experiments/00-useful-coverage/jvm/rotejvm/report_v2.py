"""Verdicts per candidate and the v2 report (producer-backfill store). Draft contract: UNSCORED."""

import statistics

from rote00 import analyze as rote_analyze
from rote00.report import _f, _pct

from .backfill import CANDIDATES, OPS


def _med(values):
    values = [v for v in values if v is not None]
    return statistics.median(values) if values else None


def candidate_view(v2, v1_result, name):
    """A result dict in v1's shape for one candidate, for rote00's verdict()."""
    if name == "leave-one-out":
        return v1_result
    sound = v2["soundness"]
    runs = []
    for r in v2["runs"]:
        if r["status"] != "ok":
            runs.append({"status": "failed"})
            continue
        q = dict(r["query_coverage"])
        mism = r["answer_mismatches"]
        w = {"declaration": r["work"]["declaration"],
             "context_establishment_share": r["work"]["context_establishment_share"]}
        if name == "backfill-partial":
            q = dict(r["partial_query_coverage"])
            mism = r["partial_answer_mismatches"]
        if name == "backfill-refs-projected":
            q["references"] = r["refs_projected_query_coverage"]
            mism = r["answer_mismatches"] + r["refs_projected_answer_mismatches"]
        runs.append({"status": "ok", "unit_coverage": r["unit_coverage"], "query_coverage": q,
                     "work": w, "fetched_facts_bytes": r["fetched_facts_bytes"], "answer_mismatches": mism})
    failures = list(sound["failures"])
    if name == "backfill-refs-projected":
        failures += [{"part": "references", "rule": "projected"}] * \
            v2["references_at_consumer_release"]["units"].get("different", 0)
    return {"runs": runs, "latency": v2["latency"], "mismatches": failures}


def verdicts(v2, v1_result, ev2):
    return {c: rote_analyze.verdict(candidate_view(v2, v1_result, c), ev2) for c in CANDIDATES}


LABELS = {
    "min_unit_coverage": "unit coverage (≥ 0.5)",
    "min_query_coverage_declaration": "declaration query coverage (≥ 0.5)",
    "min_query_coverage_prefix": "prefix query coverage (≥ 0.25)",
    "min_query_coverage_references": "references query coverage (≥ 0.25)",
    "min_avoided_extraction_share": "avoided work, declaration (≥ 0.4)",
    "max_context_establishment_share": "context establishment share (≤ 0.5)",
    "max_warm_query_p95_ms": "warm query p95 ms (≤ 5)",
    "max_cold_query_p95_ms": "cold query p95 ms (≤ 250)",
    "max_fetched_bytes_per_run_mib": "fetched MiB per run (≤ 64)",
    "max_failed_run_share": "failed configurations (≤ 0.25)",
    "required_answer_mismatches": "answer mismatches + applied-part differences (= 0)",
}


def _human_cpu(s):
    if s is None:
        return "—"
    if s >= 86400 * 365:
        return f"{s / (86400 * 365):.1f} CPU-years"
    if s >= 86400:
        return f"{s / 86400:.1f} CPU-days"
    if s >= 3600:
        return f"{s / 3600:.1f} CPU-hours"
    return f"{s:.0f} CPU s"


def _human_bytes(b):
    if b is None:
        return "—"
    for unit, scale in (("TiB", 2**40), ("GiB", 2**30), ("MiB", 2**20), ("KiB", 2**10)):
        if b >= scale:
            return f"{b / scale:.1f} {unit}"
    return f"{b:.0f} B"


def render(v2, v1_result, ev2, env):
    lines = []
    add = lines.append
    add("# Experiment 00 (JVM) — producer-backfill store (evaluation-v2)")
    add("")
    add(f"**UNSCORED.** `{ev2['revision']}` has status `{ev2['status']}`. Thresholds are jvm-evaluation-v1's, "
        "copied verbatim. This report makes no acceptance claim.")
    add("")
    add(f"- Commit `{env['commit']}`{' (dirty tree)' if env['dirty'] else ''}; host {env['cpu']}, "
        f"{env['cpu_count']} CPUs")
    if v2.get("status") != "ok":
        add("")
        add(f"Backfill store UNMEASURED: {v2.get('reason')}")
        return "\n".join(lines) + "\n"
    ok = [r for r in v2["runs"] if r["status"] == "ok"]
    p = v2["producer"]
    add(f"- Producer: {p['ok']} of {p['releases']} inventory releases backfilled ({p['variants']} variants); "
        f"{len(ok)} of {len(v2['runs'])} consumer configurations measured")
    add("")
    add("## Verdict per candidate")
    add("")
    verd = v2["verdicts"]
    add("| Check | " + " | ".join(f"`{c}`" for c in CANDIDATES) + " |")
    add("| --- | " + " | ".join("---:" for _ in CANDIDATES) + " |")
    for check, label in LABELS.items():
        cells = []
        for c in CANDIDATES:
            v = verd[c][check]
            val = _f(v["value"], 3)
            cells.append(val if v["pass"] else f"**{val}**")
        add(f"| {label} | " + " | ".join(cells) + " |")
    add("")
    add("Bold: would fail. `leave-one-out` is jvm-evaluation-v1's consumer-to-consumer store, for comparison.")
    add("")
    add("## Applicability and measured soundness")
    add("")
    s = v2["soundness"]
    add("Every applied part was compared with the consumer's own extraction in every configuration.")
    add("")
    add("| Part | Rule | Applied (unit × configuration) | Equal | Different |")
    add("| --- | --- | ---: | ---: | ---: |")
    for part, rule in (("declarations", "exact or interface"), ("exports", "exact or interface"),
                       ("unresolved_exports", "exact or interface"), ("references", "exact")):
        c = s["parts"][part]
        add(f"| {part} | {rule} | {c.get('applied', 0)} | {c.get('equal', 0)} | {c.get('different', 0)} |")
    ra = v2["references_at_consumer_release"]
    u = ra["units"]
    add(f"| references | projected (unclaimed) | {u.get('equal', 0) + u.get('different', 0)} | "
        f"{u.get('equal', 0)} | {u.get('different', 0)} |")
    add("")
    if s["failures"]:
        add(f"Correctness failures under claimed rules: **{len(s['failures'])}**")
        for f in s["failures"][:15]:
            add(f"- {f['run']} `{f['unit']}` part `{f['part']}` (rule {f['rule']}, producer release "
                f"{f['variant_release']})")
        if s.get("declaration_difference_fields"):
            add("- Declaration fields that differed: " + ", ".join(
                f"{k} {v}" for k, v in sorted(s["declaration_difference_fields"].items(), key=lambda x: -x[1])))
        add("")
    else:
        add("Correctness failures under claimed rules: **0**.")
        add("")
    add("Applicability of dependency units (unit × configuration):")
    add("")
    for k, v in sorted(v2["applicability"].items(), key=lambda x: -x[1]):
        add(f"- {k}: {v}")
    add("")
    add(f"References at the consumer's release, compiled against the producer's classpath (unclaimed): of "
        f"{u.get('equal', 0) + u.get('different', 0)} unit × configuration pairs with Java sources, "
        f"{u.get('different', 0)} differ from the consumer's own references; {u.get('exact key', 0)} had an "
        f"equal exact key, {u.get('key differs', 0)} did not. "
        f"No producer variant at the consumer's release: {u.get('no producer variant at the consumer\'s release', 0)}.")
    add("")
    add("Differences by source position:")
    add("")
    for k, v in ra["reasons"].items():
        add(f"- {k}: {v}")
    add("")
    add("Producer vs consumer classpath, for pairs whose exact key differs (module level):")
    add("")
    for k, v in sorted(ra["classpath"].items()):
        add(f"- {k}: {v}")
    add("")
    add("## By dependency source language (Java vs Kotlin)")
    add("")
    add("Unit × configuration pairs by the dependency's sources-jar language. `kotlin-metadata-root` is a "
        "Kotlin Multiplatform root jar (klib metadata, no class files): not a JVM compilation unit.")
    add("")
    add("| Language | Pairs | With references | references null | Decl applied | Refs applied (units) | "
        "Refs applied equal (units) | Local references | Applied references |")
    add("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for lang, c in (v2.get("by_language") or {}).items():
        add(f"| {lang} | {c.get('unit_pairs', 0)} | {c.get('unit_pairs_with_references', 0)} | "
            f"{c.get('references_null', 0)} | {c.get('declarations_applied', 0)} | "
            f"{c.get('references_applied_units', 0)} | {c.get('references_applied_equal_units', 0)} | "
            f"{c.get('references_local', 0)} | {c.get('references_applied', 0)} |")
    add("")
    add("Reference targets that name another dependency unit, checked against that unit's ClassFacts "
        "declarations (Kotlin level) and JVM names (an independent tool): `declared` names a declaration; "
        "`not_declared` is non-API (internal, private, synthetic) or a naming disagreement.")
    add("")
    for lang, c in (v2.get("reference_targets") or {}).items():
        parts = ", ".join(f"{k} {v}" for k, v in c.items() if k != "missing_top")
        add(f"- {lang}: {parts}; not declared by kind: " +
            ", ".join(f"{k} {v}" for k, v in (c.get("missing_top") or {}).items()))
    add("")
    add("## Per configuration")
    add("")
    add("| Run | Units | Unit cov. | Decl/exp facet | Refs facet | Decl q | Prefix q | Refs q | Prefix q partial | "
        "Refs q partial | Avoided (decl) | Avoided (refs) | Context share | Key+verify CPU s | Fetched KiB | "
        "LOO unit cov. | LOO avoided |")
    add("| --- | " + " | ".join("---:" for _ in range(16)) + " |")
    for r in v2["runs"]:
        if r["status"] != "ok":
            add(f"| {r['run']} | failed |" + " |" * 15)
            continue
        w, qc, pq, lo = r["work"], r["query_coverage"], r["partial_query_coverage"], r["leave_one_out"]
        add(f"| {r['run']} | {r['dependency_doc_units']} | {_pct(r['unit_coverage'])} | "
            f"{_pct(r['facet_coverage']['declarations_exports'])} | {_pct(r['facet_coverage']['references'])} | "
            f"{_pct(qc['declaration'])} | {_pct(qc['prefix'])} | {_pct(qc['references'])} | "
            f"{_pct(pq['prefix'])} | {_pct(pq['references'])} | {_pct(w['declaration']['avoided_share'])} | "
            f"{_pct(w['references']['avoided_share'])} | {_pct(w['context_establishment_share'])} | "
            f"{w['key_computation_cpu_s'] + w['verification_cpu_s']:.2f} | {r['fetched_facts_bytes'] / 1024:.0f} | "
            f"{_pct(lo['unit_coverage'])} | {_pct(lo['avoided_share'])} |")
    add("")
    add(f"Medians: extraction-only avoided {_pct(_med(r['work']['extraction_only_avoided_share'] for r in ok))}; "
        f"context establishment {_f(_med(r['work']['context_establishment_cpu_s'] for r in ok), 1)} CPU s "
        f"({_f(_med(r['work']['context_establishment_wall_s'] for r in ok), 1)} s wall); key computation "
        f"{_f(_med(r['work']['key_computation_cpu_s'] for r in ok), 3)} CPU s; verification "
        f"{_f(_med(r['work']['verification_cpu_s'] for r in ok), 4)} CPU s; references avoided under the "
        f"unclaimed projection {_pct(_med(r['work']['references_projected']['avoided_share'] for r in ok))}.")
    add("")
    add("## Query latency (served answers; uncovered units from local facts)")
    add("")
    add("| Operation | Warm p50 ms | Warm p95 ms | Cold p50 ms | Cold p95 ms | Cold max ms |")
    add("| --- | ---: | ---: | ---: | ---: | ---: |")
    for op, v in v2["latency"].items():
        add(f"| {op} | {_f(v['warm']['p50_ms'], 3)} | {_f(v['warm']['p95_ms'], 3)} | {_f(v['cold']['p50_ms'], 1)} | "
            f"{_f(v['cold']['p95_ms'], 1)} | {_f(v['cold']['max_ms'], 1)} |")
    add("")
    add("## Producer cost")
    add("")
    add(f"- Releases: {p['releases']} in the inventory; status " + ", ".join(
        f"{k} {v}" for k, v in p["status"].items()) + f". Variants {p['variants']} "
        f"({p['indexed_variants']} with sources indexed: Java by javac, Kotlin by kotlinc).")
    add(f"- Resolution: {p['resolution_cpu_s']:.1f} CPU s ({p['resolution_wall_s']:.1f} s wall) for the whole "
        f"reactor, {p['resolution_cpu_s_per_release']:.2f} CPU s per release.")
    add(f"- Extraction: {p['extraction_cpu_s']:.0f} CPU s in total ({p['extraction_wall_s']:.0f} s wall, "
        f"{p['workers']} workers). Per release including resolution: mean "
        f"{_f(p['cpu_s_per_release']['mean'], 1)}, median {_f(p['cpu_s_per_release']['median'], 1)}, max "
        f"{_f(p['cpu_s_per_release']['max'], 1)} CPU s.")
    add(f"- Store: {_human_bytes(p['facts_zst_bytes_per_release']['total'])} of compressed facts; per release mean "
        f"{_human_bytes(p['facts_zst_bytes_per_release']['mean'])}, median "
        f"{_human_bytes(p['facts_zst_bytes_per_release']['median'])}. Input jars and sources jars: "
        f"{_human_bytes(p['input_bytes'])}.")
    add(f"- Variants where javac reported errors: {p['javac_errors']}; where kotlinc reported errors: "
        f"{p.get('kotlinc_errors')} of {p.get('kotlin_indexed_variants')} Kotlin-indexed "
        f"({_human_cpu(p.get('kotlin_refs_cpu_s') or 0)} of kotlinc).")
    add("")
    add("## Ecosystem-scale estimate")
    add("")
    e = v2["ecosystem"]
    if e.get("status") != "ok":
        add(f"UNMEASURED: {e.get('reason')}")
    else:
        a = e["all_versions"]
        add(f"Maven Central metadata fetched {e['fetched_at']}.")
        add("")
        add(f"- (a) All published versions of the {a['modules']} measured modules: {a['versions']} versions → "
            f"about {_human_cpu(a['cpu_s'])} of producer CPU and {_human_bytes(a['facts_zst_bytes'])} of compressed "
            f"facts. Basis: {a['basis']}. Modules without metadata or measurement: "
            f"{len(e['modules_without_metadata_or_measurement'])}.")
        c = e["central"]
        if c.get("status") == "rough":
            add(f"- (b) Central as indexed by its search service: {c['gav']:,} group:artifact:version entries "
                f"({c.get('ga') or '—'} group:artifact). Median basis: {_human_cpu(c['cpu_s_median_basis'])}, "
                f"{_human_bytes(c['bytes_median_basis'])}; mean basis: {_human_cpu(c['cpu_s_mean_basis'])}, "
                f"{_human_bytes(c['bytes_mean_basis'])}. Basis: {c['basis']}.")
        else:
            add(f"- (b) Broader Central estimate UNMEASURED: {c.get('reason')}")
        top = sorted(e["modules"].items(), key=lambda kv: -kv[1]["versions"] * kv[1]["cpu_s_per_release"])[:8]
        add("")
        add("Largest contributors to (a):")
        add("")
        add("| Module | Versions | CPU s / release | Facts / release | Total CPU |")
        add("| --- | ---: | ---: | ---: | ---: |")
        for ga, m in top:
            add(f"| {ga} | {m['versions']} | {m['cpu_s_per_release']:.1f} | "
                f"{_human_bytes(m['facts_zst_bytes_per_release'])} | {_human_cpu(m['versions'] * m['cpu_s_per_release'])} |")
    add("")
    add("## Limitations and unmeasured")
    add("")
    for item in LIMITATIONS:
        add(f"- {item}")
    add("")
    return "\n".join(lines)


LIMITATIONS = [
    "The inventory is the corpus closures (a bounded expansion), not a registry-wide campaign; per-release "
    "cost is extrapolated, not measured, for other releases.",
    "The producer classpath excludes a release's optional and provided dependencies, as a consumer's does; "
    "what the release was actually compiled against is not published and is unmeasured.",
    "Kotlin references are compiled with kotlinc against source-set graphs reconstructed from the sources "
    "jar layout, without the release's own compiler flags; KMP root jars keep `references: null`.",
    "Producer signing, publication, discovery and network transfer are not measured; fetched bytes are the "
    "compressed objects a client would download.",
    "Context establishment is v1's cold, daemon-less Gradle/Maven resolution; warm resolution is unmeasured.",
]
