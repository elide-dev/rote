"""Aggregation, gate evaluation and report.md."""

import statistics
from collections import Counter

from . import common

LABEL = {"rust": "Rust (crates.io)", "jvm": "JVM (Maven Central)", "ts": "TypeScript (npm)"}


def aggregate(name, rows, cfg):
    g = cfg["gate"]
    parts = {}
    unit_causes = Counter()
    examples = []
    n_units = 0
    for r in rows:
        for u in r["units"]:
            n_units += 1
            if u["unit_cause"]:
                unit_causes[u["unit_cause"]] += 1
            for p, res in u["parts"].items():
                a = parts.setdefault(p, {"local": 0, "equal": 0, "different": 0,
                                         "unbound": Counter(), "units": 0, "units_fully_bound": 0,
                                         "units_with_facts": 0, "units_with_facts_fully_bound": 0,
                                         "complete_claims": 0, "complete_violations": 0,
                                         "units_with_differences": 0})
                a["local"] += res["local"]
                a["equal"] += res["equal"]
                a["different"] += res["different"]
                a["unbound"].update(res["unbound"])
                a["units"] += 1
                full = res["equal"] == res["local"] and res["different"] == 0
                a["units_fully_bound"] += full
                if res["local"]:
                    a["units_with_facts"] += 1
                    a["units_with_facts_fully_bound"] += full
                a["complete_claims"] += res["complete"]
                a["complete_violations"] += res["complete_violated"]
                a["units_with_differences"] += res["different"] > 0
                if res["different"] and len(examples) < 12:
                    examples.append({"config": r["config"], "release": u["release"], "part": p,
                                     "examples": res["examples"][:2]})
    for a in parts.values():
        a["fact_coverage"] = a["equal"] / a["local"] if a["local"] else None
        a["unit_coverage"] = a["units_fully_bound"] / a["units"] if a["units"] else None
        a["unbound"] = dict(a["unbound"].most_common())
    cpu = [r["bind_cpu_s"] for r in rows]
    violations = Counter()
    for r in rows:
        violations.update(r["audit_violations"])
    ref_min = g["references_min_rust"] if name == "rust" else g["references_min"]
    different = sum(a["different"] for a in parts.values())
    cviol = sum(a["complete_violations"] for a in parts.values())
    checks = {
        "bound_but_different": {"value": different, "threshold": 0, "pass": different == 0},
        "complete_claims_violated": {"value": cviol, "threshold": 0, "pass": cviol == 0},
        "dependency_units_analysed_on_client": {
            "value": sum(violations.values()), "threshold": 0,
            "pass": not violations},
    }
    for p in ("declarations", "exports"):
        v = (parts.get(p) or {}).get("unit_coverage")
        checks[f"{p}_unit_coverage"] = {"value": v, "threshold": g["items_unit_min"],
                                        "pass": v is not None and v >= g["items_unit_min"]}
    v = (parts.get("references") or {}).get("fact_coverage")
    checks["references_fact_coverage"] = {"value": v, "threshold": ref_min,
                                          "pass": v is not None and v >= ref_min}
    set_aside = Counter(x["reason"] for r in rows for x in r.get("set_aside") or ())
    return {"configs": len(rows), "units": n_units, "set_aside": dict(set_aside), "unit_causes": dict(unit_causes.most_common()),
            "parts": parts, "examples_different": examples,
            "client": {"bind_cpu_s_median": statistics.median(cpu) if cpu else None,
                       "bind_cpu_s_max": max(cpu) if cpu else None,
                       "bind_cpu_s_total": sum(cpu),
                       "bind_wall_s_median": statistics.median(r["bind_wall_s"] for r in rows)
                       if rows else None,
                       "per_config": {r["config"]: round(r["bind_cpu_s"], 3) for r in rows},
                       "opens": sum(r["client_opens"] for r in rows),
                       "audit_violations": dict(violations)},
            "gate": checks,
            "verdict": "pass" if all(c["pass"] for c in checks.values()) else "fail"}


def pct(x):
    return "n/a" if x is None else f"{100 * x:.1f}%"


def render(s):
    out = [f"# Experiment 11 — link binding: {s['run']}", ""]
    if not s["scored"]:
        out += [f"**UNSCORED**: contract `{s['config']['revision']}` is "
                f"`{s['config']['status']}`.", ""]
    e = s["environment"]
    out += [f"Commit `{e['commit'][:12]}`{' (dirty)' if e['dirty'] else ''}, Python {e['python']}, "
            f"{e['platform']}, {e['workers']} workers. Wall {s['resources']['wall_s']:.0f} s, "
            f"CPU {s['resources']['cpu_s']:.0f} s, worker peak RSS "
            f"{s['resources']['worker_peak_rss_mib']:.0f} MiB.", ""]
    out += ["## Gate", "",
            "| Ecosystem | Check | Value | Threshold | Verdict |",
            "| --- | --- | ---: | ---: | --- |"]
    for name, eco in s["ecosystems"].items():
        for check, c in eco["gate"].items():
            v = c["value"]
            vs = pct(v) if isinstance(v, float) else str(v)
            th = pct(c["threshold"]) if isinstance(c["threshold"], float) else str(c["threshold"])
            out.append(f"| {LABEL[name]} | {check} | {vs} | {th} | "
                       f"{'pass' if c['pass'] else 'fail'}{'' if s['scored'] else ' (unscored)'} |")
    for name, eco in s["ecosystems"].items():
        b = s.get("build", {}).get(name, {})
        out += ["", f"## {LABEL[name]}", "",
                f"{eco['configs']} configurations, {eco['units']} closure units compared. "
                f"Binder CPU per configuration: median {eco['client']['bind_cpu_s_median']:.3f} s, "
                f"max {eco['client']['bind_cpu_s_max']:.3f} s. Client file opens "
                f"{eco['client']['opens']}, audit violations "
                f"{sum(eco['client']['audit_violations'].values())}."
                + "".join(f" Set aside: {n} x {k}." for k, n in eco.get("set_aside", {}).items()),
                ""]
        if b:
            out += [f"Producer side (`make build`): {b.get('shards')} shards, "
                    f"{b.get('shard_bytes', 0) / 2**20:.1f} MiB, {b.get('cpu_s', 0):.0f} CPU-s, "
                    f"{b.get('wall_s', 0):.0f} s wall.", ""]
        out += ["| Part | Local facts | Bound equal | Bound but different | Fact coverage | "
                "Units fully bound | Unit coverage | Complete claims (violated) |",
                "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"]
        for p, a in eco["parts"].items():
            out.append(f"| {p} | {a['local']:,} | {a['equal']:,} | {a['different']:,} | "
                       f"{pct(a['fact_coverage'])} | {a['units_fully_bound']}/{a['units']} | "
                       f"{pct(a['unit_coverage'])} | {a['complete_claims']} "
                       f"({a['complete_violations']}) |")
        out += ["", "Unit-level causes (no binding at all for the unit):", ""]
        for c, n in eco["unit_causes"].items():
            out.append(f"- {c}: {n}")
        out += ["", "| Part | Unbound cause | Facts |", "| --- | --- | ---: |"]
        for p, a in eco["parts"].items():
            for c, n in list(a["unbound"].items())[:10]:
                out.append(f"| {p} | {c} | {n:,} |")
        if eco.get("extra"):
            out += ["", "Ecosystem-specific measurements:", "", "```",
                    common.canonical(eco["extra"])[:4000], "```"]
        if eco["examples_different"]:
            out += ["", "Bound-but-different examples:", ""]
            for x in eco["examples_different"][:6]:
                out.append(f"- `{x['config']}` `{x['release']}` {x['part']}: "
                           f"`{common.canonical(x['examples'])[:400]}`")
    return "\n".join(out) + "\n"
