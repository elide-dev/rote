"""Gate evaluation and report.md."""

from . import common

ECO = {"rust": "Rust", "jvm": "JVM", "ts": "TypeScript"}


def gate(out, cfg):
    g, gp = cfg["gates"], cfg["network_model"]["gate_profiles"]
    res = {}
    shares = [r["share_of_baseline"] for e in out["establish"].values() for r in e["configs"]
              if r["share_of_baseline"] is not None]
    res["context establishment share"] = {"value": max(shares), "threshold": g["max_context_establishment_share"],
                                          "pass": max(shares) <= g["max_context_establishment_share"]}
    t3 = max(r["tier3_cpu_s_per_500_releases"] for e in out["manifests"].values() for r in e)
    res["tier-3 CPU s per 500 releases"] = {"value": t3, "threshold": g["max_tier3_cpu_s_per_500_releases"],
                                            "pass": t3 <= g["max_tier3_cpu_s_per_500_releases"]}
    viol = sum(sum(e["audit"]["violations"].values()) for e in out["establish"].values())
    res["dependency files opened / processes"] = {"value": viol, "threshold": 0, "pass": viol == 0}
    mism = sum(sum(q["mismatches"].values()) for q in out["queries"].values())
    res["answer mismatches"] = {"value": mism, "threshold": 0, "pass": mism == 0}
    for prof in gp:
        for mode, key in (("tier3", "max_cold_p95_ms_tier3"), ("cached", "max_cold_p95_ms_cached_manifest")):
            worst = max(q["latency"][prof][op][mode]["p95"] for q in out["queries"].values()
                        for op in q["latency"][prof])
            res[f"cold p95 {mode} @{prof}"] = {"value": worst, "threshold": g[key], "pass": worst <= g[key]}
    return res


def f(x, d=2):
    if x is None:
        return "—"
    if isinstance(x, float):
        return f"{x:.{d}f}"
    return str(x)


def render(out, cfg, gt, run_id):
    L = []
    add = L.append
    status = "UNSCORED (contract evaluation-v1 is a draft)" if cfg["status"] == "draft" else "scored"
    env = out["environment"]
    add(f"# Experiment 13 — closure vector: run {run_id}\n")
    add(f"**{status}.** Commit `{(env.get('commit') or '')[:12]}`"
        f"{' (dirty tree)' if env.get('dirty') else ''}; Python {env['python']}; {env['platform']}; "
        f"run wall {out['run_wall_s']:.0f} s.\n")
    add("## Gates\n")
    add("| Gate | Value | Threshold | |")
    add("| --- | ---: | ---: | --- |")
    for k, v in gt.items():
        add(f"| {k} | {f(v['value'], 3)} | {f(v['threshold'])} | {'pass' if v['pass'] else '**FAIL**'} |")
    add("")
    add("## Lock-only context establishment\n")
    add("| Ecosystem | Configs | Exact | CPU median (max) ms | of which table load | Share of 00 baseline, max | "
        "Share of 00's context establishment, median | Audit violations |")
    add("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for eco, e in out["establish"].items():
        rows = e["configs"]
        cpu = [r["cpu_s"] * 1000 for r in rows]
        add(f"| {ECO[eco]} | {len(rows)} | {sum(1 for r in rows if r['compare']['exact'])} | "
            f"{f(common.median(cpu), 1)} ({f(max(cpu), 1)}) | "
            f"{f(common.median([r['table_load_cpu_s'] * 1000 for r in rows]), 1)} | "
            f"{f(max(r['share_of_baseline'] or 0 for r in rows), 4)} | "
            f"{f(common.median([r['share_of_00_context'] for r in rows if r['share_of_00_context']]), 4)} | "
            f"{sum(e['audit']['violations'].values())} |")
    add("")
    for eco, e in out["establish"].items():
        bad = [r for r in e["configs"] if not r["compare"]["exact"]]
        if bad:
            add(f"- {ECO[eco]} configurations not exact: " + "; ".join(
                f"{r['config']} ({_why(eco, r['compare'])})" for r in bad[:12]))
    if "rust" in out["establish"]:
        bo, miss = {}, 0
        for r in out["establish"]["rust"]["configs"]:
            for k, v in r["compare"]["build_outputs"].items():
                bo[k] = bo.get(k, 0) + v
        add(f"- Rust build-script outputs from the producer table, units matched to 00's plan: "
            f"{bo.get('hit_equal', 0)} equal, {bo.get('hit_different', 0)} different, "
            f"{bo.get('miss', 0)} misses (no producer run at the consumer's release/platform/features).")
    if "ts" in out["establish"]:
        mk = [r["compare"].get("merge_key_equals_11") for r in out["establish"]["ts"]["configs"]]
        add(f"- TypeScript global merge key equal to experiment 11's: {sum(1 for x in mk if x)} of {len(mk)}.")
    if "jvm" in out["establish"]:
        mv = [r for r in out["establish"]["jvm"]["configs"] if r.get("resolver") == "maven"]
        if mv:
            add(f"- Maven has no lockfile: {len(mv)} configurations read 00's committed resolution "
                f"(`maven-lock.json`). Its one-time cost, cached by build-file digest, is 00's offline "
                f"resolution: median {f(common.median([r['baseline_context_cpu_s'] for r in mv]), 1)} CPU-s "
                f"(not charged above).")
    add("")
    add("## Closure manifests and tier-3 assembly\n")
    add("| Ecosystem | Instances median (max) | Manifest KiB median (max) | Merged name pages KiB median | "
        "Open CPU ms median | Tier-3 batch KiB median | Tier-3 CPU ms median (max) | CPU s / 500 releases, max |")
    add("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for eco, rows in out["manifests"].items():
        add(f"| {ECO[eco]} | {f(common.median([r['instances'] for r in rows]))} ({max(r['instances'] for r in rows)}) | "
            f"{f(common.median([r['manifest_bytes'] / 1024 for r in rows]), 0)} "
            f"({f(max(r['manifest_bytes'] / 1024 for r in rows), 0)}) | "
            f"{f(common.median([r['name_bytes'] / 1024 for r in rows]), 0)} | "
            f"{f(common.median([r['open_cpu_s'] * 1000 for r in rows]), 1)} | "
            f"{f(common.median([r['batch_bytes'] / 1024 for r in rows]), 0)} | "
            f"{f(common.median([r['tier3_cpu_s'] * 1000 for r in rows]), 1)} "
            f"({f(max(r['tier3_cpu_s'] * 1000 for r in rows), 1)}) | "
            f"{f(max(r['tier3_cpu_s_per_500_releases'] for r in rows), 3)} |")
    add("")
    add("## Cold queries (modeled network)\n")
    for eco, q in out["queries"].items():
        add(f"**{ECO[eco]}**: {q['answered']} of {q['captured']} captured queries answered by both paths, "
            f"mismatches {q['mismatches'] or 0}; {q['timed']} timed cold.\n")
    profs = [p["name"] for p in cfg["network_model"]["profiles"]]
    add("p95 ms per operation (cached manifest / tier 1 / tier 3 / tier 3 lazy):\n")
    add("| Ecosystem | Operation | " + " | ".join(profs) + " | local only (cached / tier 3) |")
    add("| --- | --- | " + " | ".join("---" for _ in profs) + " | --- |")
    for eco, q in out["queries"].items():
        for op in ("declaration", "prefix", "references"):
            if op not in q["latency"].get(profs[0], {}):
                continue
            cells = []
            for p in profs:
                d = q["latency"][p][op]
                cells.append(" / ".join(f(d[m]["p95"], 1) for m in ("cached", "tier1", "tier3", "tier3_lazy")))
            loc = q["latency"]["local"][op]
            add(f"| {ECO[eco]} | {op} | " + " | ".join(cells) +
                f" | {f(loc['cached']['p95'], 2)} / {f(loc['tier3']['p95'], 2)} |")
    add("")
    add("## Subtree sharing and tiers\n")
    add("Corpus (00's configurations; each project's configurations share a lockfile):\n")
    _sharing_table(add, out["corpus_dag"])
    if out.get("sample"):
        add("\nReal lockfile sample (corpus/lockfiles-v1.toml):\n")
        _sharing_table(add, out["sample"])
        s = out["sample"]
        add("")
        add(f"- Store misses (releases with no facts in the store): Rust "
            f"{f(1 - s['rust']['store_hit_fraction'], 3)}, npm {f(1 - s['npm']['store_hit_fraction'], 3)}, "
            f"Gradle {f(1 - s['gradle']['store_hit_fraction'], 3)} of locked releases.")
        add(f"- Rust: {s['rust']['units']} units established lock-only, "
            f"{s['rust']['units_with_inferred_manifest']} with inferred manifest facts; "
            f"{len(s['rust']['lock_only_failures'])} locks failed.")
    add("")
    add("Tier labels in arrival order: tier 1 = same lock key seen; tier 2 = at least half of the "
        "lock's nodes cached; tier 3 partial = some cached; tier 3 = none (a reporting convention, "
        "not a gate).\n")
    return "\n".join(L) + "\n"


def _sharing_table(add, d):
    add("| Ecosystem | Locks | Unique nodes | Nodes / lock median | Nodes shared with another project, median "
        "(p10–p90) | Releases shared, median | Tiers in order | Node hit in order, median | Node hit vs corpus cache, median |")
    add("| --- | ---: | ---: | ---: | --- | ---: | --- | ---: | ---: |")
    for eco, s in d.items():
        if not s:
            continue
        o = s["node_shared_other_project"]
        add(f"| {eco} | {s['locks']} | {s['unique_nodes']} | {f(s['nodes_per_lock']['median'], 0)} | "
            f"{f(o['median'])} ({f(o['p10'])}–{f(o['p90'])}) | {f(s['release_shared_other_project']['median'])} | "
            f"{', '.join(f'{k} {v}' for k, v in sorted(s['tiers_in_order'].items()))} | "
            f"{f(s['node_hit_fraction_in_order']['median'])} | "
            f"{f((s.get('node_hit_vs_corpus_cache') or {}).get('median'))} |")


def _why(eco, c):
    if eco == "rust":
        return f"{c['n_missing']} missing, {c['n_extra']} extra units, {c['externs_differ']} extern sets differ"
    if eco == "jvm":
        return ", ".join(f"{k} {v}" for k, v in c["fields_differ"].items() if v) or \
            f"{c['n_missing']} missing, {c['n_extra']} extra"
    parts = [f"{k} {v}" for k, v in c["fields_differ"].items() if v and k != "externs_by_path"]
    if c["n_missing"] or c["n_extra"]:
        parts.append(f"{c['n_missing']} missing {c['missing'][:2]}, {c['n_extra']} extra {c['extra'][:2]}")
    return ", ".join(parts)
