"""Markdown report for one npm analysis (v1 checks plus unscored v2 candidates)."""

from rote00 import analyze as rote

OPS = rote.OPS


def fmt(v, digits=3):
    if v is None:
        return "n/a"
    if isinstance(v, float):
        return f"{v:.{digits}f}"
    return str(v)


def render(result, ev):
    env = result["environment"]
    status = ev["status"]
    scored = status == "frozen"
    lines = [
        "# Experiment 00 (npm) — useful coverage report",
        "",
        f"Evaluation `{ev['revision']}` ({status}): this run is "
        f"**{'SCORED' if scored else 'UNSCORED (draft contract)'}**. Corpus `{ev['corpus']}`.",
        f"Commit `{(env['commit'] or 'none')[:12]}`{' (dirty tree)' if env['dirty'] else ''}; "
        f"{env['cpu']} ({env['cpu_count']} CPUs); {env['os']}; Python {env['python']}.",
        f"Toolchain: node {result['toolchain']['node']}, npm {result['toolchain']['npm']}, "
        f"TypeScript {', '.join(result['toolchain']['compilers'].values())}.",
        f"Config sha256 `{env['config_sha256'][:16]}`, corpus `{env['corpus_sha256'][:16]}`, "
        f"tools lock `{env['tools_lock_sha256'][:16]}`.",
        "",
        "## Checks (v1, exact context, leave-one-project-out)",
        "",
        "| Check | Value | Threshold | Pass |",
        "| --- | ---: | ---: | :---: |",
    ]
    for name, c in result["verdict"].items():
        lines.append(f"| {name} | {fmt(c['value'])} | {c['op']} {c['threshold']} | "
                     f"{'yes' if c['pass'] else '**no**'} |")
    passed = all(c["pass"] for c in result["verdict"].values())
    lines += ["", f"All checks pass: **{passed}**"
              + ("" if scored else " (unscored: the contract is a draft)."), ""]

    lines += ["## Per configuration", "",
              "| Run | Units | Refused | Covered | Unit cov. | Decl. | Prefix | Refs | "
              "Avoided | Context | Env units | Fetched KiB |",
              "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for r in result["runs"]:
        if r["status"] != "ok":
            lines.append(f"| {r['run']} | failed (exit {r.get('exit')}) |" + " |" * 10)
            continue
        q = r["query_coverage"]
        w = r["work"]
        lines.append(
            f"| {r['run']} | {r['dependency_doc_units']} | {r['refused']} | {r['covered']} | "
            f"{fmt(r['unit_coverage'])} | {fmt(q['declaration'])} | {fmt(q['prefix'])} | "
            f"{fmt(q['references'])} | {fmt(w['declaration']['avoided_share'])} | "
            f"{fmt(w['context_establishment_share'])} | {r['env_contributors']} | "
            f"{r['fetched_facts_bytes'] / 1024:.1f} |")
    ok = [r for r in result["runs"] if r["status"] == "ok"]
    base = [r["work"]["declaration"]["base_cpu_s"] for r in ok]
    ctx = [r["work"]["context_establishment_cpu_s"] for r in ok]
    inst = [r["install"]["unpack_cpu_s"] for r in ok]
    lines += ["",
              f"Baseline CPU per configuration (declaration/prefix): median "
              f"{fmt(rote.median(base), 2)} s, max {fmt(max(base, default=None), 2)} s. "
              f"Context establishment (planner + key computation): median "
              f"{fmt(rote.median(ctx), 3)} s. Install (download + unpack, both sides, not "
              f"charged): unpack CPU median {fmt(rote.median(inst), 2)} s.", ""]

    f = result["fragmentation"]
    lines += ["## Fragmentation", "",
              f"- {f['package_identities']} package identities (name@version) produced "
              f"{f['keys']} exact keys and {f['distinct_fact_sets']} distinct fact sets; "
              f"{f['structural_keys']} structural keys (exact key without the global "
              f"environment).",
              f"- {f['multi_project_identities']} identities occur in more than one project; "
              f"{f['multi_key']} identities have more than one key (max "
              f"{f['keys_per_identity_max']}).",
              f"- Keys whose facts equal another key's facts (same identity): "
              f"{f['redundant_keys']}; per part: "
              + ", ".join(f"{k} {v}" for k, v in sorted(f["redundant_keys_by_part"].items())) + ".",
              "- Material fields that differ between keys of the same identity (pairs):", ""]
    for k, v in list(f["field_diffs"].items())[:10]:
        lines.append(f"  - `{k}`: {v}")
    fi = result["findings"]
    lines += ["", "## Findings recorded by the harness", ""]
    for k, v in fi["counts"].items():
        lines.append(f"- {k}: {v}")
    lines += ["", "`@types/node` versions in the global environment, by project:", ""]
    for v, ps in fi["types_node_versions"].items():
        lines.append(f"- {v}: {', '.join(ps)}")
    lines += ["", "Reference targets across distinct fact sets:", ""]
    for k, v in result["reference_targets"].items():
        lines.append(f"- {k}: {v}")
    lines += ["", "## Correctness", "",
              f"- Equal-key fact conflicts: {len(result['conflicts'])}",
              f"- Reused facts differing from local extraction: {len(result['mismatches'])}",
              f"- Fully reused answers differing from local answers: "
              f"{sum(r['answer_mismatches'] for r in ok)} of "
              f"{sum(sum(r['query_counts'].values()) for r in ok)} sampled queries", ""]
    lines += ["## Latency (ms)", "", "| Operation | warm p50 | warm p95 | cold p50 | cold p95 |",
              "| --- | ---: | ---: | ---: | ---: |"]
    for op in OPS:
        lat = result["latency"][op]
        lines.append(f"| {op} | {fmt(lat['warm']['p50_ms'])} | {fmt(lat['warm']['p95_ms'])} | "
                     f"{fmt(lat['cold']['p50_ms'])} | {fmt(lat['cold']['p95_ms'])} |")
    lines += ["", render_v2(result["v2"])]
    return "\n".join(lines) + "\n"


def render_v2(v2):
    p = v2["projection"]
    lines = ["## v2 candidates (unscored; rote00 evaluation-v2 definitions)", "",
             "| Check | " + " | ".join(v2["verdicts"]) + " |",
             "| --- |" + " ---: |" * len(v2["verdicts"])]
    names = list(next(iter(v2["verdicts"].values())))
    for check in names:
        cells = []
        for cand in v2["verdicts"].values():
            c = cand[check]
            cells.append(fmt(c["value"]) + ("" if c["pass"] else " ✗"))
        lines.append(f"| {check} | " + " | ".join(cells) + " |")
    lines += ["",
              f"Projection `{p['scheme']}`: {p['exact_keys']} exact keys map to "
              f"{p['projected_keys']} projected keys ({p['projected_keys_merging_exact']} merge "
              f"several exact keys, {p['projected_keys_across_projects']} occur in more than one "
              f"project); {len(p['conflicts'])} projected-key conflicts; "
              f"{p['units_observing_no_env']} of {p['units']} units resolve into no "
              f"global-environment unit. Projection coverage is an upper bound: the client's "
              f"variant selection is not measured.",
              "", f"Build-script outputs: {v2['build_scripts']}.", ""]
    return "\n".join(lines)
