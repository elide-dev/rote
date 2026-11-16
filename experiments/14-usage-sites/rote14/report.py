"""Aggregation, gate evaluation and report.md."""

from collections import Counter, defaultdict

from .common import median, pct


def kib(x):
    return "—" if x is None else f"{x / 1024:.1f}"


def f(x, d=2):
    return "—" if x is None else f"{x:.{d}f}"


def latency_ms(row, prof):
    return 1000 * row["cold_s"] + row["rounds"] * prof["rtt_ms"] + \
        row["bytes"] * 8 / (prof["mbit_s"] * 1e6) * 1000


def aggregate(eco, res, cfg):
    rows, configs = res["rows"], res["configs"]
    profiles = cfg["network_model"]["profiles"]
    out = {"queries": len(rows), "configurations": len(configs), "by_kind": {}}
    kinds = sorted({r["kind"] for r in rows})
    for kind in ["all"] + kinds:
        rs = [r for r in rows if kind == "all" or r["kind"] == kind]
        if not rs:
            continue
        s = Counter()
        causes = Counter()
        for r in rs:
            for k in ("truth", "equal", "wrong", "scope_extra", "redirected", "missed", "pages", "bytes", "fp",
                      "nonmembers", "members", "fp_all", "fp_bloom", "checked", "passed",
                      "filtered_out", "cand_releases", "using_producer", "using_truth",
                      "using_answer", "refused", "scope_missing", "witness_lookups",
                      "table_fetches", "no_outbound"):
                s[k] += r[k]
            causes.update(r["causes"])
        k = {
            "queries": len(rs), **dict(s),
            "complete_equal": sum(1 for r in rs if r["missed"] == 0 and r["wrong"] == 0),
            "with_truth": sum(1 for r in rs if r["truth"]),
            "warm_differs": sum(1 for r in rs if not r["warm_same"]),
            "bound_fraction": s["equal"] / s["truth"] if s["truth"] else None,
            "causes": dict(causes.most_common()),
            "pages_p50": median([r["pages"] for r in rs]), "pages_p95": pct([r["pages"] for r in rs], .95),
            "pages_max": max(r["pages"] for r in rs),
            "cand_releases_p50": median([r["cand_releases"] for r in rs]),
            "cand_releases_max": max(r["cand_releases"] for r in rs),
            "using_truth_p50": median([r["using_truth"] for r in rs]),
            "using_truth_max": max(r["using_truth"] for r in rs),
            "bytes_p50": median([r["bytes"] for r in rs]), "bytes_p95": pct([r["bytes"] for r in rs], .95),
            "rounds": dict(Counter(r["rounds"] for r in rs)),
            "cold_ms_p50": 1000 * median([r["cold_s"] for r in rs]),
            "cold_ms_p95": 1000 * pct([r["cold_s"] for r in rs], .95),
            "warm_ms_p50": 1000 * median([r["warm_s"] for r in rs]),
            "warm_ms_p95": 1000 * pct([r["warm_s"] for r in rs], .95),
            "fp_rate_ext": s["fp"] / s["nonmembers"] if s["nonmembers"] else None,
            "fp_rate_all": s["fp_all"] / s["nonmembers"] if s["nonmembers"] else None,
            "fp_rate_bloom": s["fp_bloom"] / s["nonmembers"] if s["nonmembers"] else None,
            # Filtered pages (keys naming another release): at most one per query key in
            # a release that holds the key (member) or whose filter gave a false positive.
            "pages_over_using_plus_fp": sum(
                1 for r in rs if r["pages_filtered"] > r["keys_max"] * (r["members"] + r["fp"])),
            "pages_filtered": sum(r["pages_filtered"] for r in rs),
            "pages_own": sum(r["pages_own"] for r in rs),
            "modeled_ms": {p["name"]: {"p50": median([latency_ms(r, p) for r in rs]),
                                       "p95": pct([latency_ms(r, p) for r in rs], .95)}
                           for p in profiles},
        }
        # Pages vs using releases: the plan gate, per query.
        k["pages_per_using"] = (s["pages"] / s["using_producer"]) if s["using_producer"] else None
        k["pages_no_filter"] = s["cand_releases"]
        if any("own" in r for r in rs):
            o = Counter()
            for r in rs:
                if "own" in r:
                    o.update(r["own"])
                    o["queries"] += 1
                    o["queries_with_own_truth"] += bool(r["own"]["truth"])
            k["own"] = dict(o)
        out["by_kind"][kind] = k
    # Proportionality: pages against using releases, binned.
    bins = defaultdict(list)
    for r in rows:
        u = r["using_producer"]
        b = "0" if u == 0 else "1" if u == 1 else "2-3" if u <= 3 else "4-9" if u <= 9 else "10+"
        bins[b].append(r)
    out["proportionality"] = {b: {"queries": len(v),
                                  "pages_mean": sum(r["pages"] for r in v) / len(v),
                                  "cand_releases_mean": sum(r["cand_releases"] for r in v) / len(v),
                                  "using_truth_mean": sum(r["using_truth"] for r in v) / len(v)}
                              for b, v in sorted(bins.items())}
    out["configs"] = {
        "link_cpu_s_median": median([c["link_cpu_s"] for c in configs]),
        "link_cpu_s_max": max(c["link_cpu_s"] for c in configs),
        "outbound_manifest_bytes_median": median([c["outbound_manifest_bytes"] for c in configs]),
        "outbound_manifest_bytes_max": max(c["outbound_manifest_bytes"] for c in configs),
        "filter_bytes_median": median([c["filter_bytes"] for c in configs]),
        "filter_bytes_max": max(c["filter_bytes"] for c in configs),
        "closure_manifest_13_bytes_median": median([c["closure_manifest_13_bytes"] for c in configs
                                                    if c["closure_manifest_13_bytes"]] or [0]),
        "releases_median": median([c["releases"] for c in configs]),
        "releases_without_outbound": sum(c["releases_without_outbound"] for c in configs),
        "client_opens": sum(c["client_opens"] for c in configs),
        "audit_violations": sum(sum(c["audit_violations"].values()) for c in configs),
        "witness_lookups": sum(c["witness_lookups"] for c in configs),
        "pairwise_tables_fetched": sum(sum(c["pairwise_tables_fetched"].values()) for c in configs),
        "own_index_configs": sum(1 for c in configs if c["own_index"]),
    }
    out["synthetic_fp"] = res["synthetic_fp"]
    out["build"] = res["build"]
    out["excluded12"] = res["excluded12"]
    return out


def gates(summary, cfg):
    g = cfg["gates"]
    rows = []
    for eco, s in summary["ecosystems"].items():
        a = s["by_kind"]["all"]
        rows.append({"ecosystem": eco, "gate": "wrong occurrences", "limit": g["max_wrong_occurrences"],
                     "value": a["wrong"], "pass": a["wrong"] <= g["max_wrong_occurrences"]})
        v = s["configs"]["audit_violations"]
        rows.append({"ecosystem": eco, "gate": "dependency files opened / processes",
                     "limit": g["max_dependency_files_opened"], "value": v,
                     "pass": v <= g["max_dependency_files_opened"]})
        fn = summary["check"].get(eco, {}).get("filter_false_negatives")
        rows.append({"ecosystem": eco, "gate": "filter false negatives",
                     "limit": g["max_filter_false_negatives"], "value": fn,
                     "pass": fn is not None and fn <= g["max_filter_false_negatives"]})
        rows.append({"ecosystem": eco, "gate": "queries fetching beyond using releases + FP",
                     "limit": g["max_pages_over_using_plus_fp"], "value": a["pages_over_using_plus_fp"],
                     "pass": a["pages_over_using_plus_fp"] <= g["max_pages_over_using_plus_fp"]})
    return rows


def render(summary, cfg):
    L = []
    s_ = summary
    L.append(f"# Experiment 14 — cross-library usage sites: run {s_['run']}\n")
    L.append(f"**{'SCORED' if s_['scored'] else 'UNSCORED'}** (contract {s_['config']['revision']}, "
             f"status {s_['config']['status']}). Commit {s_['environment']['commit'][:12]}"
             f"{' (dirty tree)' if s_['environment']['dirty'] else ''}; 11 pinned at "
             f"{s_['l11']['pin'][:12]}. Wall {s_['resources']['wall_s']:.0f} s, "
             f"CPU {s_['resources']['cpu_s']:.0f} s.\n")
    L.append("## Gates\n")
    L.append("| Ecosystem | Gate | Limit | Value | Pass |")
    L.append("| --- | --- | ---: | ---: | --- |")
    for g in s_["gates"]:
        L.append(f"| {g['ecosystem']} | {g['gate']} | {g['limit']} | {g['value']} | "
                 f"{'pass' if g['pass'] else '**fail**'} |")
    L.append("\n## Answers against ground truth\n")
    L.append("| Ecosystem | Kind | Queries | Truth occ. | Equal | Wrong | Outside 00 scope, in local facts "
             "| Redirected duplicate install | Missed (unbound) | Complete & equal | Bound fraction |")
    L.append("| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for eco, s in s_["ecosystems"].items():
        for kind, k in s["by_kind"].items():
            L.append(f"| {eco} | {kind} | {k['queries']} | {k['truth']} | {k['equal']} | {k['wrong']} | "
                     f"{k['scope_extra']} | {k['redirected']} | {k['missed']} | {k['complete_equal']} | "
                     f"{f(k['bound_fraction'], 3)} |")
    L.append("\n### Missed occurrences by cause (all kinds)\n")
    for eco, s in s_["ecosystems"].items():
        L.append(f"**{eco}**\n")
        for c, n in list(s["by_kind"]["all"]["causes"].items())[:12]:
            L.append(f"- {n}: {c}")
        L.append("")
    L.append("## Pages fetched against using releases\n")
    L.append("| Ecosystem | Kind | Pages (p50 / p95 / max) | Candidate releases (p50 / max) | "
             "Using releases, truth (p50 / max) | Pages total (D's own / filtered) | Using (producer) total | "
             "No-filter pages total | Pages per using release |")
    L.append("| --- | --- | --- | --- | --- | ---: | ---: | ---: | ---: |")
    for eco, s in s_["ecosystems"].items():
        for kind, k in s["by_kind"].items():
            L.append(f"| {eco} | {kind} | {f(k['pages_p50'], 0)} / {f(k['pages_p95'], 0)} / {k['pages_max']} | "
                     f"{f(k['cand_releases_p50'], 0)} / {k['cand_releases_max']} | "
                     f"{f(k['using_truth_p50'], 0)} / {k['using_truth_max']} | {k['pages']} ({k['pages_own']} / "
                     f"{k['pages_filtered']}) | "
                     f"{k['using_producer']} | {k['pages_no_filter']} | {f(k['pages_per_using'])} |")
    L.append("\nBinned by releases using the target (producer edges under the query keys):\n")
    L.append("| Ecosystem | Using | Queries | Pages, mean | Candidate releases, mean | Using (truth), mean |")
    L.append("| --- | --- | ---: | ---: | ---: | ---: |")
    for eco, s in s_["ecosystems"].items():
        for b, v in s["proportionality"].items():
            L.append(f"| {eco} | {b} | {v['queries']} | {f(v['pages_mean'])} | "
                     f"{f(v['cand_releases_mean'], 1)} | {f(v['using_truth_mean'])} |")
    L.append("\n## Filters\n")
    L.append("| Ecosystem | Keys (ext / all) | xor8 ext bytes (B/key) | xor8 all bytes | Bloom ext bytes | "
             "FP on queries: ext / all / bloom | FP synthetic: ext / all / bloom |")
    L.append("| --- | --- | --- | ---: | ---: | --- | --- |")
    for eco, s in s_["ecosystems"].items():
        t = s["build"]["totals"]
        a = s["by_kind"]["all"]
        sf = s["synthetic_fp"]
        L.append(f"| {eco} | {t['keys_external']} / {t['keys']} | {t['filter_ext']} "
                 f"({t['filter_ext'] / max(1, t['keys_external']):.2f}) | {t['filter_all']} | "
                 f"{t['filter_bloom']} | {a['fp']}/{a['nonmembers']} = {f(100 * (a['fp_rate_ext'] or 0))}% / "
                 f"{f(100 * (a['fp_rate_all'] or 0))}% / {f(100 * (a['fp_rate_bloom'] or 0))}% | "
                 f"{f(100 * sf['ext']['rate'])}% / {f(100 * sf['all']['rate'])}% / "
                 f"{f(100 * sf['bloom']['rate'])}% |")
    L.append("\n## Latency, bytes, round trips (cached closure manifest; 13's network model)\n")
    L.append("| Ecosystem | Kind | Local cold ms (p50 / p95) | Warm ms (p50 / p95) | Bytes (p50 / p95) | "
             "Rounds (count) | lan p95 | broadband p95 | far p95 |")
    L.append("| --- | --- | --- | --- | --- | --- | ---: | ---: | ---: |")
    for eco, s in s_["ecosystems"].items():
        for kind, k in s["by_kind"].items():
            m = k["modeled_ms"]
            L.append(f"| {eco} | {kind} | {f(k['cold_ms_p50'])} / {f(k['cold_ms_p95'])} | "
                     f"{f(k['warm_ms_p50'])} / {f(k['warm_ms_p95'])} | {kib(k['bytes_p50'])} / "
                     f"{kib(k['bytes_p95'])} KiB | {k['rounds']} | {f(m['lan']['p95'], 1)} | "
                     f"{f(m['broadband']['p95'], 1)} | {f(m['far']['p95'], 1)} |")
    L.append("\n## Per configuration (client) and producer side\n")
    L.append("| Ecosystem | Link state CPU-s (median / max) | Outbound manifests + ext filters per closure "
             "(median / max KiB) | 13 closure manifest (median KiB) | Releases w/o outbound | "
             "Client opens / violations | Witness lookups | Pairwise tables fetched |")
    L.append("| --- | --- | --- | ---: | ---: | --- | ---: | ---: |")
    for eco, s in s_["ecosystems"].items():
        c = s["configs"]
        L.append(f"| {eco} | {f(c['link_cpu_s_median'])} / {f(c['link_cpu_s_max'])} | "
                 f"{kib(c['outbound_manifest_bytes_median'] + c['filter_bytes_median'])} / "
                 f"{kib(c['outbound_manifest_bytes_max'] + c['filter_bytes_max'])} | "
                 f"{kib(c['closure_manifest_13_bytes_median'])} | {c['releases_without_outbound']} | "
                 f"{c['client_opens']} / {c['audit_violations']} | {c['witness_lookups']} | "
                 f"{c['pairwise_tables_fetched']} |")
    L.append("\n| Ecosystem | Releases | Edges | Keys | Pages (oversize entries) | Pages zstd MiB | "
             "Outbound manifests KiB | Build CPU-s | Inbound (optional): slots, postings, KiB, CPU-s |")
    L.append("| --- | ---: | ---: | ---: | --- | ---: | ---: | ---: | --- |")
    for eco, s in s_["ecosystems"].items():
        b = s["build"]
        t = b["totals"]
        i = b["inbound"]
        L.append(f"| {eco} | {b['releases']} | {t['edges']} | {t['keys']} | {t['pages']} ({t['oversize']}) | "
                 f"{t['z_bytes'] / 2**20:.1f} | {kib(t['manifest_z'])} | {b['cpu_s']:.0f} | "
                 f"{i['slots']}, {i['postings']}, {kib(i['bytes'])}, {i['cpu_s']:.2f} |")
    L.append("\n## Consumer own code (11/interface)\n")
    for eco, s in s_["ecosystems"].items():
        for kind, k in s["by_kind"].items():
            if "own" in k:
                o = k["own"]
                L.append(f"- {eco} {kind}: {o['queries']} queries in {s['configs']['own_index_configs']} "
                         f"configurations with an own index; {o['queries_with_own_truth']} have own-code "
                         f"uses; own truth {o['truth']}, equal {o['equal']}, wrong {o['wrong']}, "
                         f"missed {o['missed']}.")
    L.append("- Rust, TypeScript, and the JVM's Kotlin consumers: unmeasured (11/interface keeps no "
             "per-reference own-code index for them).")
    L.append("\n## Check (make check)\n")
    for eco, c in s_["check"].items():
        L.append(f"- {eco}: {c}")
    return "\n".join(L) + "\n"
