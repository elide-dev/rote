"""Markdown report from a run summary."""

from collections import Counter

NAMES = {"rust": "Rust (crates.io)", "jvm": "JVM (Maven Central)", "ts": "TypeScript (npm)"}


def pct(x):
    return "n/a" if x is None else f"{100 * x:.1f}%"


def render(summary, rows):
    cfg = summary["config"]
    g = cfg["gate"]
    lines = [f"# Experiment 10 — context factoring: {summary['run']}", ""]
    scored = summary["scored"]
    lines += [f"**{'SCORED' if scored else 'UNSCORED'}**: contract `{cfg['revision']}` is "
              f"`{cfg['status']}`. Gate (plan section 5): >= {pct(g['invariant_min'])} of "
              f"identities context-invariant in {g['invariant_form']} form, and >= "
              f"{pct(g['explained_min'])} of the rest explained by "
              f"{', '.join(g['explained_categories'])}.", ""]
    env = summary["environment"]
    res = summary["resources"]
    lines += [f"Commit `{env['commit'][:12]}`{' (dirty)' if env['dirty'] else ''}, Python "
              f"{env['python']}, {env['platform']}, {env['workers']} workers. Wall "
              f"{res['wall_s']:.0f} s, CPU {res['cpu_s']:.0f} s, worker peak RSS "
              f"{res['worker_peak_rss_mib']:.0f} MiB.", ""]

    lines += ["## Gate", "",
              "| Ecosystem | Scope | Identities | Invariant (raw) | Invariant (slot) | "
              "Invariant or presence-only | Varying | Explained | Explained without "
              "elimination | Type-dependent unbounded | Verdict |",
              "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |"]
    for name, eco in summary["ecosystems"].items():
        for scope, r in eco["gate"].items():
            if r["pass"] is None:
                verdict = "n/a (no identities)"
            else:
                verdict = ("pass" if r["pass"] else "fail") + ("" if scored else " (unscored)")
            lines.append(f"| {NAMES[name]} | {scope} | {r['identities']:,} | "
                         f"{pct(r['raw_invariant_share'])} | {pct(r['invariant_share'])} | "
                         f"{pct(r.get('invariant_or_presence_only_share'))} | "
                         f"{r['varying']:,} | {pct(r['explained_share'])} | "
                         f"{pct(r.get('explained_share_without_elimination'))} | "
                         f"{r['type_dependent_unbounded']:,} | {verdict} |")
    lines.append("")

    for name, eco in summary["ecosystems"].items():
        lines += [f"## {NAMES[name]}", "",
                  f"{eco['releases']} releases seen under >= 2 contexts; {eco['contexts']} "
                  f"(release, context) pairs ({', '.join(f'{k} {v}' for k, v in sorted(eco['sides'].items()))}). "
                  f"{len(eco['skipped_releases'])} releases under one context only. "
                  f"Input digest `{eco['input_digest'][:16]}`.", ""]
        pr = eco["per_release"]
        lines += ["Release-weighted (each release once): " + "; ".join(
            f"{k}: median invariant share {pct(v['median_invariant_share'])}, "
            f"{v['releases_at_or_above_min']}/{v['releases']} releases at or above "
            f"{pct(g['invariant_min'])}" for k, v in pr.items() if k != "top_varying") + ".",
            "", "Varying identities are concentrated: " + ", ".join(
                f"`{t['release']}` {t['varying']:,} ({pct(t['share'])})"
                for t in pr["top_varying"][:6]) + ".", ""]
        if eco["set_aside"]:
            c = Counter(s["reason"] for s in eco["set_aside"])
            lines += ["Set aside before factoring (extractor artifacts): " +
                      "; ".join(f"{n} × {k}" for k, n in c.most_common()) + ".", ""]
        if eco["normalized"]:
            lines += ["Normalized (extractor artifacts): " +
                      "; ".join(f"{k}: {v}" for k, v in eco["normalized"].items()) + ".", ""]
        lines += ["| Part | Identities | Raw invariant | Slot invariant only | Varying | "
                  "Presence only | Ambiguous attribution |",
                  "| --- | ---: | ---: | ---: | ---: | ---: | ---: |"]
        for p, s in eco["parts"].items():
            n = s["identities"] or 1
            lines.append(f"| {p} | {s['identities']:,} | {pct(s['invariant'] / n)} | "
                         f"{pct(s['slot_invariant'] / n)} | {s['varying']:,} "
                         f"({pct(s['varying'] / n)}) | {s['presence_only']:,} | "
                         f"{s['ambiguous']:,} |")
        st = eco.get("reference_sites") or {}
        if st.get("sites"):
            d = st.get("sites whose symbolic target differs between contexts", 0)
            a = st.get("sites absent from some context", 0)
            lines += ["", f"Reference sites (file, line, column, length): {st['sites']:,}; "
                      f"absent from some context {a:,} ({pct(a / st['sites'])}); symbolic "
                      f"target differs between contexts where present {d:,} "
                      f"({pct(d / st['sites'])}). Edge identities include the target, so "
                      "every varying edge is presence-only by construction; this is the "
                      "site-level view."]
        lines += ["", "Causes of varying identities (category / explaining dimension):", "",
                  "| Part | Category | Dimension | Identities |", "| --- | --- | --- | ---: |"]
        for p, s in eco["parts"].items():
            for k, v in list(s["causes"].items())[:12]:
                c, _, l = k.partition(" / ")
                lines.append(f"| {p} | {c} | {_short(l)} | {v:,} |")
            if len(s["causes"]) > 12:
                rest = sum(list(s["causes"].values())[12:])
                lines.append(f"| {p} | (other {len(s['causes']) - 12} causes) | | {rest:,} |")
        lines += ["", "### Dependency edges by syntax (all classes)", "",
                  "| Syntax | Edges | Invariant | Version-varying | Other varying |",
                  "| --- | ---: | ---: | ---: | ---: |"]
        for syn, d in eco["dependency edges"].items():
            other = d["edges"] - d.get("invariant", 0) - d.get("version-varying", 0)
            lines.append(f"| {syn} | {d['edges']:,} | {d.get('invariant', 0):,} | "
                         f"{d.get('version-varying', 0):,} | {other:,} |")
        lines += ["", "### Witness sizing (edges whose target varies by dependency release)", "",
                  "| Syntax | Edges | Target items | Lower bound (items/edge) | Item found | "
                  "Digest equal across bound versions | Digest differs | Not found | "
                  "< 2 bound versions with facts | No shared target | No exact version |",
                  "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"]
        for syn, w in eco["witness"].items():
            lines.append(f"| {syn} | {w['edges']:,} | {w['distinct target items']:,} | "
                         f"{w['witness lower bound (items per edge)'] or 'n/a'} | "
                         f"{w.get('witness item digest equal across the versions bound', 0) + w.get('witness item digest differs across the versions bound', 0):,} | "
                         f"{w.get('witness item digest equal across the versions bound', 0):,} | "
                         f"{w.get('witness item digest differs across the versions bound', 0):,} | "
                         f"{w.get('witness item not found in the dependency' + chr(39) + 's facts', 0):,} | "
                         f"{w.get('fewer than 2 bound versions have facts in the data', 0):,} | "
                         f"{w.get('bound versions share no group (target) with the item', 0):,} | "
                         f"{w.get('no exact version (html_root_url)', 0):,} |")
        ic = eco["interface classes"]
        pw = eco["pairwise"]
        lines += ["", "### Interface classes", "",
                  f"- Dependencies with >= 2 versions in the data: "
                  f"{ic['dependencies with >= 2 versions']}; versions {ic['versions (sum)']}; "
                  f"distinct whole-interface digests {ic['whole-interface classes (sum)']}.",
                  f"- Pairwise (release, dependency) with >= 2 compatible dependency versions "
                  f"in the data: {pw.get('pairs (release, dependency) with >= 2 compatible versions', 0)}; "
                  f"versions {pw.get('compatible dependency versions (sum)', 0)}; witness classes "
                  f"{pw.get('witness classes (sum)', 0)}; pairs collapsing to one class "
                  f"{pw.get('pairs collapsing to 1 class', 0)}.", ""]
        if pw.get("largest"):
            lines += ["| Release | Dependency | Versions | Classes | Witnessed items |",
                      "| --- | --- | ---: | ---: | ---: |"]
            for p in pw["largest"][:8]:
                lines.append(f"| {p['release']} | {p['dependency']} | {p['versions']} | "
                             f"{p['classes']} | {p['witnessed items']} |")
            lines.append("")
        ex = _examples(rows.get(name, []), ("unexplained", "confounded", "generated",
                                            "environment", "other", "artifact"))
        if ex:
            lines += ["### Examples of facts not explained", ""]
            for e in ex:
                lines.append(f"- {e}")
            lines.append("")
    return "\n".join(lines) + "\n"


def _short(s, n=60):
    return s if len(s) <= n else s[:n - 1] + "…"


def _examples(rows, cats, per=4):
    out, seen = [], Counter()
    for r in rows:
        for e in r["examples"]:
            if e["category"] in cats and seen[e["category"]] < per:
                seen[e["category"]] += 1
                x = e["examples"][0]
                out.append(f"`{r['release']}` {e['part']} — {e['category']} ({e['label']}): "
                           f"`{x['identity'][:140]}`; present in {len(x['present_in'])}, "
                           f"absent in {len(x['absent_in'])}, {x['distinct_values']} distinct values")
    return out
