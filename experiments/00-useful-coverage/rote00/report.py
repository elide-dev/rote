"""Render the experiment report. Draft contracts produce an UNSCORED report."""

import statistics


def _f(value, digits=2):
    if value is None:
        return "—"
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    return str(value)


def _pct(value):
    return "—" if value is None else f"{100 * value:.0f}%"


def render(result, evaluation):
    scored = evaluation["status"] == "frozen"
    env = result["environment"]
    runs = result["runs"]
    ok = [r for r in runs if r["status"] == "ok"]
    lines = []
    add = lines.append
    add("# Experiment 00 — useful coverage report")
    add("")
    if scored:
        add(f"**Scored run** against `{evaluation['revision']}` (frozen).")
    else:
        add(f"**UNSCORED.** `{evaluation['revision']}` has status `{evaluation['status']}`; "
            "thresholds below are proposals. This report makes no acceptance claim.")
    add("")
    add(f"- Commit `{env['commit']}`{' (dirty tree)' if env['dirty'] else ''}; "
        f"config sha256 `{env['config_sha256'][:16]}`, corpus sha256 "
        f"`{env['corpus_sha256'][:16]}`")
    add(f"- Host: {env['cpu']}, {env['cpu_count']} CPUs, {env['os']}; Python {env['python']}")
    tc = result.get("toolchain") or {}
    add(f"- Toolchain: `{tc.get('toolchain')}` — {(tc.get('rustc') or '').splitlines()[0]}")
    add(f"- Runs: {len(ok)} measured, {len(runs) - len(ok)} failed of {len(runs)} "
        "project configurations; leave-one-project-out store")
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
    add(f"- Reused-unit fact mismatches (store vs local extraction): "
        f"**{len(result['mismatches'])}**")
    add(f"- Query answer mismatches among fully reused answers: "
        f"**{sum(r['answer_mismatches'] for r in ok)}** of {total_q} sampled queries")
    add(f"- Refused (incomplete) answers among fully reused queries: "
        f"**{sum(sum(r.get('refused_answers', {}).values()) for r in ok)}**")
    add(f"- Env vars read via `env!` but not keyed: "
        f"**{sum(r['env_dep_findings'] for r in ok)}**")
    add("")
    add("## Coverage and avoided work per configuration")
    add("")
    add("Unit coverage counts dependency documentation units whose exact key was "
        "produced by another project. Query coverage counts queries answered with no "
        "local fallback. Avoided work is CPU seconds against the local baseline after "
        "charging context establishment (build scripts and their build-dependencies).")
    add("")
    add("| Run | Dep units | Covered | Decl q | Prefix q | Refs q | Avoided (decl) | "
        "Avoided (refs) | Context est. | Baseline CPU s | Fetched KiB |")
    add("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for r in runs:
        if r["status"] != "ok":
            add(f"| {r['run']} | failed (exit {r.get('exit')}) | | | | | | | | | |")
            continue
        w = r["work"]
        qc = r["query_coverage"]
        add(f"| {r['run']} | {r['dependency_doc_units']} | {_pct(r['unit_coverage'])} | "
            f"{_pct(qc['declaration'])} | {_pct(qc['prefix'])} | {_pct(qc['references'])} | "
            f"{_pct(w['declaration']['avoided_share'])} | {_pct(w['references']['avoided_share'])} | "
            f"{_pct(w['context_establishment_share'])} | {_f(w['declaration']['base_cpu_s'], 1)} | "
            f"{r['fetched_facts_bytes'] / 1024:.0f} |")
    add("")
    if ok:
        add("Medians: unit coverage "
            f"{_pct(statistics.median(r['unit_coverage'] for r in ok))}, mean prefix scope "
            f"coverage {_pct(statistics.median(r['mean_scope_coverage']['prefix'] for r in ok))}, "
            "mean references scope coverage "
            f"{_pct(statistics.median(r['mean_scope_coverage']['references'] for r in ok))}.")
        add("")
    add("## Context fragmentation")
    add("")
    f = result["fragmentation"]
    add(f"- {f['package_crates']} dependency package/crate identities; {f['multi_key']} occur "
        f"under more than one exact key (max {f['keys_per_package_crate_max']}).")
    add(f"- {f['keys']} exact keys produced {f['distinct_fact_sets']} distinct fact sets; "
        f"{f['redundant_keys']} keys produced facts byte-identical to another key of the same "
        "package (the context distinction did not change these facts).")
    by_part = ", ".join(f"{k} {v}" for k, v in sorted(f["redundant_keys_by_part"].items()))
    add(f"- Redundant keys per fact part: {by_part}. Note that references name exact "
        "dependency keys, so they split whenever any dependency's context differs.")
    add("- Key inputs that differed between keys of the same package (pair counts):")
    for fields, count in list(f["field_diffs"].items())[:12]:
        add(f"  - `{fields}`: {count}")
    add("")
    add("## Reference target exactness")
    add("")
    add("Occurrences across all distinct units, by how precisely their target is named.")
    add("")
    total = sum(result["reference_targets"].values()) or 1
    for kind, count in result["reference_targets"].items():
        add(f"- {kind}: {count} ({100 * count / total:.1f}%)")
    add("")
    add("## Query latency (local fact store)")
    add("")
    add("Warm: facts already decoded in memory. Cold: decompress and parse each needed "
        "unit's facts from disk per query. No network transfer is modeled.")
    add("")
    add("| Operation | Warm p50 ms | Warm p95 ms | Cold p50 ms | Cold p95 ms | Cold max ms |")
    add("| --- | ---: | ---: | ---: | ---: | ---: |")
    for op, v in result["latency"].items():
        add(f"| {op} | {_f(v['warm']['p50_ms'], 3)} | {_f(v['warm']['p95_ms'], 3)} | "
            f"{_f(v['cold']['p50_ms'], 1)} | {_f(v['cold']['p95_ms'], 1)} | "
            f"{_f(v['cold']['max_ms'], 1)} |")
    add("")
    add("## Limitations")
    add("")
    for item in LIMITATIONS:
        add(f"- {item}")
    add("")
    return "\n".join(lines)


LIMITATIONS = [
    "Corpus is 8 published Rust CLI tools (corpus-v1) and their locked closures; it is "
    "not a sample of the ecosystem and contains no private or workspace-path dependencies.",
    "The store is simulated leave-one-project-out from the same corpus; public production "
    "cost, signing, transfer over a network and refresh are not measured here.",
    "Context keys are computed from invocations recorded during the baseline build. A real "
    "client must reproduce Cargo's invocation planning; that cost is approximated by "
    "charging build-script compilation and execution plus their build-dependencies.",
    "Build-script execution time comes from Cargo's timing report (wall seconds) and is "
    "added to CPU totals.",
    "The references baseline is rustdoc --generate-link-to-definition: compiler-resolved "
    "but incomplete (e.g. some method calls and items reached only through re-exports of "
    "transitive crates are not linked). Its cost includes HTML rendering.",
    "rust-analyzer SCIP was evaluated as a references baseline and rejected: it indexes "
    "workspace members only, never dependency source.",
    "Query sets are sampled from the evaluated run's own facts with a fixed seed; prefix "
    "queries are scoped to direct dependencies, references to units whose dependency "
    "closure contains the target's defining unit.",
]


# ---------------------------------------------------------------- evaluation-v2

def render_v2(result, ev):
    scored = ev["status"] == "frozen"
    env = result["environment"]
    runs = result["runs"]
    ok = [r for r in runs if r["status"] == "ok"]
    names = [n for n, c in ev["candidates"].items()
             if c.get("store", "leave-one-project-out") == "leave-one-project-out"]
    lines = []
    add = lines.append
    add("# Experiment 00 — evaluation-v2 candidates report")
    add("")
    if scored:
        add(f"**Scored run** against `{ev['revision']}` (frozen).")
    else:
        add(f"**UNSCORED.** `{ev['revision']}` has status `{ev['status']}`. Thresholds are "
            "v1's, copied verbatim; this report makes no acceptance claim.")
    add("")
    add(f"- Commit `{env['commit']}`{' (dirty tree)' if env['dirty'] else ''}; v2 config sha256 "
        f"`{env['config_sha256'][:16]}`, corpus sha256 `{env['corpus_sha256'][:16]}`")
    add(f"- Host: {env['cpu']}, {env['cpu_count']} CPUs, {env['os']}; Python {env['python']}")
    add(f"- Runs: {len(ok)} measured, {len(runs) - len(ok)} failed of {len(runs)}; same "
        "extraction, store and queries as the v1 report in this directory")
    add("")
    add("## Verdict per candidate")
    add("")
    checks = next((list(v) for v in result["verdicts"].values() if "unmeasured" not in v), [])
    add("| Check | Threshold | " + " | ".join(f"`{n}`" for n in names) + " |")
    add("| --- | --- | " + " | ".join("---:" for _ in names) + " |")
    for check in checks:
        cells = []
        threshold = None
        for n in names:
            v = result["verdicts"][n]
            if "unmeasured" in v:
                cells.append("unmeasured")
                continue
            threshold = f"{v[check]['op']} {v[check]['threshold']}"
            mark = "" if v[check]["pass"] else " ✗"
            cells.append(f"{_f(v[check]['value'], 3)}{mark}")
        add(f"| `{check}` | {threshold} | " + " | ".join(cells) + " |")
    add("")
    add("✗ marks a value that would fail its threshold. `exact` is the v1 method under v2 "
        "accounting (planning and key computation added to context establishment). "
        "For `partial` and `combined`, query coverage is the mean served share of each "
        "query's scope work; the all-or-nothing figure is listed below.")
    add("")
    for n in names:
        v = result["verdicts"][n]
        if "unmeasured" in v:
            add(f"- `{n}`: unmeasured ({v['unmeasured']})")
    add("")

    add("## Correctness")
    add("")
    pj = result["projection"]
    bsr = result["build_scripts"]
    mm = result["mismatches"]
    total_mm = {n: sum(r["candidates"][n].get("answer_mismatches", 0) for r in ok) for n in names}
    add(f"- Answer mismatches against fully local answers (every sampled query for partial "
        f"candidates, fully covered ones otherwise): "
        + ", ".join(f"`{n}` {total_mm[n]}" for n in names))
    refused = {n: sum(sum(r["candidates"][n].get("refused_answers", {}).values()) for r in ok)
               for n in names}
    add("- Refused (incomplete) answers: " + ", ".join(f"`{n}` {refused[n]}" for n in names))
    if pj["measured"]:
        add(f"- Projection soundness: {pj['exact_keys']} exact dependency doc keys map to "
            f"{pj['projected_keys']} projected keys; {pj['projected_keys_merging_exact']} "
            f"projected keys merge more than one exact key. Projected-key collisions with "
            f"different projected facts: **{len(pj['conflicts'])}**.")
        for c in pj["conflicts"][:20]:
            add(f"  - `{c['projected_key'][:12]}` ({c['exact_keys']} exact keys) parts "
                f"{c['parts']} in {', '.join(c['runs'])}")
        add(f"- Reused projected facts differing from the client's own projected extraction: "
            f"**{len(mm.get('projection', ()))}**. Units refused because a projected key was "
            f"ambiguous in the client's closure: "
            f"{sum(r['ambiguous_projected_units'] for r in ok)}.")
    else:
        add("- Projection: **unmeasured** (no projected facts under build/facts).")
    add(f"- Build-script key collisions with different outputs: **{len(bsr['conflicts'])}**; "
        f"reused outputs differing from the client's own: "
        f"**{len(mm.get('build-scripts', ()))}**.")
    for c in bsr["conflicts"][:20]:
        add(f"  - `{c['package']['name']}@{c['package']['version']}` in {', '.join(c['runs'])}")
    if bsr["problems"]:
        add("- Build-script runs not keyed (kept local): " + ", ".join(
            f"{k}: {v}" for k, v in sorted(bsr["problems"].items())))
    add(f"- Exact-key reuse mismatches: **{len(mm.get('exact', ()))}**")
    add("")

    add("## Per configuration")
    add("")
    add("Unit coverage counts declaration/export facets (projected key where the candidate "
        "projects). Avoided work and context establishment are shares of v1's baseline CPU.")
    add("")
    add("| Run | Candidate | Unit cov | Decl q | Prefix q | Refs q | Avoided (decl) | "
        "Avoided (refs) | Context est. | Fetched KiB |")
    add("| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for r in runs:
        if r["status"] != "ok":
            add(f"| {r['run']} | failed | | | | | | | | |")
            continue
        for n in names:
            x = r["candidates"][n]
            if "unmeasured" in x:
                add(f"| {r['run']} | {n} | unmeasured | | | | | | | |")
                continue
            qc = x["query_coverage"]
            w = x["work"]
            add(f"| {r['run']} | {n} | {_pct(x['unit_coverage'])} | {_pct(qc['declaration'])} | "
                f"{_pct(qc['prefix'])} | {_pct(qc['references'])} | "
                f"{_pct(w['declaration']['avoided_share'])} | "
                f"{_pct(w['references']['avoided_share'])} | "
                f"{_pct(w['context_establishment_share'])} | {x['fetched_bytes'] / 1024:.0f} |")
    add("")

    add("## Medians across configurations")
    add("")
    add("| Candidate | Unit cov | Unit cov (refs) | All-or-nothing decl / prefix / refs | "
        "Median local work share prefix / refs |")
    add("| --- | ---: | ---: | --- | --- |")
    med = lambda vals: statistics.median([v for v in vals if v is not None]) \
        if any(v is not None for v in vals) else None
    for n in names:
        xs = [r["candidates"][n] for r in ok if "unmeasured" not in r["candidates"][n]]
        if not xs:
            add(f"| {n} | unmeasured | | | |")
            continue
        aon = " / ".join(_pct(med([x["query_coverage_all_or_nothing"][op] for x in xs]))
                         for op in ("declaration", "prefix", "references"))
        ls = " / ".join(_pct(med([x["median_query_local_work_share"][op] for x in xs]))
                        for op in ("prefix", "references")) \
            if ev["candidates"][n]["partial_answers"] else "—"
        add(f"| {n} | {_pct(med([x['unit_coverage'] for x in xs]))} | "
            f"{_pct(med([x['unit_coverage_references'] for x in xs]))} | {aon} | {ls} |")
    add("")

    add("## Context establishment")
    add("")
    add("Median CPU seconds per configuration. Build-script runs are Cargo's wall seconds.")
    add("")
    add("| Candidate | Build-script rustc | Build-script runs | Planning | Key computation | "
        "Verification | Total | Share |")
    add("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for n in names:
        xs = [r["candidates"][n] for r in ok if "unmeasured" not in r["candidates"][n]]
        if not xs:
            continue
        comp = lambda k: med([x["work"]["context_components"][k] for x in xs])
        add(f"| {n} | {_f(comp('build_script_rustc_cpu_s'))} | "
            f"{_f(comp('build_script_run_wall_s'))} | {_f(comp('planning_cpu_s'))} | "
            f"{_f(comp('key_computation_cpu_s'), 3)} | {_f(comp('verification_cpu_s'), 4)} | "
            f"{_f(med([x['work']['context_establishment_cpu_s'] for x in xs]))} | "
            f"{_pct(med([x['work']['context_establishment_share'] for x in xs]))} |")
    unmeasured = sorted({u for r in ok for n in names
                         for u in r["candidates"][n].get("context_unmeasured", ())})
    if unmeasured:
        add("")
        add(f"Unmeasured context components (charged as 0, so shares are lower bounds): "
            f"{', '.join(unmeasured)}. They need a cold extraction with the v2 harness.")
    add("")
    cov = [r for r in ok]
    add(f"Build-script runs: {sum(r['build_script_runs'] for r in cov)} across configurations, "
        f"{sum(r['build_script_runs_registry'] for r in cov)} from registry packages, "
        f"{sum(r['build_script_runs_covered'] for r in cov)} covered leave-one-project-out, "
        f"{sum(r['build_script_runs_unkeyed'] for r in cov)} registry runs not keyable. "
        f"OUT_DIR bytes fetched (median per configuration): "
        f"{_f(med([r['out_dir_bytes_fetched'] for r in cov]) / 1024 if cov else None, 0)} KiB. "
        f"SHA-256 verification model: "
        f"{result['build_scripts']['sha256_bytes_per_cpu_s'] / 2**20:.0f} MiB per CPU second.")
    add("")

    add("## Query latency")
    add("")
    add("`exact` rows are the v1 measurement in this directory (same blobs, same method). "
        "`projection` rows serve declaration and prefix queries from projected facts with "
        "v1's cold definition (decompress and parse per query). Partial answers add local extraction, "
        "which is charged as work, not latency.")
    add("")
    add("| Facts | Operation | Warm p95 ms | Cold p50 ms | Cold p95 ms |")
    add("| --- | --- | ---: | ---: | ---: |")
    for kind, ops in result["latency"].items():
        for op, v in ops.items():
            if op.startswith("_"):
                continue
            add(f"| {kind} | {op} | {_f(v['warm']['p95_ms'], 3)} | {_f(v['cold']['p50_ms'], 1)} | "
                f"{_f(v['cold']['p95_ms'], 1)} |")
    add("")
    scan = result["latency"].get("projection", {}).get("_admission_scan_ms")
    if scan:
        add(f"Projected-key ambiguity check at admission, once per fetched unit (not per "
            f"query): p50 {_f(scan['p50_ms'], 2)} ms, p95 {_f(scan['p95_ms'], 2)} ms, max "
            f"{_f(scan['max_ms'], 1)} ms over {scan['n']} unit loads.")
        add("")
    add("## Limitations")
    add("")
    for item in LIMITATIONS + LIMITATIONS_V2:
        add(f"- {item}")
    add("")
    return "\n".join(lines)


LIMITATIONS_V2 = [
    "Build-script outputs: the client trusts producer-published cfgs, environment and "
    "generated content. The key covers the compiled script, package, platform, features, "
    "profile and `links` dependencies, not the ambient environment or system probes the "
    "script reads, and soundness was measured on one machine only.",
    "Build-script outputs are observed from the units that consumed them (non-feature cfgs, "
    "non-CARGO_ environment, OUT_DIR digest). A `cargo:rustc-env` named CARGO_* would be "
    "missed. `cargo::metadata` passed to dependents is covered only through the `links` keys.",
    "Interface projection relies on a textual scan of library sources for target cfg names; "
    "macros from other crates that expand to target cfgs are not seen by the scan. Collisions "
    "are measured across this corpus only, which has two targets (aarch64 macOS, "
    "x86_64 Linux), both 64-bit little-endian.",
    "Build-script outputs that include probe artifacts (autocfg writes its probe "
    "compilations into OUT_DIR) are not reproducible: lock_api 0.4.12 produced two OUT_DIR "
    "digests under one build-script key. A producer would have to publish only the "
    "outputs a crate reads, or such scripts must stay local.",
    "Projected facts are compared in projected form: a hashed member name keeps the hash of "
    "the projected type, so de-projection maps names, not hashes.",
    "Partial-answer local work is per query and excludes context establishment; the "
    "run-level avoided work already charges each uncovered unit once.",
    "Planning is approximated by `cargo doc --unit-graph`; Cargo's per-unit command-line "
    "construction is not timed separately. Signature checks on published records are not "
    "modeled (experiment 05).",
]
