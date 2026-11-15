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
