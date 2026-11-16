"""Render the producer-backfill report (evaluation-v2, primary model). UNSCORED while draft."""

from .report import _f, _pct

CHECK_ORDER = ["min_unit_coverage", "min_query_coverage_declaration", "min_query_coverage_prefix",
               "min_query_coverage_references", "min_avoided_extraction_share",
               "max_context_establishment_share", "max_warm_query_p95_ms",
               "max_cold_query_p95_ms", "max_fetched_bytes_per_run_mib", "max_failed_run_share",
               "required_answer_mismatches"]


def _kib(n):
    return "—" if n is None else f"{n / 1024:.1f}"


def _med(values):
    values = sorted(v for v in values if v is not None)
    if not values:
        return None
    mid = len(values) // 2
    return values[mid] if len(values) % 2 else (values[mid - 1] + values[mid]) / 2


def render(result, ev):
    lines = []
    add = lines.append
    env = result["environment"]
    add("# Experiment 00 — producer-backfill store report (evaluation-v2)")
    add("")
    add(f"**UNSCORED.** `{ev['revision']}` has status `{ev['status']}`. Thresholds are v1's, "
        "copied verbatim; this report makes no acceptance claim.")
    add("")
    add(f"- Commit `{env['commit']}`{' (dirty tree)' if env['dirty'] else ''}; v2 config sha256 "
        f"`{env['config_sha256'][:16]}`, corpus sha256 `{env['corpus_sha256'][:16]}`")
    add(f"- Host: {env['cpu']}, {env['cpu_count']} CPUs, {env['os']}; Python {env['python']}")
    if "unmeasured" in result:
        add("")
        add(f"**Unmeasured:** {result['unmeasured']}")
        add("")
        return "\n".join(lines)
    plan = result["plan"]
    prod = result["producer"]
    add(f"- Store: `{ev['producer']['scheme']}`, policy `{plan['policy']}`, profiles "
        + ", ".join(f"`{p}`" for p in plan["profiles"]) + f"; {plan['releases']} releases "
        f"planned ({plan['lock_only']} further lockfile packages are documented by no "
        f"configuration and were not produced); {prod['ok_runs']} of {prod['runs']} producer "
        f"runs produced facts, covering {prod['releases_with_facts']} releases.")
    add("")

    add("## Verdict")
    add("")
    names = list(result["verdicts"])
    comp = result["comparison"]
    cols = [(n, result["verdicts"][n]) for n in names] + list(comp.items())
    add("| Check | Threshold | " + " | ".join(f"`{n}`" for n, _ in cols) + " |")
    add("| --- | --- | " + " | ".join("---:" for _ in cols) + " |")
    for check in CHECK_ORDER:
        cells, threshold = [], None
        for _, v in cols:
            if not v or "unmeasured" in v or check not in v:
                cells.append("—")
                continue
            threshold = f"{v[check]['op']} {v[check]['threshold']}"
            cells.append(f"{_f(v[check]['value'], 3)}{'' if v[check]['pass'] else ' ✗'}")
        add(f"| `{check}` | {threshold} | " + " | ".join(cells) + " |")
    add("")
    add("✗ would fail. LOO = leave-one-project-out (secondary comparison; v1 is the frozen "
        "method, the v2 columns are the draft candidates from `v2-report.md`). The backfill "
        "columns answer over release-identity facts and charge v2 accounting plus the "
        "applicability check, manifest fetches and verification.")
    add("")

    ok = [r for r in result["runs"] if r["status"] == "ok"]
    add("## Coverage: admission, applicability, production")
    add("")
    status = {}
    for r in ok:
        for k, v in r["unit_status"].items():
            status[k] = status.get(k, 0) + v
    total = sum(r["dependency_doc_units"] for r in ok)
    add(f"Dependency documentation units over {len(ok)} configurations: {total}.")
    add("")
    for k, v in sorted(status.items(), key=lambda kv: -kv[1]):
        add(f"- {k}: {v} ({100 * v / total:.1f}%)")
    first = {}
    for r in ok:
        for k, v in r["uncovered_first_check"].items():
            first[k] = first.get(k, 0) + v
    add("")
    add("Inapplicable units by first failing check (against the nearest profile: same "
        "target, fewest failing checks):")
    for k, v in sorted(first.items(), key=lambda kv: -kv[1]):
        add(f"- {k}: {v}")
    byp = {}
    for r in ok:
        for k, v in r["covered_by_profile"].items():
            byp[k] = byp.get(k, 0) + v
    add("")
    add("Covered units by the profile that covered them: " +
        ", ".join(f"`{k}` {v}" for k, v in sorted(byp.items())) + ".")
    add("")

    s = result["soundness"]
    add("## Soundness, per fact part")
    add("")
    add(f"Every admitted dependency unit with facts, in every configuration, compared with "
        f"the producer's facts for its release under every profile that produced them: "
        f"{s['comparisons']} comparisons, both sides named by release identity. "
        "`apply` is the candidate rule (cargo-producer-apply-v1: equal interface-projected "
        "keys). `exact` is equal exact keys. `shallow` is reported only: every check but "
        "`A7 dependency contexts`.")
    add("")
    add("| Rule | Part | applicable, equal | applicable, different | inapplicable, equal | "
        "inapplicable, different |")
    add("| --- | --- | ---: | ---: | ---: | ---: |")
    for rule, parts in s["table"].items():
        for part, c in parts.items():
            add(f"| {rule} | {part} | {c.get('applicable_equal', 0)} | "
                f"**{c.get('applicable_different', 0)}** | {c.get('inapplicable_equal', 0)} | "
                f"{c.get('inapplicable_different', 0)} |")
    add("")
    add(f"- Soundness failures of the candidate rule (applicable, some part different): "
        f"**{s['failure_count']}**.")
    for f in s["failures"][:10]:
        add(f"  - {f['run']} `{f['release']}` under `{f['profile']}`: parts "
            f"{[p for p, e in f['parts'].items() if not e]}")
    add(f"- Comparisons where the check decomposition disagrees with key equality: "
        f"{s['inconsistent']} (a harness self-check; must be 0).")
    add("")
    add("| Profile | Comparisons | All parts equal | Applicable | Equal exact keys |")
    add("| --- | ---: | ---: | ---: | ---: |")
    for pid, v in s["by_profile"].items():
        add(f"| `{pid}` | {v['comparisons']} | {v['all_parts_equal']} | {v['applicable']} | "
            f"{v['exact_equal_keys']} |")
    add("")
    add("### Why producer facts differ")
    add("")
    for scope, c in s["causes"].items():
        add(f"**{scope}** ({c['differing']} differing comparisons; unexplained by any check: "
            f"{c['unexplained']}):")
        add("")
        add("| Cause | involved | sole cause |")
        add("| --- | ---: | ---: |")
        for cause, n in c["involved"].items():
            add(f"| {cause} | {n} | {c['sole'].get(cause, 0)} |")
        add("")
    add("Checks that fail although every part is equal (how loose the rule is): " +
        ", ".join(f"{k} {v}" for k, v in s["checks_failing_on_equal_facts"].items()) + ".")
    add("")

    add("## Correctness")
    add("")
    mm = sum(r["candidates"][n]["answer_mismatches"] for r in ok for n in names)
    nq = sum(len(r["candidates"]) for r in ok)
    add(f"- Answer mismatches (release-identity answers, store vs local, every sampled query "
        f"for partial answers): **{mm}** across {', '.join(names)}.")
    add(f"- Covered units whose producer facts differ from local: "
        f"**{len(result['mismatches'])}**.")
    add(f"- Build-script outputs: {result['producer_bk_runs']} producer build-script runs "
        f"keyed (build-script-run-v1); collisions or reuse with different outputs: "
        f"**{len(result['build_script_mismatches'])}**.")
    for b in result["build_script_mismatches"][:10]:
        add(f"  - `{b['package']['name']}@{b['package']['version']}` "
            f"{b.get('run') or ''} {b.get('producer') or b.get('runs')}")
    add("")

    add("## Client cost")
    add("")
    x0 = [r["candidates"][names[0]] for r in ok]
    comp_keys = ["build_script_rustc_cpu_s", "build_script_run_wall_s", "planning_cpu_s",
                 "key_computation_cpu_s", "applicability_cpu_s", "verification_cpu_s"]
    add("Median CPU seconds per configuration (build-script runs are Cargo's wall seconds):")
    add("")
    add("| " + " | ".join(comp_keys) + " | total | share of baseline |")
    add("| " + " | ".join("---:" for _ in comp_keys) + " | ---: | ---: |")
    add("| " + " | ".join(_f(_med([x["work"]["context_components"][k] for x in x0]), 3)
                          for k in comp_keys)
        + f" | {_f(_med([x['work']['context_establishment_cpu_s'] for x in x0]))} | "
        f"{_pct(_med([x['work']['context_establishment_share'] for x in x0]))} |")
    add("")
    add(f"Build-script runs: {sum(r['build_script_runs'] for r in ok)} in all configurations, "
        f"{sum(r['build_script_runs_registry'] for r in ok)} from registry packages, "
        f"{sum(r['build_script_runs_covered'] for r in ok)} with a producer run of equal key "
        f"(outputs fetched instead of compiling and running the script).")
    add("")
    add(f"Fetched per configuration (median / max KiB): manifests "
        f"{_kib(_med([r['manifest_bytes'] for r in ok]))} / "
        f"{_kib(max(r['manifest_bytes'] for r in ok))}, facts "
        f"{_kib(_med([r['facts_bytes'] for r in ok]))} / "
        f"{_kib(max(r['facts_bytes'] for r in ok))}, OUT_DIR "
        f"{_kib(_med([r['out_dir_bytes_fetched'] for r in ok]))} / "
        f"{_kib(max(r['out_dir_bytes_fetched'] for r in ok))}.")
    add("")
    add("| Operation | Warm p95 ms | Cold p50 ms | Cold p95 ms | n |")
    add("| --- | ---: | ---: | ---: | ---: |")
    for op, v in result["latency"].items():
        add(f"| {op} | {_f(v['warm']['p95_ms'], 3)} | {_f(v['cold']['p50_ms'], 1)} | "
            f"{_f(v['cold']['p95_ms'], 1)} | {v['cold']['n']} |")
    add("")
    avoided = [x["work"]["declaration"]["avoided_cpu_s"] for x in x0]
    add(f"Avoided CPU per configuration (declaration baseline): median "
        f"{_f(_med(avoided))} s; positive in {sum(1 for a in avoided if a > 0)} of "
        f"{len(avoided)} configurations.")
    add("")

    add("## Producer cost")
    add("")
    add(f"- Runs: {prod['runs']} ({prod['releases']} releases × {len(plan['profiles'])} "
        f"profiles); status:")
    for k, v in prod["status"].items():
        add(f"  - {k}: {v}")
    add(f"- Plan (resolution and fetch, `make build`): " +
        ", ".join(f"{k} {v}" for k, v in sorted(plan["plan_status"].items())))
    add(f"- CPU: {_f(prod['cpu_s_total'], 0)} s in compiler invocations and build-script runs "
        f"({_f(prod['cargo_cpu_s_total'], 0)} s including Cargo and the harness wrappers). "
        f"Per producer run median {_f(prod['per_run_cpu_s']['median'])} s, p95 "
        f"{_f(prod['per_run_cpu_s']['p95'])} s, max {_f(prod['per_run_cpu_s']['max'])} s. Per "
        f"release (all profiles) median {_f(prod['per_release_cpu_s']['median'])} s, mean "
        f"{_f(prod['per_release_cpu_s']['mean'])} s, max {_f(prod['per_release_cpu_s']['max'])} s.")
    add("- Per profile CPU s: " + ", ".join(f"`{k}` {_f(v, 0)}"
                                            for k, v in prod["per_profile_cpu_s"].items()))
    add(f"- Store: facts {prod['facts_zst_bytes_total'] / 2**20:.1f} MiB (median "
        f"{_kib(prod['facts_zst_bytes_per_ok_run']['median'])} KiB per release and profile, mean "
        f"{_kib(prod['facts_zst_bytes_per_ok_run']['mean'])} KiB), manifests "
        f"{prod['manifest_zst_bytes_total'] / 2**10:.0f} KiB (median "
        f"{_f(prod['manifest_zst_bytes_median'], 0)} B).")
    sc = result["scale"]
    add(f"- Ecosystem scale, every published version of the {sc['crates']} closure crates: "
        f"{sc['published_versions']} versions ({sc['non_yanked_versions']} not yanked), about "
        f"{_f(sc['core_hours'], 0)} core-hours and {sc['store_bytes'] / 2**30:.1f} GiB. Basis: "
        f"{sc['basis']}. Largest: " +
        ", ".join(f"{x['crate']} ({x['versions']} versions)" for x in sc["largest"]) + ".")
    med_avoided = _med(avoided)
    if med_avoided and med_avoided > 0:
        add(f"- At the median avoided {_f(med_avoided)} CPU s per configuration, this "
            f"corpus' producer CPU amortizes after about "
            f"{prod['cpu_s_total'] / med_avoided:,.0f} consumer configuration runs.")
    else:
        add("- Avoided work is not positive at the median, so producer CPU never amortizes "
            "on this corpus.")
    add("- crates.io-wide (docs.rs scale): unmeasured. Neither index.crates.io nor "
        "static.crates.io lists all crates or versions without the full database dump, and "
        "the crates.io API is outside this harness's allowed hosts.")
    d = result["docsrs"]
    add(f"- docs.rs is not this producer: it passes `--cfg docsrs` and the features in "
        f"`[package.metadata.docs.rs]`. {d['cfg_docsrs']} of {d['releases']} releases name "
        f"`docsrs` in their sources and {d['metadata_docs_rs']} carry that metadata, so "
        "docs.rs output would differ from a consumer's build for them.")
    add("")

    add("## Per configuration")
    add("")
    add("| Run | Dep units | Covered | Decl q | Prefix q | Refs q | Prefix q (partial) | "
        "Refs q (partial) | Avoided | Context est. | Fetched KiB |")
    add("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for r in result["runs"]:
        if r["status"] != "ok":
            add(f"| {r['run']} | failed | | | | | | | | | |")
            continue
        a = r["candidates"][names[0]]
        p = r["candidates"][names[-1]]
        add(f"| {r['run']} | {r['dependency_doc_units']} | {_pct(a['unit_coverage'])} | "
            f"{_pct(a['query_coverage']['declaration'])} | {_pct(a['query_coverage']['prefix'])} | "
            f"{_pct(a['query_coverage']['references'])} | {_pct(p['query_coverage']['prefix'])} | "
            f"{_pct(p['query_coverage']['references'])} | "
            f"{_pct(a['work']['declaration']['avoided_share'])} | "
            f"{_pct(a['work']['context_establishment_share'])} | "
            f"{a['fetched_bytes'] / 1024:.0f} |")
    add("")
    add("## Limitations")
    add("")
    for item in LIMITATIONS:
        add(f"- {item}")
    add("")
    return "\n".join(lines)


LIMITATIONS = [
    "The producer is simulated on the evaluation host: one machine, one toolchain, and "
    "the same CARGO_HOME source tree as the consumers. Cross-target builds that need a C "
    "toolchain fail and stay failed.",
    "publish-time-max-v1 uses Cargo's own `--publish-time` resolution, which never selects "
    "a yanked version. A release whose dependencies were all yanked later cannot be "
    "resolved by a backfill today, although a job at publish time could have; such "
    "releases are recorded as failed.",
    "Only two feature profiles are produced (default, all features). Other feature "
    "combinations, which unification in consumers produces, are not produced.",
    "Facts are compared and queries answered in release-identity form. A client maps "
    "identities back to its own instances through the extern edges its rule checked; "
    "that mapping is not timed.",
    "Producer CPU is measured per release from cold (no cache shared between releases), "
    "like an isolated docs.rs build. A producer that caches dependency builds would spend "
    "less; that is not measured.",
    "The ecosystem-scale estimate assumes a crate's measured per-release cost holds for "
    "all its versions.",
    "Producer signatures, transfer over a network and refresh are not modeled.",
]
