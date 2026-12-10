"""Aggregation, time-to-ready model, gates and report.md (always UNSCORED under a draft contract).

Time to ready (TTR) per configuration and network profile:

* **Rote** (tier 1 / tier 3): the client process's local wall (measured,
  median over repetitions) plus, cold, the modeled network of every stage:
  round trips x RTT + bytes / bandwidth. Warm: no network (every fetched object
  in the local cache; local work re-measured, not reduced). Every query is
  answered in one pass at the end of the pipeline, so the Rote TTR of any
  subset of the query set is bounded by the full pipeline's.
* **Baseline**: the session's time to the last answer of the set (measured,
  median over repetitions), plus, cold, the modeled dependency download
  (baselines.py) and the measured or recorded local install/resolution work
  (TS: 00's npm unpack CPU; JVM: 00's Maven/Elide resolution wall; Rust: inside the
  session).

The headline compares both on **Q_both**, the queries both answer correctly
(plan risk 6); the queries only one side answers are counted separately.
"""

import json
import statistics
import sys
from collections import Counter
from pathlib import Path

from . import common, javacpos

OPS = ("declaration", "prefix", "references", "own")
DEP_OPS = ("declaration", "prefix", "references")
BASELINE_NAME = {"rust": "rust-analyzer", "jvm": "JDT LS", "ts": "tsserver"}
EXTRA_NAME = {"netbeans": "NetBeans LSP (Maven project)"}


def _profiles(cfg):
    return {p["name"]: p for p in cfg["network_model"]["profiles"]}


def net(nbytes, rtts, p):
    return common.transfer_s(nbytes, rtts, p)


# ------------------------------------------------------------------ per configuration

def rote_tier(runs, tier, profiles):
    rs = [r for r in runs if r["tier"] == tier]
    if not rs:
        return None
    r0 = rs[0]
    stages = list(r0["stages"])
    st_wall = {s: common.median([r["stages"][s]["wall_s"] for r in rs]) for s in stages}
    st_cpu = {s: common.median([r["stages"][s]["cpu_s"] + r["stages"][s]["children_cpu_s"] for r in rs])
              for s in stages}
    nbytes = sum(r0["stages"][s]["bytes"] for s in stages)
    rtts = sum(r0["stages"][s]["rtts"] for s in stages)
    wall = common.median([r["outer_wall_s"] for r in rs])
    cpu = common.median([r["process_cpu_s"] + r["children_cpu_s"] for r in rs])
    verdicts = {row["id"]: row for row in r0["rows"]}
    agree = all({x["id"]: x["verdict"] for x in r["rows"]} == {k: v["verdict"] for k, v in verdicts.items()}
                for r in rs)
    answered = {k for k, v in verdicts.items() if v["verdict"] == "equal"}
    wrong = max(sum(1 for x in r["rows"] if x["verdict"] == "wrong") for r in rs)
    own_wall, own_cpu = st_wall.get("own", 0.0), st_cpu.get("own", 0.0)
    out = {"tier": tier, "local_wall_s": wall, "cpu_s": cpu, "bytes": nbytes, "rtts": rtts,
           "stage_wall_s": st_wall, "stage_cpu_s": st_cpu,
           "stage_bytes": {s: r0["stages"][s]["bytes"] for s in stages},
           "stage_rtts": {s: r0["stages"][s]["rtts"] for s in stages},
           "own_wall_s": own_wall, "own_cpu_s": own_cpu,
           "dependency_wall_s": wall - own_wall, "dependency_cpu_s": cpu - own_cpu,
           "own_interface_parse_cpu_s": (r0.get("own_tool") or {}).get("interface_text_parsed_cpu_s"),
           "own_tool": r0.get("own_tool"),
           "answered": sorted(answered), "wrong": wrong, "reps_agree": agree,
           "verdicts": {k: v["verdict"] for k, v in verdicts.items()},
           "javac_ranges": javacpos.tally(verdicts),
           "causes": {k: v.get("cause") for k, v in verdicts.items() if v["verdict"] != "equal"},
           "audit": {"dependency_opened": sum(r["audit"]["dependency_opened"] for r in rs),
                     "dependency_probed": sum(r["audit"]["dependency_probed"] for r in rs),
                     "opens": sum(r["audit"]["client"]["opened"] + r["audit"]["own_tool"]["opened"] for r in rs),
                     "examples": sum((r["audit"]["examples"] for r in rs), [])[:5]},
           "ttr_cold_s": {n: wall + net(nbytes, rtts, p) for n, p in profiles.items()},
           "ttr_warm_s": wall}
    # Time to the first answered dependency query: the stages before own-code
    # indexing plus that query (own-code indexing is independent of it).
    pre = [s for s in stages if s in ("startup", "establish", "manifest", "link")]
    pre_wall = sum(st_wall[s] for s in pre)
    pre_bytes = sum(r0["stages"][s]["bytes"] for s in pre)
    pre_rtts = sum(r0["stages"][s]["rtts"] for s in pre)
    firsts = {}
    for n, p in profiles.items():
        cands = [pre_wall + (r0["answers"][k]["local_s"] or 0) +
                 net(pre_bytes + (r0["answers"][k]["bytes"] or 0), pre_rtts + (r0["answers"][k]["rtts"] or 0), p)
                 for k in answered if verdicts[k]["op"] in DEP_OPS]
        firsts[n] = min(cands) if cands else None
    out["first_dependency_answer_s"] = firsts
    # Cold per-query latency (13's model): cached manifest = the query alone;
    # tier 3 adds the tier-3 assembly wall, the batch bytes and one round trip.
    lat = {}
    for n, p in profiles.items():
        v = []
        for k, row in verdicts.items():
            if row["op"] not in DEP_OPS:
                continue
            a = r0["answers"][k]
            q = (a["local_s"] or 0) + net(a["bytes"] or 0, a["rtts"] or 0, p)
            if tier == 3:
                q += st_wall["manifest"] + net(r0["stages"]["manifest"]["bytes"], 1, p)
            v.append(q * 1000)
        lat[n] = {"p50_ms": common.pct(v, 50), "p95_ms": common.pct(v, 95), "n": len(v)}
    out["query_latency"] = lat
    return out


def baseline_side(eco, runs, inv, profiles, sets, charge_resolution=True):
    """Per mode: TTR on each named query set, CPU, bytes; medians over repetitions.
    `charge_resolution`: add 00's recorded install/resolution work (JDT LS runs on a
    pre-resolved classpath; a baseline that resolves in-session, like NetBeans over
    Maven, is not charged twice)."""
    out = {}
    extra_wall = extra_cpu = 0.0
    if eco == "ts":
        extra_wall = extra_cpu = inv.get("unpack_cpu_s") or 0.0
    elif eco == "jvm" and charge_resolution:
        extra_wall = inv.get("resolution_wall_s") or inv.get("resolution_cpu_s") or 0.0
        extra_cpu = inv.get("resolution_cpu_s") or 0.0
    for mode in ("cold", "warm"):
        rs = [r for r in runs if r["mode"] == mode]
        if not rs:
            continue
        answered = set.intersection(*[{k for k, v in r["answers"].items() if v["t"] is not None} for r in rs])
        row = {"answered": sorted(answered), "cpu_s": common.median([r["cpu_s"] for r in rs]) + extra_cpu,
               "session_cpu_s": common.median([r["cpu_s"] for r in rs]),
               "extra_local_wall_s": extra_wall, "extra_cpu_s": extra_cpu,
               "session_s": common.median([r["session_s"] for r in rs]),
               "details": {k: v["detail"] for k, v in rs[0]["answers"].items() if v["t"] is None},
               "javac_ranges": javacpos.tally(rs[0]["answers"])}
        down = {n: net(inv["bytes"], inv["rtts"], p) for n, p in profiles.items()} if mode == "cold" else \
            {n: 0.0 for n in profiles}
        row["download_s"] = down
        row["bytes"] = inv["bytes"] if mode == "cold" else 0
        ttr = {}
        for sname, s in sets.items():
            ts = []
            for r in rs:
                t = [r["answers"][k]["t"] for k in s]
                ts.append(None if (not t or any(x is None for x in t)) else max(t))
            if any(x is None for x in ts):
                ttr[sname] = None
                continue
            sess = common.median(ts)
            ttr[sname] = {n: sess + extra_wall + down[n] for n in profiles}
            ttr[sname]["session_s"] = sess
        row["ttr_s"] = ttr
        fd = [min((r["answers"][k]["t"] for k in r["answers"] if r["answers"][k]["t"] is not None
                   and k[0] in "dpr"), default=None) for r in rs]
        fd = [x for x in fd if x is not None]
        row["first_dependency_answer_s"] = {n: (common.median(fd) + extra_wall + down[n]) if fd else None
                                            for n in profiles}
        out[mode] = row
    return out


def rust_fetched(rec):
    """Rust cold download: the crates rust-analyzer's Cargo actually unpacked (the cold
    session's registry/src, kept for warm), their .crate sizes and their index entries."""
    from . import baselines
    src = baselines.BASE / "rust-src" / rec["run"].replace("/", "__")
    dirs = [d for d in src.glob("*/*") if d.is_dir()] if src.is_dir() else []
    if not dirs:
        return None
    reg = common.EXP00 / "build" / "cargo-home" / "registry"
    cache = next((reg / "cache").iterdir())
    index = next((reg / "index").iterdir()) / ".cache"
    crate_bytes = index_bytes = 0
    names = set()
    for d in dirs:
        f = cache / f"{d.name}.crate"
        if f.is_file():
            crate_bytes += f.stat().st_size
        names.add(d.name.rsplit("-", 1)[0])
    for n in names:
        ln = n.lower()
        sub = (f"{len(ln)}/{ln}" if len(ln) <= 2 else f"3/{ln[0]}/{ln}" if len(ln) == 3
               else f"{ln[:2]}/{ln[2:4]}/{ln}")
        if (index / sub).is_file():
            index_bytes += (index / sub).stat().st_size
    return {"crates_unpacked": len(dirs), "crate_bytes": crate_bytes, "index_bytes": index_bytes,
            "bytes": crate_bytes + index_bytes}


def summarize_config(cfg, rec):
    profiles = _profiles(cfg)
    if rec["eco"] == "rust":
        got = rust_fetched(rec)
        if got:
            rec["inventory"] = {**rec["inventory"], "lock_inventory_bytes": rec["inventory"]["bytes"], **got}
    ops = {q["id"]: q["op"] for q in rec["queries"] + rec["own"]}
    kotlin = rec["eco"] == "jvm" and (rec.get("own_info") or {}).get("language") == "kotlin"
    res = {"eco": rec["eco"], "group": "jvm-kotlin" if kotlin else rec["eco"], "run": rec["run"],
           "queries": len(ops),
           "by_op": dict(Counter(ops.values())), "skipped": rec.get("skipped"), "inventory":
           {k: v for k, v in rec["inventory"].items() if k != "jars"}}
    if rec.get("rote"):
        res["rote"] = {t: rote_tier(rec["rote"], t, profiles) for t in (1, 3)}
    a_rote = set(res["rote"][1]["answered"]) if "rote" in res else set()

    def side(runs):
        cold = [r for r in runs if r["mode"] == "cold"]
        a_base = set.intersection(*[{k for k, v in r["answers"].items() if v["t"] is not None} for r in cold]) \
            if cold else set()
        sets = {"both": sorted(a_rote & a_base), "baseline": sorted(a_base)}
        parts = {"both": sets["both"], "rote_only": sorted(a_rote - a_base),
                 "baseline_only": sorted(a_base - a_rote), "neither": sorted(set(ops) - a_rote - a_base)}
        return parts, baseline_side(rec["eco"], runs, rec["inventory"], profiles, sets,
                                    charge_resolution=runs[0].get("charges_resolution", True))
    if rec.get("baseline"):
        res["sets"], res["baseline"] = side(rec["baseline"])
    # Further baselines (baselines.EXTRA), each with its own Q_both against Rote tier 1.
    res["baselines"] = {}
    for name, runs in (rec.get("baselines") or {}).items():
        if runs:
            parts, b = side(runs)
            res["baselines"][name] = {"sets": parts, "side": b,
                                      "notes": {k: runs[0].get(k) for k in ("resolution", "components_outside_repository",
                                                                            "netbeans_build", "indexed") if k in runs[0]}}
    res["ops"] = ops
    return res


# ------------------------------------------------------------------ aggregation and gates

def frac(a, b):
    return a / b if b else None


def aggregate(cfg, rows):
    eco_rows = {}
    for r in rows:
        # Kotlin JVM consumers are aggregated apart from the Java ones (group "jvm-kotlin").
        eco_rows.setdefault(r.get("group", r["eco"]), []).append(r)
    head = cfg["network_model"]["headline_profile"]
    g = cfg["gates"]
    agg = {}
    for eco, rs in eco_rows.items():
        a = {"configs": len(rs)}
        for t in (1, 3):
            tr = [r["rote"][t] for r in rs if r.get("rote")]
            if not tr:
                continue
            tot = Counter()
            ans = Counter()
            for r in rs:
                for k, op in r["ops"].items():
                    tot[op] += 1
                    ans[op] += k in set(r["rote"][t]["answered"])
            a[f"rote{t}"] = {
                "answered": {op: frac(ans[op], tot[op]) for op in OPS},
                "answered_all": frac(sum(ans.values()), sum(tot.values())),
                "wrong": sum(x["wrong"] for x in tr),
                "javac_ranges": {"agree": sum(x.get("javac_ranges", {}).get("agree", 0) for x in tr),
                                 "differ": sum(x.get("javac_ranges", {}).get("differ", 0) for x in tr),
                                 "examples": [e for x in tr for e in x.get("javac_ranges", {}).get("examples", [])][:3]},
                "ttr_cold_s": {n: common.median([x["ttr_cold_s"][n] for x in tr]) for n in tr[0]["ttr_cold_s"]},
                "ttr_warm_s": common.median([x["ttr_warm_s"] for x in tr]),
                "cpu_s": common.median([x["cpu_s"] for x in tr]),
                "dependency_cpu_s": common.median([x["dependency_cpu_s"] for x in tr]),
                "own_cpu_s": common.median([x["own_cpu_s"] for x in tr]),
                "dependency_wall_s": common.median([x["dependency_wall_s"] for x in tr]),
                "own_wall_s": common.median([x["own_wall_s"] for x in tr]),
                "bytes": common.median([x["bytes"] for x in tr]),
                "rtts": common.median([x["rtts"] for x in tr]),
                "audit_dependency": sum(x["audit"]["dependency_opened"] + x["audit"]["dependency_probed"]
                                        for x in tr),
                "audit_opens": sum(x["audit"]["opens"] for x in tr),
                "query_p95_ms": {n: common.pct([x["query_latency"][n]["p95_ms"] for x in tr], 100)
                                 for n in tr[0]["query_latency"]},
                "first_dependency_answer_s": {n: common.median([x["first_dependency_answer_s"][n] for x in tr])
                                              for n in tr[0]["first_dependency_answer_s"]}}
            causes = Counter()
            for x in tr:
                for c in x["causes"].values():
                    causes[(c or "unbound").split(";")[0][:110]] += 1
            a[f"rote{t}"]["top_causes"] = causes.most_common(8)
        br = [r for r in rs if r.get("baseline")]
        if br:
            a["baseline"] = baseline_block(br, head, lambda r: (r["sets"], r["baseline"]))
        a["baselines"] = {}
        for name in sorted({n for r in rs for n in (r.get("baselines") or {})}):
            xr = [r for r in rs if (r.get("baselines") or {}).get(name)]
            a["baselines"][name] = baseline_block(
                xr, head, lambda r, name=name: (r["baselines"][name]["sets"], r["baselines"][name]["side"]))
            a["baselines"][name]["configs"] = len(xr)
        a["gates"] = gates(cfg, eco.split("-")[0], a, rs)
        agg[eco] = a
    return agg


def baseline_block(br, head, get):
    """Answered fractions, Q_both counts, cold/warm medians and ratios against Rote tier 1
    for one baseline over the configurations `br`; `get(row)` -> (sets, side)."""
    tot = Counter()
    ans = Counter()
    for r in br:
        for k, op in r["ops"].items():
            tot[op] += 1
            ans[op] += k in set(get(r)[1]["cold"]["answered"])
    b = {"answered": {op: frac(ans[op], tot[op]) for op in OPS},
         "answered_all": frac(sum(ans.values()), sum(tot.values())),
         "both": sum(len(get(r)[0]["both"]) for r in br),
         "rote_only": sum(len(get(r)[0]["rote_only"]) for r in br),
         "baseline_only": sum(len(get(r)[0]["baseline_only"]) for r in br),
         "neither": sum(len(get(r)[0]["neither"]) for r in br),
         "queries": sum(len(r["ops"]) for r in br)}
    # Declaration ranges against javac's (cold session): +1 per symbol whose range is
    # javac's, -1 per symbol whose range differs.
    jt = [get(r)[1]["cold"].get("javac_ranges") or {} for r in br]
    b["javac_ranges"] = {"agree": sum(x.get("agree", 0) for x in jt), "differ": sum(x.get("differ", 0) for x in jt),
                         "examples": [e for x in jt for e in x.get("examples", [])][:3]}
    b["javac_ranges"]["score"] = b["javac_ranges"]["agree"] - b["javac_ranges"]["differ"]
    for mode in ("cold", "warm"):
        m = [get(r)[1][mode] for r in br if mode in get(r)[1]]
        both = [x["ttr_s"]["both"] for x in m if x["ttr_s"].get("both")]
        own = [x["ttr_s"]["baseline"] for x in m if x["ttr_s"].get("baseline")]
        b[mode] = {"ttr_both_s": {n: common.median([x[n] for x in both]) for n in both[0]} if both else None,
                   "ttr_own_set_s": {n: common.median([x[n] for x in own]) for n in own[0]} if own else None,
                   "cpu_s": common.median([x["cpu_s"] for x in m]),
                   "bytes": common.median([x["bytes"] for x in m]),
                   "first_dependency_answer_s": common.median(
                       [x["first_dependency_answer_s"][head] for x in m
                        if x["first_dependency_answer_s"][head] is not None])}
    # Ratios per configuration (baseline / Rote tier 1), cold, on Q_both.
    ratios_ttr, ratios_cpu, ratios_bytes, ratios_first = {}, [], [], []
    for r in br:
        if not r.get("rote"):
            continue
        rt = r["rote"][1]
        side = get(r)[1]
        bc = side["cold"]
        if bc["ttr_s"].get("both"):
            for n in rt["ttr_cold_s"]:
                ratios_ttr.setdefault(n, []).append(bc["ttr_s"]["both"][n] / rt["ttr_cold_s"][n])
            ratios_ttr.setdefault("warm", []).append(
                side["warm"]["ttr_s"]["both"]["session_s"] if side.get("warm") and
                side["warm"]["ttr_s"].get("both") else None)
        # Baseline dependency CPU estimated as its total minus the Rote client's own-code
        # indexer CPU (which also parses interface text): generous to the baseline's own share.
        dep_b = max(0.0, bc["cpu_s"] - rt["own_cpu_s"])
        ratios_cpu.append(dep_b / rt["dependency_cpu_s"] if rt["dependency_cpu_s"] else None)
        ratios_bytes.append(rt["bytes"] / bc["bytes"] if bc["bytes"] else None)
        fb, fr = bc["first_dependency_answer_s"][head], rt["first_dependency_answer_s"][head]
        ratios_first.append(fb / fr if fb and fr else None)
    warm_ratios = []
    for r in br:
        if not r.get("rote"):
            continue
        w = get(r)[1].get("warm")
        if w and w["ttr_s"].get("both"):
            warm_ratios.append(w["ttr_s"]["both"][head] / r["rote"][1]["ttr_warm_s"])
    b["ratio_ttr_cold"] = {n: {"median": common.median(v), "min": min(v), "max": max(v)}
                           for n, v in ratios_ttr.items() if n != "warm" and v}
    b["ratio_ttr_warm"] = {"median": common.median(warm_ratios), "min": min(warm_ratios),
                           "max": max(warm_ratios)} if warm_ratios else None
    b["ratio_dependency_cpu"] = {"median": common.median(ratios_cpu),
                                 "min": min((x for x in ratios_cpu if x is not None), default=None)}
    b["ratio_bytes"] = {"median": common.median(ratios_bytes),
                        "max": max((x for x in ratios_bytes if x is not None), default=None)}
    b["ratio_first_dependency_answer"] = {"median": common.median(ratios_first),
                                          "min": min((x for x in ratios_first if x is not None),
                                                     default=None)}
    return b


def gates(cfg, eco, a, rs):
    g = cfg["gates"]
    head = cfg["network_model"]["headline_profile"]
    out = {}
    r1, r3 = a.get("rote1"), a.get("rote3")
    if r1:
        out["dependency units analysed (0)"] = (r1["audit_dependency"] + (r3 or {}).get("audit_dependency", 0),
                                                 r1["audit_dependency"] + (r3 or {}).get("audit_dependency", 0) == 0)
        w = r1["wrong"] + (r3 or {}).get("wrong", 0)
        out["wrong answers (0)"] = (w, w == 0)
        tot = sum(sum(1 for op in r["ops"].values() if op in ("declaration", "prefix")) for r in rs)
        ans = sum(sum(1 for k, op in r["ops"].items() if op in ("declaration", "prefix")
                      and k in set(r["rote"][1]["answered"])) for r in rs)
        dc = frac(ans, tot)
        out[f"declaration+prefix answered (>= {g['declaration_coverage_min']})"] = (
            dc, dc is not None and dc >= g["declaration_coverage_min"])
        br = r1["answered"]["references"]
        thr = g["bound_references_min"][eco]
        out[f"references answered (>= {thr})"] = (br, br is not None and br >= thr)
        p95_3 = r3["query_p95_ms"][head] if r3 else None
        p95_1 = r1["query_p95_ms"][head]
        out[f"cold p95 tier 3, {head} (<= {g['cold_p95_ms_tier3_max']} ms)"] = (
            p95_3, p95_3 is not None and p95_3 <= g["cold_p95_ms_tier3_max"])
        out[f"cold p95 cached manifest, {head} (<= {g['cold_p95_ms_cached_manifest_max']} ms)"] = (
            p95_1, p95_1 <= g["cold_p95_ms_cached_manifest_max"])
    b = a.get("baseline")
    if b and r1:
        rb = b["ratio_bytes"]["max"]
        out[f"bytes fetched <= {g['bytes_fetched_max_fraction_of_baseline']} of baseline (max)"] = (
            rb, rb is not None and rb <= g["bytes_fetched_max_fraction_of_baseline"])
        if eco in g["ttr_wall_ratio_min"]:
            v = b["ratio_ttr_cold"].get(head, {}).get("median")
            thr = g["ttr_wall_ratio_min"][eco]
            out[f"TTR wall baseline/Rote, {head} cold (>= {thr}x, median)"] = (v, v is not None and v >= thr)
            v = b["ratio_dependency_cpu"]["median"]
            thr = g["dependency_cpu_ratio_min"][eco]
            out[f"dependency CPU baseline/Rote (>= {thr}x, median)"] = (v, v is not None and v >= thr)
        if eco == "ts":
            v = b["ratio_first_dependency_answer"]["median"]
            thr = g["ts_first_dependency_answer_ratio_min"]
            out[f"time to first dependency answer baseline/Rote (>= {thr}x, median)"] = (v, v is not None and v >= thr)
            worst = max((r["rote"][1]["bytes"] / r["inventory"]["node_modules_type_input_bytes"]
                         for r in rs if r["inventory"].get("node_modules_type_input_bytes")), default=None)
            out["bytes below node_modules type inputs (max ratio < 1)"] = (worst, worst is not None and worst < 1)
    return out


# ------------------------------------------------------------------ rendering

def _f(x, d=2):
    if x is None:
        return "–"
    if isinstance(x, bool):
        return "yes" if x else "no"
    if isinstance(x, float):
        return f"{x:.{d}f}"
    return str(x)


def _mib(b):
    return "–" if b is None else f"{b / 2**20:.2f}"


def markdown(cfg, env, agg, rows):
    head = cfg["network_model"]["headline_profile"]
    profs = [p["name"] for p in cfg["network_model"]["profiles"]]
    L = [f"# Experiment 15 — time to ready: UNSCORED (contract `{cfg['revision']}` is {cfg['status']})", "",
         f"Commit `{env.get('commit', '')[:12]}`{' (dirty tree)' if env.get('dirty') else ''}; "
         f"{env.get('platform')}, {env.get('cpus')} CPUs; load average {env.get('load_avg_start')} at start, "
         f"{env.get('load_avg_end')} at end (shared machine). rust-analyzer `{env.get('rust_analyzer')}`, "
         f"JDT LS {env.get('jdtls')}, NetBeans {env.get('netbeans')}, node {env.get('node')}. Network is modeled "
         f"({', '.join(f'{p['name']} {p['rtt_ms']:g} ms / {p['mbit_s']:g} Mbit/s' for p in cfg['network_model']['profiles'])}).",
         ""]
    L += ["## Time to ready", "",
          f"Medians over configurations. TTR in seconds; cold = empty caches with modeled downloads, warm = "
          f"populated caches. \"Q_both\" = queries both sides answer correctly.", ""]
    L += ["| Ecosystem | Side | Answered (all / decl / prefix / refs / own) | TTR cold " + " / ".join(profs)
          + " | TTR warm | CPU s | dependency CPU s | own CPU s | bytes MiB |",
          "| --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: |"]
    for eco, a in agg.items():
        for t in (1, 3):
            r = a.get(f"rote{t}")
            if not r:
                continue
            an = r["answered"]
            L.append(f"| {eco} ({a['configs']}) | Rote tier {t} | {_f(r['answered_all'])} / "
                     + " / ".join(_f(an[o]) for o in OPS) + " | "
                     + " / ".join(_f(r["ttr_cold_s"][n]) for n in profs) + f" | {_f(r['ttr_warm_s'])} | "
                     f"{_f(r['cpu_s'])} | {_f(r['dependency_cpu_s'])} | {_f(r['own_cpu_s'])} | {_mib(r['bytes'])} |")
        blocks = [(BASELINE_NAME[eco.split("-")[0]], a["baseline"])] if a.get("baseline") else []
        blocks += [(EXTRA_NAME.get(n, n), x) for n, x in (a.get("baselines") or {}).items()]
        for label, b in blocks:
            an = b["answered"]
            c, w = b["cold"], b.get("warm") or {}
            ttrc = c["ttr_both_s"] or {}
            L.append(f"| {eco} | {label} (on Q_both) | {_f(b['answered_all'])} / "
                     + " / ".join(_f(an[o]) for o in OPS) + " | "
                     + " / ".join(_f(ttrc.get(n)) for n in profs)
                     + f" | {_f((w.get('ttr_both_s') or {}).get(head))} | {_f(c['cpu_s'])} | – | – | {_mib(c['bytes'])} |")
    L += ["", "Ratios, baseline / Rote tier 1, per configuration (median, min–max):", "",
          "| Ecosystem | Baseline | Q_both / rote-only / baseline-only / neither | TTR cold " + " / ".join(profs)
          + " | TTR warm | dependency CPU | Rote bytes / baseline bytes | first dependency answer |",
          "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    for eco, a in agg.items():
        blocks = [(BASELINE_NAME[eco.split("-")[0]], a["baseline"])] if a.get("baseline") else []
        blocks += [(EXTRA_NAME.get(n, n), x) for n, x in (a.get("baselines") or {}).items()]
        for label, b in blocks:
            rt = b["ratio_ttr_cold"]
            L.append(f"| {eco} | {label} | {b['both']} / {b['rote_only']} / {b['baseline_only']} / {b['neither']} of {b['queries']} | "
                     + " / ".join(f"{_f(rt[n]['median'], 1)}× ({_f(rt[n]['min'], 1)}–{_f(rt[n]['max'], 1)})"
                                  if n in rt else "–" for n in profs)
                     + f" | {_f((b['ratio_ttr_warm'] or {}).get('median'), 1)}× | "
                     f"{_f(b['ratio_dependency_cpu']['median'], 1)}× (min {_f(b['ratio_dependency_cpu']['min'], 1)}) | "
                     f"{_f(b['ratio_bytes']['median'], 3)} (max {_f(b['ratio_bytes']['max'], 3)}) | "
                     f"{_f(b['ratio_first_dependency_answer']['median'], 1)}× |")
    L += ["", "00's full local extraction of the same closures, for reference (not a time to ready; "
          "dependency CPU s, median over configurations): "
          + "; ".join(f"{eco} {_f(common.median([(r['inventory'].get('reference_00') or {}).get('dependency_cpu_s') for r in rows if r.get('group', r['eco']) == eco]), 1)} "
                      f"({(next((r['inventory'].get('reference_00') or {} for r in rows if r.get('group', r['eco']) == eco), {}).get('what') or '')})"
                      for eco in agg) + "."]
    jr = [(eco, label, b["javac_ranges"]) for eco, a in agg.items()
          for label, b in [(f"Rote tier {t}", a[f"rote{t}"]) for t in (1, 3) if a.get(f"rote{t}")]
          + ([(BASELINE_NAME[eco.split("-")[0]], a["baseline"])] if a.get("baseline") else [])
          + [(EXTRA_NAME.get(n, n), x) for n, x in (a.get("baselines") or {}).items()]
          if b.get("javac_ranges") and (b["javac_ranges"]["agree"] or b["javac_ranges"]["differ"])]
    if jr:
        L += ["", "## Declaration ranges against javac", "",
              "For every declaration whose symbol the side reported (a language server's document symbol, "
              "whether or not its hover then had contents; Rote's published fact), the range reported "
              "compared with javac's `SourcePositions` of "
              "the declaration (`tools/JavacPositions.java`, run by the session's JDK over the sources jar): "
              "+1 when they are the same, -1 when they differ. Language servers: the document symbol's `range`; "
              "Rote: the span its published facts carry (RoteDoclet's). Cold sessions, first repetition, "
              "summed over configurations.", "",
              "| Ecosystem | Side | agree | differ | score | differences (query: reported, javac; line:column) |",
              "| --- | --- | ---: | ---: | ---: | --- |"]
        for eco, label, j in jr:
            L.append(f"| {eco} | {label} | {j['agree']} | {j['differ']} | {j['agree'] - j['differ']:+d} | "
                     + ("; ".join(j["examples"]) or "–") + " |")
    L += ["", "## Gates (plan, written before the first run)", "", "| Ecosystem | Gate | Value | Pass |",
          "| --- | --- | ---: | --- |"]
    for eco, a in agg.items():
        for k, (v, ok) in a["gates"].items():
            L.append(f"| {eco} | {k} | {_f(v, 3)} | {'**pass**' if ok else '**fail**'} |")
    L += ["", "## Rote client stages (tier 1, medians over configurations)", "",
          "| Ecosystem | startup | establish | manifest | link | own | queries | bytes: tables / manifest / link / own artifacts / pages | round trips |",
          "| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- | ---: |"]
    for eco in agg:
        tr = [r["rote"][1] for r in rows if r.get("group", r["eco"]) == eco and r.get("rote")]
        if not tr:
            continue
        sw = {s: common.median([x["stage_wall_s"].get(s, 0) for x in tr]) for s in
              ("startup", "establish", "manifest", "link", "own", "queries")}
        sb = {s: common.median([x["stage_bytes"].get(s, 0) for x in tr]) for s in
              ("establish", "manifest", "link", "own", "queries")}
        L.append(f"| {eco} | " + " | ".join(f"{sw[s]:.3f}" for s in sw) + " | "
                 + " / ".join(_mib(sb[s]) for s in sb) + f" | {_f(common.median([x['rtts'] for x in tr]))} |")
    L += ["", "Stage wall in seconds (local, measured); bytes in MiB (modeled transfer).", ""]
    L += ["## Per configuration", "",
          f"| Configuration | Queries | Rote t1 answered | wrong | Rote TTR cold {head} / warm | Rote CPU | "
          f"{'baseline'} answered | baseline TTR(Q_both) cold {head} / warm | baseline CPU | Q_both | download MiB / RTTs |",
          "| --- | ---: | ---: | ---: | --- | ---: | ---: | --- | ---: | ---: | --- |"]
    for r in rows:
        rt = r.get("rote", {}).get(1)
        b = r.get("baseline") or {}
        bc, bw = b.get("cold") or {}, b.get("warm") or {}
        L.append(f"| {r['eco']} {r['run']} | {r['queries']} | {len(rt['answered']) if rt else '–'} | "
                 f"{rt['wrong'] if rt else '–'} | {_f(rt['ttr_cold_s'][head]) if rt else '–'} / "
                 f"{_f(rt['ttr_warm_s']) if rt else '–'} | {_f(rt['cpu_s']) if rt else '–'} | "
                 f"{len(bc.get('answered') or [])} | "
                 f"{_f(((bc.get('ttr_s') or {}).get('both') or {}).get(head))} / "
                 f"{_f(((bw.get('ttr_s') or {}).get('both') or {}).get(head))} | {_f(bc.get('cpu_s'))} | "
                 f"{len((r.get('sets') or {}).get('both') or [])} | {_mib(r['inventory']['bytes'])} / "
                 f"{r['inventory']['rtts']} |")
    extra_rows = [(r, n, x) for r in rows for n, x in (r.get("baselines") or {}).items()]
    if extra_rows:
        L += ["", "## Further baselines, per configuration", "",
              f"| Configuration | Baseline | answered | TTR(Q_both) cold {head} / warm | session cold s | CPU | Q_both | notes |",
              "| --- | --- | ---: | --- | ---: | ---: | ---: | --- |"]
        for r, n, x in extra_rows:
            bc, bw = x["side"].get("cold") or {}, x["side"].get("warm") or {}
            notes = "; ".join(f"{k} {v}" for k, v in (x.get("notes") or {}).items() if v not in (None, 0, False, ""))
            L.append(f"| {r['eco']} {r['run']} | {EXTRA_NAME.get(n, n)} | {len(bc.get('answered') or [])} | "
                     f"{_f(((bc.get('ttr_s') or {}).get('both') or {}).get(head))} / "
                     f"{_f(((bw.get('ttr_s') or {}).get('both') or {}).get(head))} | {_f(bc.get('session_s'))} | "
                     f"{_f(bc.get('cpu_s'))} | {len(x['sets']['both'])} | {notes} |")
    L += ["", "## Unanswered by Rote (tier 1), largest causes", ""]
    for eco, a in agg.items():
        r = a.get("rote1")
        if r:
            L.append(f"- **{eco}**: " + "; ".join(f"{c} ({n})" for c, n in r["top_causes"]))
    L += ["", "## Dependency-file audit (Rote client)", ""]
    for eco, a in agg.items():
        for t in (1, 3):
            r = a.get(f"rote{t}")
            if r:
                L.append(f"- {eco} tier {t}: {r['audit_dependency']} dependency files opened or probed, "
                         f"{r['audit_opens']} opens logged (client process + own-code tool, every run)")
    return "\n".join(L) + "\n"


def render(out_dir):
    out_dir = Path(out_dir)
    cfg = common.config()
    env = common.load_json(out_dir / "environment.json")
    rows = []
    for f in sorted((out_dir / "raw").glob("*/*.json.zst")):
        rows.append(summarize_config(cfg, common.zload(f)))
    agg = aggregate(cfg, rows)
    common.save_json(out_dir / "summary.json", {"environment": env, "aggregate": agg, "configs": rows,
                                               "unscored": True})
    md = markdown(cfg, env, agg, rows)
    (out_dir / "report.md").write_text(md)
    sys.stdout.write(md)
    return agg
