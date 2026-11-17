"""Render the JVM report in 00's terms. Draft contracts produce an UNSCORED report."""

import statistics

from rote00.report import _f, _pct


def _med(values):
    values = [v for v in values if v is not None]
    return statistics.median(values) if values else None


def render(result, evaluation):
    scored = evaluation["status"] == "frozen"
    env = result["environment"]
    runs = result["runs"]
    ok = [r for r in runs if r["status"] == "ok"]
    lines = []
    add = lines.append
    add("# Experiment 00 (JVM: Java and Kotlin) — useful coverage report")
    add("")
    if scored:
        add(f"**Scored run** against `{evaluation['revision']}` (frozen).")
    else:
        add(f"**UNSCORED.** `{evaluation['revision']}` has status `{evaluation['status']}`; thresholds "
            "below are 00's Rust thresholds copied as a proposal. This report makes no acceptance claim.")
    add("")
    add(f"- Commit `{env['commit']}`{' (dirty tree)' if env['dirty'] else ''}; config sha256 "
        f"`{env['config_sha256'][:16]}`, corpus sha256 `{env['corpus_sha256'][:16]}`, locks sha256 "
        f"`{env['locks_sha256'][:16]}`")
    add(f"- Host: {env['cpu']}, {env['cpu_count']} CPUs, {env['os']}; Python {env['python']}")
    tc = result.get("toolchain") or {}
    add(f"- JDK: {(tc.get('java') or '').splitlines()[1] if tc.get('java') else '—'}; {tc.get('elide')}; "
        f"{(tc.get('maven') or '').split(' (')[0]}; tools `{((tc.get('tools') or {}).get('tool_sources_sha256') or '')[:16]}`")
    add(f"- Runs: {len(ok)} measured, {len(runs) - len(ok)} failed of {len(runs)} project configurations; "
        "leave-one-project-out store")
    add("")
    add("## Verdict against the evaluation contract")
    add("")
    add("| Check | Value | Threshold | Result |")
    add("| --- | --- | --- | --- |")
    for name, v in result["verdict"].items():
        status = ("pass" if v["pass"] else "**fail**") if scored else \
            ("would pass" if v["pass"] else "**would fail**")
        add(f"| `{name}` | {_f(v['value'], 3)} | {v['op']} {v['threshold']} | {status} |")
    add("")
    add("## Correctness")
    add("")
    add(f"- Equal-key fact conflicts across the corpus: **{len(result['conflicts'])}**")
    for c in result["conflicts"][:20]:
        add(f"  - `{c['crate']}` key `{c['key'][:12]}` parts {c['parts']} in {', '.join(c['runs'])}")
    total_q = sum(sum(r["query_counts"].values()) for r in ok)
    add(f"- Reused-unit fact mismatches (store vs local extraction): **{len(result['mismatches'])}**")
    add(f"- Query answer mismatches among fully reused answers: "
        f"**{sum(r['answer_mismatches'] for r in ok)}** of {total_q} sampled queries")
    add("")
    add("## Coverage and avoided work per configuration")
    add("")
    add("Unit coverage counts dependency jars whose exact key another project produced. Query coverage "
        "counts queries answered with no local fallback. Avoided work is CPU seconds against the local "
        "baseline after charging context establishment (offline Maven/Elide resolution). "
        "\"Extraction only\" leaves resolution out of both sides.")
    add("")
    add("| Run | Dep units | Covered | Decl q | Prefix q | Refs q | Avoided (decl) | Avoided (refs) | "
        "Extraction only | Context est. | Context CPU s | Baseline CPU s | Fetched KiB |")
    add("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for r in runs:
        if r["status"] != "ok":
            add(f"| {r['run']} | failed ({(r.get('reason') or '').strip().splitlines()[0][:60] if r.get('reason') else 'exit ' + str(r.get('exit'))}) | | | | | | | | | | | |")
            continue
        w, qc = r["work"], r["query_coverage"]
        add(f"| {r['run']} | {r['dependency_doc_units']} | {_pct(r['unit_coverage'])} | {_pct(qc['declaration'])} | "
            f"{_pct(qc['prefix'])} | {_pct(qc['references'])} | {_pct(w['declaration']['avoided_share'])} | "
            f"{_pct(w['references']['avoided_share'])} | {_pct(w['extraction_only_avoided_share'])} | "
            f"{_pct(w['context_establishment_share'])} | {_f(w['context_establishment_cpu_s'], 1)} | "
            f"{_f(w['declaration']['base_cpu_s'], 1)} | {r['fetched_facts_bytes'] / 1024:.0f} |")
    add("")
    if ok:
        add(f"Medians: unit coverage {_pct(_med(r['unit_coverage'] for r in ok))}; mean prefix scope coverage "
            f"{_pct(_med(r['mean_scope_coverage']['prefix'] for r in ok))}; mean references scope coverage "
            f"{_pct(_med(r['mean_scope_coverage']['references'] for r in ok))}; extraction-only avoided "
            f"{_pct(_med(r['work']['extraction_only_avoided_share'] for r in ok))}; context establishment "
            f"{_f(_med(r['work']['context_establishment_cpu_s'] for r in ok), 1)} CPU s "
            f"({_f(_med(r['work']['context_establishment_wall_s'] for r in ok), 1)} s wall).")
        add("")
        vo = result["version_overlap"]
        add(f"Version overlap (the ceiling for any key): {vo['modules']} dependency modules, "
            f"{vo['modules_in_2plus_projects']} used by two or more projects; {vo['module_versions']} "
            f"module@version pairs, only {vo['module_versions_in_2plus_projects']} used by two or more projects. "
            f"Median share of a run's units whose exact jar bytes another project resolved: "
            f"{_pct(_med(r['identity_ceiling'] for r in ok))}. Most-split shared module: " + max(
                ((m, len(v)) for m, v in vo["versions_of_shared_modules"].items()), key=lambda x: x[1],
                default=("—", 0))[0] + f" ({max((len(v) for v in vo['versions_of_shared_modules'].values()), default=0)} versions).")
        add("")
        langs = {}
        for r in ok:
            for lang, v in r["unit_coverage_by_language"].items():
                a = langs.setdefault(lang, [0, 0])
                a[0] += v["units"]
                a[1] += v["covered"]
        add("Unit coverage by source language of the dependency (all runs pooled): " + "; ".join(
            f"{k} {v[1]}/{v[0]} ({_pct(v[1] / v[0] if v[0] else None)})" for k, v in sorted(langs.items())) + ".")
        add("")
        sb = sum(r["work"]["sources_bytes_baseline"] for r in ok)
        sa = sum(r["work"]["sources_bytes_avoided"] for r in ok)
        fb = sum(r["fetched_facts_bytes"] for r in ok)
        add(f"Bytes, all runs: the baseline reads {sb / 2**20:.1f} MiB of sources jars; reuse would avoid "
            f"{sa / 2**20:.1f} MiB of them and fetch {fb / 2**20:.1f} MiB of compressed facts. Binary jars "
            "are needed by the consumer's build either way and are not counted.")
        add("")
    add("## Context fragmentation")
    add("")
    f = result["fragmentation"]
    add(f"- {f['package_crates']} dependency artifact identities (coordinates + file); {f['multi_key']} occur "
        f"under more than one exact key (max {f['keys_per_package_crate_max']}).")
    add(f"- {f['keys']} exact keys produced {f['distinct_fact_sets']} distinct fact sets; {f['redundant_keys']} "
        "keys produced facts byte-identical to another key of the same artifact.")
    add("- Redundant keys per fact part: " + ", ".join(f"{k} {v}" for k, v in
                                                      sorted(f["redundant_keys_by_part"].items())) + ".")
    add(f"- {f['identities_seen_with_multiple_variant_names']} identities were selected under different "
        "variant names (Elide classpath usage vs Maven scope); variant names are recorded but are not key inputs.")
    add("- Key inputs that differed between keys of the same artifact (pair counts):")
    for fields, count in list(f["field_diffs"].items())[:12]:
        add(f"  - `{fields}`: {count}")
    ip = f["interface_projection"]
    add(f"- Candidate projection (unscored, not jvm-context-v1): keying on the artifact's own bytes, "
        f"sources, multi-release selection and tools gives {ip['keys']} keys. Projection keys whose "
        f"facts differ, by part: " + ", ".join(f"{k} {v}" for k, v in ip["conflicts_by_part"].items()) + ".")
    if ok:
        add(f"  Under it, median unit coverage would be "
            f"{_pct(_med(r['interface_projection']['unit_coverage'] for r in ok))} and median declaration "
            f"query coverage {_pct(_med(r['interface_projection']['declaration_query_coverage'] for r in ok))}; "
            f"declaration/export part mismatches against local facts: "
            f"{sum(r['interface_projection']['declaration_or_export_part_mismatches'] for r in ok)}.")
    add("")
    add("## Elide versus Maven for the same root")
    add("")
    add("| Project | Elide units | Maven units | Shared identities | Shared keys | Only Elide | Only Maven |")
    add("| --- | ---: | ---: | ---: | ---: | --- | --- |")
    for p, d in result["resolver_divergence"].items():
        add(f"| {p} | {d['elide_units']} | {d['maven_units']} | {d['shared_identities']} | {d['shared_keys']} | "
            f"{', '.join(x.split(':', 1)[1] for x in d['elide_only'][:4])}{' …' if len(d['elide_only']) > 4 else ''} | "
            f"{', '.join(x.split(':', 1)[1] for x in d['maven_only'][:4])}{' …' if len(d['maven_only']) > 4 else ''} |")
    add("")
    hh = result.get("health", {})
    add("## Extraction health (distinct keys)")
    add("")
    if hh:
        add(f"- {hh.get('units', 0)} distinct dependency units; by source language: " + ", ".join(
            f"{k.split(':', 1)[1]} {v}" for k, v in hh.items() if k.startswith("language:")) + ".")
        add(f"- Sources jars found through variant selection: {hh.get('sources_via:variant', 0)}; "
            f"by `-sources` classifier: {hh.get('sources_via:classifier', 0)}; none published: "
            f"{hh.get('no_sources_jar', 0)}. Multi-release jars: {hh.get('multi_release', 0)}.")
        add(f"- Declarations {hh.get('declarations', 0)}, of which documented {hh.get('documented_declarations', 0)}. "
            f"Doclet elements {hh.get('doclet_elements', 0)}: joined to a class-file declaration "
            f"{hh.get('doclet_joined', 0)}, source-only {hh.get('doclet_source_only', 0)}. Kotlin metadata "
            f"the reader rejected: {hh.get('kotlin_metadata_errors', 0)} classes.")
        add(f"- Units with Java sources {hh.get('units_with_java_sources', 0)}: javadoc nonzero exit "
            f"{hh.get('doclet_nonzero_exit', 0)} (no doclet output {hh.get('doclet_no_output', 0)}); javac nonzero "
            f"exit {hh.get('javac_nonzero_exit', 0)} ({hh.get('javac_error_lines', 0)} error lines); "
            f"ISO-8859-1 fallback {hh.get('encoding_fallback', 0)}.")
        add(f"- References {hh.get('references', 0)}, of which unresolved by javac "
            f"{hh.get('unresolved_references', 0)} "
            f"({100 * hh.get('unresolved_references', 0) / max(1, hh.get('references', 0)):.2f}%).")
    add("")
    add("## Reference target exactness")
    add("")
    total = sum(result["reference_targets"].values()) or 1
    for kind, count in result["reference_targets"].items():
        add(f"- {kind}: {count} ({100 * count / total:.1f}%)")
    add("")
    add("## Query latency (local fact store)")
    add("")
    add("| Operation | Warm p50 ms | Warm p95 ms | Cold p50 ms | Cold p95 ms | Cold max ms |")
    add("| --- | ---: | ---: | ---: | ---: | ---: |")
    for op, v in result["latency"].items():
        add(f"| {op} | {_f(v['warm']['p50_ms'], 3)} | {_f(v['warm']['p95_ms'], 3)} | {_f(v['cold']['p50_ms'], 1)} | "
            f"{_f(v['cold']['p95_ms'], 1)} | {_f(v['cold']['max_ms'], 1)} |")
    add("")
    b = result.get("build", {}).get("bytes", {})
    add("## Disk")
    add("")
    add(", ".join(f"{k} {v / 2**20:.0f} MiB" for k, v in b.items()) + ".")
    add("")
    add("## Limitations and unmeasured")
    add("")
    for item in LIMITATIONS:
        add(f"- {item}")
    add("")
    return "\n".join(lines)


LIMITATIONS = [
    "Corpus is published Maven Central artifacts (corpus-v1: 8; corpus-v2: 13) used as consumers, with closures resolved "
    "from published metadata and then locked; not a sample of the ecosystem, no private repositories.",
    "Kotlin sources are indexed by kotlinc 2.4.21 (K2) with the RoteKotlinIndex plugin; Kotlin Multiplatform "
    "source-set graphs are reconstructed from the sources jar's directory layout (the jar does not publish "
    "them), and a release's own compiler flags (opt-ins, language features) are not published, so kotlinc "
    "reports errors in many units; references at error sites may be unresolved. KMP root jars (klib metadata, "
    "no class files) are not JVM units and keep `references: null`.",
    "KDoc comes from RoteKotlinIndex (source declarations it keys like ClassFacts). "
    "Javadoc `{@link}` and KDoc `[link]` targets are not extracted (`links` is empty).",
    "Doclet spans carry begin positions only; javadoc keeps no end positions.",
    "Context establishment is a cold, daemon-less Maven JVM or Elide process per configuration (JVM start, "
    "build-script compilation, resolution from a warm local cache). A long-lived IDE daemon would pay "
    "less; that warm cost is not measured. The extraction-only column brackets it.",
    "Every extraction is its own JVM process (C1-only, serial GC); JVM start-up is part of each unit's "
    "baseline cost. A warm in-process indexer would cost less per unit.",
    "The store is simulated leave-one-project-out from the same corpus; public production, signing, "
    "network transfer and refresh are not measured.",
    "Query sets are sampled from the evaluated run's own facts with a fixed seed; prefix queries are "
    "scoped to direct dependencies, references to indexed units whose classpath closure contains the "
    "target's defining unit.",
]
