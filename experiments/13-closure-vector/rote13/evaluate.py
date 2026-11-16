"""`make run`, client side: lock-only establishment, manifest load, tier-3 assembly, cold queries.

All timing is CPU (`time.process_time`) or local wall (`time.perf_counter`) of
this process, single-threaded and niced; the network is modeled.
"""

import json
import statistics
import time
from collections import Counter

from . import build, closure, common, manifest, npm, query, store12


# ------------------------------------------------------------------ lock-only establishment vs ground truth

def compare_rust(cfg, truth):
    tu = {(u["release"], u["platform"], tuple(u["features"])): u for u in truth["units"]}
    lu = {(u["release"], u["platform"], tuple(u["features"])): u for u in cfg["units"]}
    both = set(tu) & set(lu)
    ext_bad = sum(1 for k in both if [tuple(x) for x in tu[k]["externs"]] != [tuple(x) for x in lu[k]["externs"]])
    bo = Counter()
    for k in both:
        got = lu[k].get("build_outputs")
        if not lu[k]["build_script"]:
            continue
        if got == "miss":
            bo["miss"] += 1
        elif got == tu[k]["outputs"]:
            bo["hit_equal"] += 1
        else:
            bo["hit_different"] += 1
    return {"truth_units": len(tu), "lock_units": len(lu), "matched": len(both),
            "missing": sorted(map(list, set(tu) - set(lu)))[:5], "n_missing": len(set(tu) - set(lu)),
            "extra": sorted(map(list, set(lu) - set(tu)))[:5], "n_extra": len(set(lu) - set(tu)),
            "externs_differ": ext_bad, "build_outputs": dict(bo),
            "exact": not (set(tu) ^ set(lu)) and ext_bad == 0,
            "unknown_manifest_units": sum(1 for u in cfg["units"] if u.get("unknown_manifest"))}


def compare_jvm(cfg, truth):
    tu = {u["coords"]: u for u in truth["units"]}
    lu = {u["coords"]: u for u in cfg["units"]}
    both = set(tu) & set(lu)
    bad = Counter()
    for k in both:
        a, b = tu[k], lu[k]
        bad["sha"] += a["sha"] != b["sha"]
        bad["sources"] += a["kind"] != "private" and a["sources"] != b["sources"]
        bad["mr_selected"] += (a["mr_selected"] or None) != (b["mr_selected"] or None)
        bad["release"] += a["release"] != b["release"]
        bad["closure"] += b["closure"] is not None and a["closure"] != b["closure"]
        bad["closure_unknown"] += b["closure"] is None and a["kind"] != "private"
    return {"truth_units": len(tu), "lock_units": len(lu), "matched": len(both),
            "n_missing": len(set(tu) - set(lu)), "n_extra": len(set(lu) - set(tu)),
            "fields_differ": dict(bad), "exact": not (set(tu) ^ set(lu)) and not sum(bad.values())}


def compare_ts(cfg, truth):
    tu = {u["path"]: u for u in truth["units"]}
    lu = {u["path"]: u for u in cfg["units"]}
    rel_t = {p: f"{u['name']}@{u['version']}" for p, u in tu.items()}
    rel_l = {p: u["release"] for p, u in lu.items()}
    both = set(tu) & set(lu)
    bad = Counter()
    for k in both:
        a, b = tu[k], lu[k]
        bad["version"] += a["version"] != b["version"]
        bad["entries"] += a["entries"] != b["entries"]
        bad["documented"] += a["documented"] != b["documented"]
        bad["externs_by_path"] += [list(x) for x in a["externs"]] != [list(x) for x in b["externs"]]
        ea = sorted([x[0], rel_t.get(x[1], x[1])] for x in a["externs"])
        eb = sorted([x[0], rel_l.get(x[1], x[1])] for x in b["externs"])
        bad["externs_by_release"] += ea != eb
    rt, rl = Counter(rel_t.values()), Counter(rel_l.values())
    return {"truth_units": len(tu), "lock_units": len(lu), "matched": len(both),
            "n_missing": len(set(tu) - set(lu)), "missing": sorted(set(tu) - set(lu))[:5],
            "n_extra": len(set(lu) - set(tu)), "extra": sorted(set(lu) - set(tu))[:5],
            "releases_missing": sum((rt - rl).values()), "releases_extra": sum((rl - rt).values()),
            "fields_differ": dict(bad),
            "resolution_equal": cfg["resolution"] == truth["resolution"],
            "modes_equal": cfg["modes"] == truth["modes"],
            "typescript_equal": cfg["typescript"] == truth["typescript"],
            "lib_files_equal": cfg["lib_files"] == truth["lib_files"],
            "exact": not (set(tu) ^ set(lu)) and not sum(v for k, v in bad.items()
                                                         if k != "externs_by_path")}


COMPARE = {"rust": compare_rust, "jvm": compare_jvm, "ts": compare_ts}


def establishment(eco, reps, log=print):
    rows = []
    lockfile = npm._lockfile_mod() if eco == "ts" else None   # code import before the audit
    audit = common.Audit([common.CLIENTS / eco, common.TABLES / eco])
    for cdir in build.clients(eco):
        cid = cdir.name
        truth = json.loads((common.TRUTH / eco / f"{cid}.json").read_text())
        cpus, walls, loads, cfg = [], [], [], None
        for _ in range(reps):
            with audit:
                c0, w0 = time.process_time(), time.perf_counter()
                tables = build.load_tables(eco)
                c1 = time.process_time()
                client = build.load_client(eco, cdir)
                cfg = build.establish(eco, client, tables, lockfile)
                cpus.append(time.process_time() - c0)
                walls.append(time.perf_counter() - w0)
                loads.append(c1 - c0)
        cmp = COMPARE[eco](cfg, truth)
        if eco == "ts":
            mk11 = build.merge_key_11(cid)
            cmp["merge_key_equals_11"] = None if mk11 is None else cfg["merge_key"] == mk11
        base = truth.get("baseline") or {}
        cpu = common.median(cpus)
        row = {"config": cid, "cpu_s": cpu, "wall_s": common.median(walls),
               "table_load_cpu_s": common.median(loads), "counts": cfg["counts"], "compare": cmp,
               "baseline_cpu_s": base.get("baseline_cpu_s"),
               "baseline_context_cpu_s": base.get("context_establishment_cpu_s"),
               "share_of_baseline": cpu / base["baseline_cpu_s"] if base.get("baseline_cpu_s") else None,
               "share_of_00_context": cpu / base["context_establishment_cpu_s"]
               if base.get("context_establishment_cpu_s") else None}
        if eco == "jvm":
            row["resolver"] = truth.get("resolver")
        rows.append(row)
    log(f"establish {eco}: {len(rows)} configurations, CPU median "
        f"{common.median([r['cpu_s'] for r in rows]) * 1000:.1f} ms, exact "
        f"{sum(1 for r in rows if r['compare']['exact'])}/{len(rows)}; audit opens {audit.opens}, "
        f"violations {sum(audit.violations.values())}")
    return {"configs": rows, "audit": {"opens": audit.opens, "violations": dict(audit.violations)}}


# ------------------------------------------------------------------ manifests: load (tier 1) and tier-3 assembly

def manifests(eco, store, reps, log=print):
    roots = {dg: s["root"] for dg, s in store.shards.items()}
    out = {}
    for cdir in build.clients(eco):
        cid = cdir.name
        blob = (build.MANIFESTS / eco / f"{cid}.r13c").read_bytes()
        cm, cpu1, wall1 = manifest.timed(manifest.open_closure_manifest, blob, roots, store, reps=reps)
        cfg = json.loads((build.CONFIGS / eco / f"{cid}.json").read_text())
        graph = closure.graph_of(eco, cfg)
        objs = {inst["id"]: {p: o["digest"] for p, o in inst["objects"].items()}
                for inst in cm["header"]["instances"]}
        batch = {}
        for o in objs.values():
            for dg in o.values():
                batch[dg] = (build.RELEASES / eco / f"{dg}.r13r").read_bytes()
        links = {"pairwise": cm["header"]["links"].get("pairwise_tables", []),
                 "merge_key": cm["header"]["links"].get("merge_key"),
                 "env": cm["header"]["links"].get("env", [])}
        t3, cpu3, wall3 = manifest.timed(manifest.assemble_tier3, eco, cid, graph, objs, batch, roots,
                                         store, links, reps=reps)
        same = [i["key"] for i in t3["header"]["instances"]] == [i["key"] for i in cm["header"]["instances"]]
        names = (build.MANIFESTS / eco / f"{cid}.names").read_bytes()
        sizes = json.loads((build.MANIFESTS / eco / f"{cid}.names.json").read_text())
        pages, pos = [], 0
        for n in sizes:
            pages.append(names[pos:pos + n])
            pos += n
        n_inst = len(cm["header"]["instances"])
        n_rel = len({i["release"] for i in cm["header"]["instances"]})
        out[cid] = {"cm": cm, "t3": t3, "name_pages": pages,
                    "row": {"config": cid, "instances": n_inst, "releases": n_rel,
                            "objects": len(batch), "manifest_bytes": len(blob),
                            "batch_bytes": sum(len(x) for x in batch.values()),
                            "batch_bytes_by_object": {dg: len(x) for dg, x in batch.items()},
                            "name_pages": len(pages), "name_bytes": sum(sizes),
                            "open_cpu_s": cpu1, "open_wall_s": wall1,
                            "tier3_cpu_s": cpu3, "tier3_wall_s": wall3,
                            "tier3_cpu_s_per_500_releases": cpu3 / max(1, n_rel) * 500,
                            "tier3_keys_equal_built": same}}
    rows = [v["row"] for v in out.values()]
    log(f"manifests {eco}: open median {common.median([r['open_cpu_s'] for r in rows]) * 1000:.1f} ms CPU, "
        f"tier-3 assembly median {common.median([r['tier3_cpu_s'] for r in rows]) * 1000:.1f} ms CPU "
        f"(max per 500 releases {max(r['tier3_cpu_s_per_500_releases'] for r in rows):.2f} s)")
    return out


# ------------------------------------------------------------------ queries

def queries(eco, store, mans, timed_per_op, profiles, log=print):
    wl = common.zload(common.EXP12 / "build" / "workload" / f"{eco}.json.zst")
    by_run = {}
    for i, q in enumerate(wl["queries"]):
        by_run.setdefault(q["run"], []).append((i, q))
    mism = Counter()
    examples = []
    samples = []
    not_covered = answered = 0
    for cid, m in sorted(mans.items()):
        run = build.run_id(cid)
        qs = by_run.get(run, [])
        if not qs:
            continue
        cached = query.Client(store, m["cm"], m["name_pages"])
        tier3 = query.Client(store, m["t3"], None)
        # Correctness: every captured query, both paths (page cache kept: warm).
        for i, q in qs:
            arg = q["qi"][1] if q["op"] == "declaration" else q["qi"]
            if any(rel and store.objects[rel] not in m["cm"]["releases"] for _, rel in q["scope"]):
                not_covered += 1
                mism["scope object not in manifest"] += 1
                continue
            answered += 1
            for mode, cl, merged in (("cached", cached, True), ("tier3", tier3, False)):
                got = cl.answer(q["op"], arg, q["scope"], query.Phases(), merged)
                if got != q["expected"]:
                    mism[mode] += 1
                    if len(examples) < 5:
                        examples.append({"run": run, "op": q["op"], "mode": mode, "q": str(q["q"])[:120],
                                         "got": str(got)[:200], "expected": str(q["expected"])[:200]})
        # Timing: the first `timed_per_op` queries per operation, cold.
        per_op = Counter()
        store.nocache(True)
        row = m["row"]
        for i, q in qs:
            if per_op[q["op"]] >= timed_per_op:
                continue
            if any(rel and store.objects[rel] not in m["cm"]["releases"] for _, rel in q["scope"]):
                continue
            per_op[q["op"]] += 1
            arg = q["qi"][1] if q["op"] == "declaration" else q["qi"]
            rec = {"config": cid, "op": q["op"], "i": i, "class": q["class"]}
            for mode, cl, merged in (("cached", cached, True), ("tier3", tier3, False)):
                cl.reset()
                ph = query.Phases()
                got = cl.answer(q["op"], arg, q["scope"], ph, merged)
                rec[mode] = {"local_ms": ph.local_s * 1000, "bytes": ph.bytes, "pages": ph.pages,
                             "rtt": ph.rtt, "ok": got == q["expected"]}
            scope_objs = {store.objects[rel] for _, rel in q["scope"] if rel}
            rec["lazy_batch_bytes"] = sum(row["batch_bytes_by_object"].get(dg, 0) for dg in scope_objs)
            rec["lazy_objects"] = len(scope_objs)
            samples.append(rec)
        store.nocache(False)
    rows = {cid: m["row"] for cid, m in mans.items()}
    lat = latency(samples, rows, profiles)
    log(f"queries {eco}: {answered} answered twice (merged / per-instance prefix), mismatches "
        f"{dict(mism)}; timed {len(samples)}")
    return {"mismatches": dict(mism), "examples": examples, "timed": len(samples), "answered": answered,
            "captured": len(wl["queries"]),
            "scope_not_covered": not_covered, "latency": lat}, samples


def latency(samples, rows, profiles):
    """p50/p95 per op, mode and network profile (ms)."""
    out = {}
    for prof in profiles:
        for op in ("declaration", "prefix", "references"):
            ss = [s for s in samples if s["op"] == op]
            if not ss:
                continue
            modes = {"cached": [], "tier1": [], "tier3": [], "tier3_lazy": []}
            for s in ss:
                r = rows[s["config"]]
                c, t = s["cached"], s["tier3"]
                modes["cached"].append(query.modeled_ms(c["local_ms"] / 1000, c["rtt"], c["bytes"], prof))
                modes["tier1"].append(query.modeled_ms(c["local_ms"] / 1000 + r["open_wall_s"], c["rtt"] + 1,
                                                       c["bytes"] + r["manifest_bytes"], prof))
                modes["tier3"].append(query.modeled_ms(t["local_ms"] / 1000 + r["tier3_wall_s"], t["rtt"] + 1,
                                                       t["bytes"] + r["batch_bytes"], prof))
                per_obj = r["tier3_wall_s"] / max(1, r["objects"])
                modes["tier3_lazy"].append(query.modeled_ms(
                    t["local_ms"] / 1000 + per_obj * s["lazy_objects"], t["rtt"] + 1,
                    t["bytes"] + s["lazy_batch_bytes"], prof))
            for mode, v in modes.items():
                out.setdefault(prof["name"], {}).setdefault(op, {})[mode] = {
                    "p50": common.pct(v, 50), "p95": common.pct(v, 95), "max": max(v), "n": len(v)}
    # Local only (no network), for reference.
    loc = {}
    for op in ("declaration", "prefix", "references"):
        ss = [s for s in samples if s["op"] == op]
        if ss:
            loc[op] = {m: {"p50": common.pct([s[m]["local_ms"] for s in ss], 50),
                           "p95": common.pct([s[m]["local_ms"] for s in ss], 95),
                           "bytes_p50": common.pct([s[m]["bytes"] for s in ss], 50),
                           "pages_p95": common.pct([s[m]["pages"] for s in ss], 95)}
                       for m in ("cached", "tier3")}
    out["local"] = loc
    return out


# ------------------------------------------------------------------ subtree DAG on the corpus

def corpus_dag(log=print):
    """Node keys per configuration; sharing within and across projects; tier simulation."""
    res = {}
    for eco in common.ECOSYSTEMS:
        locks = []
        for cdir in build.clients(eco):
            cfg = json.loads((build.CONFIGS / eco / f"{cdir.name}.json").read_text())
            client = build.load_client(eco, cdir)
            keys, cyc = closure.node_keys(closure.graph_of(eco, cfg))
            project = cdir.name.split("__")[0]
            rels = {closure.graph_of(eco, cfg)["nodes"][i]["release"] for i in keys}
            locks.append({"id": cdir.name, "project": project,
                          "lock_key": closure.lock_key(eco, build.lock_bytes(eco, client),
                                                       build.request_of(eco, client)),
                          "keys": set(keys.values()), "releases": rels})
        res[eco] = sharing(locks)
    return res


def sharing(locks):
    """Leave-one-out and cross-project sharing of node keys and releases; tier simulation."""
    if not locks:
        return {}
    by_key, by_rel = Counter(), Counter()
    proj_key, proj_rel = {}, {}
    for lk in locks:
        for k in lk["keys"]:
            by_key[k] += 1
            proj_key.setdefault(k, set()).add(lk["project"])
        for r in lk["releases"]:
            by_rel[r] += 1
            proj_rel.setdefault(r, set()).add(lk["project"])
    rows = []
    for lk in locks:
        n, nr = max(1, len(lk["keys"])), max(1, len(lk["releases"]))
        rows.append({
            "nodes": len(lk["keys"]), "releases": len(lk["releases"]),
            "node_shared_any": sum(1 for k in lk["keys"] if by_key[k] > 1) / n,
            "node_shared_other_project": sum(1 for k in lk["keys"] if len(proj_key[k] - {lk["project"]}))
            / n,
            "release_shared_other_project": sum(1 for r in lk["releases"]
                                                if len(proj_rel[r] - {lk["project"]})) / nr})
    # Tier simulation: locks arrive in lock-key order; the cache holds every node and lock seen.
    seen_nodes, seen_locks, tiers, hit = set(), set(), Counter(), []
    for lk in sorted(locks, key=lambda x: x["lock_key"]):
        if lk["lock_key"] in seen_locks:
            tiers["tier1"] += 1
            hit.append(1.0)
        else:
            f = len(lk["keys"] & seen_nodes) / max(1, len(lk["keys"]))
            hit.append(f)
            tiers["tier2" if f >= 0.5 else ("tier3_partial" if f > 0 else "tier3")] += 1
        seen_locks.add(lk["lock_key"])
        seen_nodes |= lk["keys"]
    agg = lambda k: {"median": common.median([r[k] for r in rows]),  # noqa: E731
                     "p10": common.pct([r[k] for r in rows], 10), "p90": common.pct([r[k] for r in rows], 90)}
    return {"locks": len(locks), "unique_nodes": len(by_key), "unique_releases": len(by_rel),
            "nodes_per_lock": agg("nodes"),
            "node_shared_any": agg("node_shared_any"),
            "node_shared_other_project": agg("node_shared_other_project"),
            "release_shared_other_project": agg("release_shared_other_project"),
            "tiers_in_order": dict(tiers),
            "node_hit_fraction_in_order": {"median": common.median(hit), "mean": statistics.fmean(hit)}}
