"""Markdown report for one npm analysis (v1 checks plus unscored v2 candidates)."""

import json
from collections import Counter, defaultdict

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
        f"Config sha256 `{env['config_sha256'][:16]}` (v2 "
        f"`{env.get('config_v2_sha256', '')[:16]}`), corpus `{env['corpus_sha256'][:16]}`, "
        f"tools lock `{env['tools_lock_sha256'][:16]}`.",
        "",
    ]
    if result.get("backfill"):
        lines += render_backfill(result)
    lines += [
        "## Checks (v1, exact context, leave-one-project-out; secondary comparison)",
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


def kib(n):
    return f"{n / 1024:.1f}"


def render_backfill(result):
    bf = result["backfill"]
    v1 = result["verdict"]
    v2 = result["v2"]["verdicts"]
    cols = [("backfill", bf["verdicts"]["backfill"]),
            ("backfill + partial", bf["verdicts"]["backfill-partial"]),
            ("LOO exact (v1)", v1), ("LOO partial (v2)", v2["partial"])]
    lines = ["## Producer-backfill store (evaluation-v2 primary; draft, unscored)", "",
             "Facts for every release in the corpus closures, produced once per producer "
             "profile without any consumer (`npm-producer-v1`); a consumer unit uses them only "
             "where `npm-producer-apply-v1` (A1-A6) holds. LOO = the leave-one-project-out "
             "store, shown for comparison.", "",
             "| Check | Threshold | " + " | ".join(c for c, _ in cols) + " |",
             "| --- | ---: |" + " ---: |" * len(cols)]
    for check, c0 in cols[0][1].items():
        cells = []
        for _, v in cols:
            c = v.get(check)
            cells.append("n/a" if c is None else fmt(c["value"]) + ("" if c["pass"] else " ✗"))
        lines.append(f"| {check} | {c0['op']} {c0['threshold']} | " + " | ".join(cells) + " |")
    snd = bf["soundness"]
    lines += ["", "### Soundness of the applicability rule (chosen profile, every dependency unit)",
              "", "| Part | applicable, equal | applicable, **different** | inapplicable, equal "
              "| inapplicable, different |", "| --- | ---: | ---: | ---: | ---: |"]
    for part, c in snd["chosen_profile"].items():
        lines.append(f"| {part} | {c.get('applicable-equal', 0)} | "
                     f"{c.get('applicable-different', 0)} | {c.get('inapplicable-equal', 0)} | "
                     f"{c.get('inapplicable-different', 0)} |")
    lines += ["", f"Correctness failures (applicable but different): **{snd['failures']}**. "
              f"{snd['comparisons']} unit x profile comparisons in all.", "",
              "Why producer facts differ from the consumer's (failed checks mapped to causes; a "
              "comparison can have several; `only:` counts comparisons with a single cause):", ""]
    for scope, per in snd["difference_causes"].items():
        lines.append(f"- {'chosen profile' if scope == 'chosen' else 'all four profiles'}:")
        for part, c in per.items():
            lines.append(f"  - {part}: " + ", ".join(f"{k} {v}" for k, v in c.items()))
    lines += ["", "Per producer profile, comparisons where every part is equal:", ""]
    for pid, c in sorted(snd["per_profile"].items()):
        lines.append(f"- {pid}: {c.get('all parts equal', 0)} of {c['comparisons']} unit "
                     f"comparisons have every part equal; it is the chosen profile in "
                     f"{c.get('chosen', 0)} comparisons")
    for smp in bf.get("failure_samples") or []:
        lines.append(f"- failure sample: {smp['run']} {smp['unit']} {smp['profile']}: "
                     f"`{json.dumps(smp['sample'])[:600]}`")
    lines += ["", "### Per configuration (backfill store)", "",
              "| Run | Profile | Units | Typed | Covered | Unit cov. | Decl. | Prefix | Refs | "
              "Prefix (partial) | Refs (partial) | Avoided | Context | Fetched KiB | "
              "First failing checks |",
              "| --- | --- |" + " ---: |" * 12 + " --- |"]
    rows = [r for r in bf["runs"] if r.get("status") == "ok"]
    for r in rows:
        q = r["candidates"]["backfill"]["query_coverage"]
        qp = r["candidates"]["backfill-partial"]["query_coverage"]
        top = sorted(r["first_failing_check"].items(), key=lambda kv: -kv[1])[:3]
        lines.append(
            f"| {r['run']} | {r['profile']} | {r['dependency_doc_units']} | {r['typed_units']} | "
            f"{r['covered']} | {fmt(r['unit_coverage'])} | {fmt(q['declaration'])} | "
            f"{fmt(q['prefix'])} | {fmt(q['references'])} | {fmt(qp['prefix'])} | "
            f"{fmt(qp['references'])} | {fmt(r['work']['declaration']['avoided_share'])} | "
            f"{fmt(r['work']['context_establishment_share'])} | {kib(r['fetched_bytes'])} | "
            + "; ".join(f"{k} {v}" for k, v in top) + " |")
    tot = Counter()
    a1 = Counter()
    for r in rows:
        tot.update(r["first_failing_check"])
        a1.update(r["a1_reasons"])
    comp = defaultdict(list)
    for r in rows:
        for k, v in r["work"]["context_components"].items():
            comp[k].append(v)
    base = [r["work"]["declaration"]["base_cpu_s"] for r in rows]
    lines += ["", "Uncovered typed units by first failing check (all runs): "
              + ", ".join(f"{k} {v}" for k, v in tot.most_common()) + ".",
              "A1 refusals: " + (", ".join(f"{k} {v}" for k, v in a1.most_common()) or "none")
              + ".",
              f"Configurations where reuse nets positive (avoided share > 0): "
              f"{sum(1 for r in rows if r['work']['declaration']['avoided_share'] > 0)} of "
              f"{len(rows)}.",
              "", f"Client context establishment, median per configuration (baseline median "
              f"{fmt(rote.median(base), 2)} s): "
              + ", ".join(f"{k} {fmt(rote.median(v), 4)} s" for k, v in comp.items()) + ".", "",
              "Latency on producer facts (fully covered queries only, ms):", "",
              "| Operation | n | warm p50 | warm p95 | cold p50 | cold p95 |",
              "| --- | ---: | ---: | ---: | ---: | ---: |"]
    for op, lat in bf["latency"].items():
        lines.append(f"| {op} | {lat['cold']['n']} | {fmt(lat['warm']['p50_ms'])} | "
                     f"{fmt(lat['warm']['p95_ms'])} | {fmt(lat['cold']['p50_ms'])} | "
                     f"{fmt(lat['cold']['p95_ms'])} |")
    pc = bf["producer"]
    ex = pc["extrapolation"]
    lines += ["", "### Producer cost", "",
              f"- Releases in the corpus closures: {pc['releases']} ({pc['typed']} typed and "
              f"produced, {pc['untyped']} untyped: refused, probe only). Profile outcomes "
              f"other than ok: {pc['profile_outcomes'] or 'none'}.",
              f"- Producer CPU: {fmt(pc['cpu_s_total'], 0)} s in all; per typed release (4 "
              f"profiles) median {fmt(pc['cpu_s_per_typed_release']['median'], 2)} s, mean "
              f"{fmt(pc['cpu_s_per_typed_release']['mean'], 2)} s, max "
              f"{fmt(pc['cpu_s_per_typed_release']['max'], 1)} s. Per profile run: "
              + ", ".join(f"{k} median {fmt(v['median'], 2)} s / p95 {fmt(v['p95'], 2)} s"
                          for k, v in sorted(pc["cpu_s_per_profile_run"].items())) + ".",
              f"- Store: {pc['store_bytes'] / 2**20:.1f} MiB (facts + manifests, zstd-19); per "
              f"typed release facts median {kib(pc['facts_bytes_per_typed_release']['median'])} "
              f"KiB, mean {kib(pc['facts_bytes_per_typed_release']['mean'])} KiB; manifests "
              f"median {kib(pc['manifest_bytes_per_typed_release'])} KiB.",
              f"- Producer fetch: median {pc['tree_packages_per_typed_release']} packages and "
              f"{kib(pc['tree_tarball_bytes_per_typed_release']['median'])} KiB of tarballs per "
              f"typed release tree; {pc['distinct_tarballs_admitted']} distinct tarballs and "
              f"{pc['packuments']} packuments for the whole backfill.",
              f"- Every published version of these {ex['packages']} packages: "
              f"{ex['published_versions']} versions, about {fmt(ex['cpu_core_hours'], 1)} "
              f"core-hours and {ex['store_bytes'] / 2**30:.2f} GiB of store "
              f"({ex['method']}). Most versions: "
              + ", ".join(f"{n} {v}" for n, v in ex["most_versions"]) + ".",
              f"- Registry-wide: {ex['registry_wide']}.",
              f"- Plan notes: {bf['plan_notes']['counts']}.", ""]
    return lines
