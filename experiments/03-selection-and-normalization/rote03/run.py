"""Measure lazy selected views against normalization on 00's real facts.

Per consumer configuration (one 00 project configuration and its closure):
  1. Selections under each producer policy (`all`, `first`, `last`).
  2. Lazy queries on the `all` selection; normalized queries on its clean
     NormalizedIndexRoot; both against the independent oracle (00's raw facts).
  3. Normalization cost (clean), convergence (`first` clean, then incremental to
     `last`, must equal `all`), withdrawals (incremental vs clean), storage,
     derivation records, and cross-configuration object reuse.
  4. History replay on a sample of configurations.

Timing boundaries: Python 3.14, one thread, objects served from an mmap'd pack
(sources) or an in-process map (normalized objects); no network. Every fetched
object is hashed and decoded inside the timed region. `cold` = a fresh client
per query; `session` = one client cache across a workload's query sequence.
`normalize_s` covers reading the admitted sources, merging and encoding.
"""

import json
import os
import platform
import random
import resource
import subprocess
import time
from collections import Counter, defaultdict
from compression import zstd
from datetime import datetime, timezone

from . import config as configmod, ext, paths, query, report, workload
from .model import NESTED, SEP
from .normalize import Normalizer
from .oracle import Oracle
from .select import select
from .stats import dist
from .tree import MemStore, Reader


def environment(cfg, manifest, profile, norm_id):
    def sh(cmd):
        try:
            return subprocess.run(cmd, capture_output=True, text=True, check=True,
                                  cwd=paths.HERE).stdout.strip()
        except (OSError, subprocess.CalledProcessError):
            return None
    return {"commit": sh(["git", "rev-parse", "HEAD"]),
            "dirty": bool(sh(["git", "status", "--porcelain", "--", "."])),
            "os": platform.platform(), "machine": platform.machine(),
            "cpu": sh(["sysctl", "-n", "machdep.cpu.brand_string"]) or platform.processor(),
            "cpu_count": os.cpu_count(), "python": platform.python_version(),
            "niceness": os.nice(0), "threads": 1,
            "config": cfg["_path"], "config_sha256": cfg["_sha256"],
            "workload": manifest["definition"], "workload_digest": manifest["digest"],
            "pack_sha256": manifest["pack_sha256"], "base_view": manifest["base_view"],
            "encoding": cfg["encoding"]["id"], "hash": cfg["encoding"]["hash"],
            "layout": profile.identity, "normalization": norm_id,
            "imported_from_02": ext.digests(), "seed": cfg["queries"]["seed"],
            "loadavg_start": os.getloadavg(),
            "command": "make -C experiments/03-selection-and-normalization run"}


# ------------------------------------------------------------------ queries

def make_queries(rng, facts, q):
    insts = sorted(facts)
    with_decls = [i for i in insts if facts[i]["declarations"]]
    with_exports = [i for i in insts if facts[i]["exports"]]
    out = {"decl": [], "prefix": [], "refs": []}
    for _ in range(q["decl_present"]):
        i = rng.choice(with_decls)
        out["decl"].append((i, rng.choice(sorted(facts[i]["declarations"]))))
    for n in range(q["decl_absent"]):
        i = rng.choice(with_decls)
        path, _, kind = rng.choice(sorted(facts[i]["declarations"])).partition("|")
        key = f"{path}_absent{n}|{kind}"
        assert key not in facts[i]["declarations"]
        out["decl"].append((i, key))
    for _ in range(q["prefix"]):
        i = rng.choice(with_exports)
        last = rng.choice(sorted(facts[i]["exports"])).split("|", 1)[0].rsplit("::", 1)[-1]
        n = rng.randint(min(q["prefix_min_len"], len(last)), min(q["prefix_max_len"], len(last)))
        out["prefix"].append((last[:n],))
    targets = sorted({r["target"] for i in insts for r in facts[i].get("references") or ()})
    for _ in range(q["refs"] if targets else 0):
        out["refs"].append((rng.choice(targets),))
    rng.shuffle(out["decl"])
    return out


def run_queries(view, store, profile, oracle, qs):
    """Cold and session samples for each op; answers checked against the oracle."""
    samples, mismatches = {}, []
    for op, args_list in qs.items():
        session = Reader(store, profile)
        rows = []
        for args in args_list:
            cold = Reader(store, profile)
            t0 = time.perf_counter()
            a = query.run(view, cold, op, args)
            t1 = time.perf_counter()
            b0, o0 = session.bytes, session.objects
            t2 = time.perf_counter()
            query.run(view, session, op, args)
            t3 = time.perf_counter()
            ok = query.comparable(a) == query.comparable(oracle.run(op, args))
            if not ok:
                mismatches.append({"engine": view.kind, "op": op, "args": list(args)})
            rows.append({"args": list(args), "rows": len(a["rows"]), "complete": a["complete"],
                         "cold_s": t1 - t0, "cold_objects": cold.objects,
                         "cold_bytes": cold.bytes, "session_s": t3 - t2,
                         "session_objects": session.objects - o0,
                         "session_bytes": session.bytes - b0, "match": ok})
        samples[op] = rows
    return samples, mismatches


# ------------------------------------------------------------------ break-even

def break_even(norm_cost, lazy, norm, key):
    """Smallest q with norm_cost + sum(norm[:q]) <= sum(lazy[:q]); extrapolated past the
    sample with the mean of each series' second half (steady state). None = never."""
    lz = [r[key] for r in lazy]
    nz = [r[key] for r in norm]
    acc_l = acc_n = 0.0
    for q, (a, b) in enumerate(zip(lz, nz), start=1):
        acc_l += a
        acc_n += b
        if norm_cost + acc_n <= acc_l:
            return {"queries": q, "extrapolated": False}
    if not lz:
        return {"queries": None, "extrapolated": False}
    h = len(lz) // 2
    wl = sum(lz[h:]) / max(1, len(lz) - h)
    wn = sum(nz[h:]) / max(1, len(nz) - h)
    if wl <= wn:
        return {"queries": None, "extrapolated": True, "lazy_steady": wl, "norm_steady": wn}
    extra = (norm_cost + acc_n - acc_l) / (wl - wn)
    return {"queries": len(lz) + int(extra) + 1, "extrapolated": True,
            "lazy_steady": wl, "norm_steady": wn}


def cold_break_even(cost, lazy, norm, key):
    ml = sum(r[key] for r in lazy) / max(1, len(lazy))
    mn = sum(r[key] for r in norm) / max(1, len(norm))
    if ml <= mn:
        return {"queries": None, "lazy_mean": ml, "norm_mean": mn}
    return {"queries": int(cost / (ml - mn)) + 1, "lazy_mean": ml, "norm_mean": mn}


# ------------------------------------------------------------------ helpers

def reachable_bytes(store, profile, roots):
    """Total placeholder bytes of every object reachable from the given source roots."""
    seen, total = set(), 0
    reader = Reader(store, profile)
    stack = list(roots)
    while stack:
        oid = stack.pop()
        if oid in seen:
            continue
        seen.add(oid)
        b = reader.body(oid)
        total += len(store.get(oid))
        role = b["_role"]
        if role == "layer-root":
            stack += [d["id"] for d in b["facets"].values()]
        elif role in ("facet-root", "node"):
            for d in b["children"]:
                if d["kind"] == "leaf":
                    if d["id"] not in seen:
                        seen.add(d["id"])
                        total += d["len"]
                else:
                    stack.append(d["id"])
    return total, len(seen)


def history_sample(consumers, n):
    ordered = sorted(consumers, key=lambda c: (len(consumers[c]["closure"]), c))
    if n >= len(ordered):
        return set(ordered)
    return {ordered[round(i * (len(ordered) - 1) / (n - 1))] for i in range(n)}


def replay(norm, mk, layers, dups, seed, n_dup):
    """Admit layers one at a time in a seeded order, interleaving duplicate add/withdraw."""
    rng = random.Random(seed)
    order = list(layers)
    rng.shuffle(order)
    extra = rng.sample(dups, min(n_dup, len(dups)))
    shown, status, steps = [], {}, []
    n = norm.clean(mk([], {}))
    for rec in order:
        shown.append(rec)
        n = norm.update(n, mk(shown, status))
        steps.append(n.seconds)
        if extra and rng.random() < 0.3:
            e = extra.pop()
            shown.append(e)
            n = norm.update(n, mk(shown, status))
            status[e["layer"]] = "withdrawn"
            n = norm.update(n, mk(shown, status))
            steps += [n.seconds]
    for e in extra:
        shown.append(e)
        status[e["layer"]] = "withdrawn"
    final = mk(shown, status)
    n = norm.update(n, final)
    return n, final, steps


# ------------------------------------------------------------------ main

def main():
    workload.require_built()
    cfg = configmod.load()
    profile = configmod.profile(cfg)
    manifest, src = workload.open_sources()
    if manifest["layout"] != profile.identity:
        raise SystemExit("build/sources was encoded under another layout profile: "
                         "run `make clean build`")
    env = environment(cfg, manifest, profile, Normalizer(profile, src, MemStore(), scope="",
                                                          context="").identity)
    consumers = manifest["consumers"]
    by_producer = defaultdict(list)
    for r in manifest["layers"]:
        by_producer[r["instance"]].append(r)
    inputs = manifest["inputs"]
    scope = cfg["selection"]["scope"]
    trust = cfg["selection"]["trust"]
    hist = history_sample(consumers, cfg["history"]["configurations"])
    seen_norm = {}                      # normalized ObjectId -> bytes (cross-config reuse)
    seen_src = set()
    per, samples = [], []
    started = time.time()
    for ci, (name, cons) in enumerate(sorted(consumers.items()), start=1):
        closure = cons["closure"]
        context = {"target": cons["target"],
                   "closure": profile.hasher.digest("\n".join(closure).encode())}
        catalog = [r for i in closure for r in by_producer[i]]

        def mk(records, status, policy="all", closure=closure, context=context):
            return select(profile.hasher, records, closure=closure, context=context,
                          scope=scope, base_view=manifest["base_view"],
                          profiles={"layout": profile.identity,
                                    "normalization": env["normalization"]},
                          policy={"producer": policy}, trust=trust, status=status)

        sels = {p: mk(catalog, {}, p) for p in cfg["selection"]["policies"]}
        s_all = sels["all"]
        facts = {}
        for r in s_all.admitted:
            if r["instance"] not in facts:
                meta = inputs[r["facts_digest"]]
                facts[r["instance"]] = workload.load_facts(paths.EXP00_FACTS / meta["path"],
                                                           r["facts_digest"])
        oracle = Oracle(closure, {i: [f] for i, f in facts.items()})
        qs = make_queries(random.Random(f"{cfg['queries']['seed']}:{name}"), facts, cfg["queries"])

        # Lazy.
        lazy_samples, mism = run_queries(query.LazyView(s_all), src, profile, oracle, qs)
        # Normalization (clean) and normalized queries.
        out = MemStore()
        norm = Normalizer(profile, src, out, scope=scope, context=context)
        n = norm.clean(s_all)
        norm_samples, mism2 = run_queries(query.NormalizedView(n), n.store, profile, oracle, qs)
        mism += mism2
        receipt = norm.receipt(n, s_all)
        new_objs = dict(out.objs)       # before withdrawals add objects to `out`

        # Convergence: other producer policies select different layers, same facts.
        conv = {}
        norm2 = Normalizer(profile, src, MemStore(), scope=scope, context=context)
        n_first = norm2.clean(sels["first"])
        n_last = norm2.update(n_first, sels["last"])
        conv = {"selection_roots_distinct": len({s.root for s in sels.values()}),
                "first_equal": n_first.root == n.root, "last_incremental_equal":
                n_last.root == n.root, "last_incremental_s": n_last.seconds,
                "last_instances_changed": n_last.stats["instances_changed"]}

        # Withdrawals.
        rng = random.Random(f"{cfg['queries']['seed']}:withdraw:{name}")
        multi = sorted(i for i in closure if len(by_producer[i]) >= 2)
        sole = sorted(i for i in closure if len(by_producer[i]) == 1)
        withdrawals = []
        for kind, pool, k in (("duplicate", multi, cfg["withdrawals"]["duplicate"]),
                              ("sole", sole, cfg["withdrawals"]["sole"])):
            for inst in rng.sample(pool, min(k, len(pool))):
                layer = sorted(r["layer"] for r in by_producer[inst])[0]
                s2 = mk(catalog, {layer: "withdrawn"})
                inc = Normalizer(profile, src, n.store.out, scope=scope,
                                 context=context).update(n, s2)
                t0 = time.perf_counter()
                lazy_sel = mk(catalog, {layer: "withdrawn"})
                lazy_s = time.perf_counter() - t0
                cl = Normalizer(profile, src, MemStore(), scope=scope, context=context).clean(s2)
                withdrawals.append({
                    "kind": kind, "instance": inst, "incremental_s": inc.seconds,
                    "clean_s": cl.seconds, "lazy_reselect_s": lazy_s,
                    "root_equal": inc.root == cl.root, "root_changed": inc.root != n.root,
                    "selection_changed": lazy_sel.root != s_all.root,
                    "leaves_encoded": inc.stats["encoded_leaf"],
                    "leaves_reused": inc.stats["leaves_reused"],
                    "records_cut": inc.stats["records_cut"],
                    "bytes_read": inc.stats["bytes_read"],
                    "bytes_written": inc.stats["bytes_written"],
                    "dirty_keys": inc.stats["dirty_keys"]})

        # History replay.
        history = None
        if name in hist:
            dups = [r for i in multi for r in by_producer[i]]
            hn = Normalizer(profile, src, MemStore(), scope=scope, context=context)
            t0 = time.perf_counter()
            hres, hfinal, steps = replay(hn, mk, s_all.admitted, dups,
                                         f"{cfg['queries']['seed']}:history:{name}",
                                         cfg["history"]["duplicate_withdrawals"])
            history = {"steps": len(steps), "seconds": time.perf_counter() - t0,
                       "step_s": dist(steps), "final_selection_equal": hfinal.root == s_all.root,
                       "root_equal": hres.root == n.root}

        # Storage, reuse and derivation records.
        roots = sorted({r["source_root"] for r in s_all.admitted})
        src_bytes, src_objects = reachable_bytes(src, profile, roots)
        reused_bytes = sum(len(d) for o, d in new_objs.items() if o in seen_norm)
        reused_objs = sum(1 for o in new_objs if o in seen_norm)
        for o, d in new_objs.items():
            seen_norm[o] = len(d)
        src_seen_before = len(set(roots) & seen_src)
        seen_src.update(roots)
        lazy_cost = {op: dist([r["cold_s"] for r in lazy_samples[op]]) for op in qs}
        row = {
            "consumer": name, "project": cons["project"], "target": cons["target"],
            "closure": len(closure), "admitted_layers": len(s_all.admitted),
            "distinct_sources": len(roots),
            "instances_multi_producer": len(multi),
            "selection_roots": {p: s.root for p, s in sels.items()},
            "selection_descriptor_bytes": s_all.bytes,
            "normalized_root": n.root, "normalize_s": n.seconds,
            "normalize": dict(n.stats), "conflicts": sum(n.conflicts.values()),
            "receipt_bytes": len(receipt),
            "source_bytes": src_bytes, "source_objects": src_objects,
            "normalized_new_bytes": sum(len(d) for d in new_objs.values()),
            "normalized_new_objects": len(new_objs),
            # Bytes the instance id adds to every flat row (`<instance>\x1f` per key).
            "instance_infix_bytes": (n.stats["name_rows"] + n.stats["ref_rows"])
            * (len(closure[0]) + 1 if closure else 0),
            "normalized_reused_from_earlier_configs": {"objects": reused_objs,
                                                       "bytes": reused_bytes},
            "source_roots_seen_in_earlier_configs": src_seen_before,
            "convergence": conv, "withdrawals": withdrawals, "history": history,
            "mismatches": mism,
            "lazy_cold_s": lazy_cost,
            "break_even": {}, "per_query": {}}
        for op in qs:
            lz, nz = lazy_samples[op], norm_samples[op]
            if not lz:
                continue
            row["break_even"][op] = {
                "session_s": break_even(n.seconds, lz, nz, "session_s"),
                "cold_s": cold_break_even(n.seconds, lz, nz, "cold_s"),
                "cold_bytes": cold_break_even(n.stats["bytes_read"], lz, nz, "cold_bytes")}
            row["per_query"][op] = {
                eng: {k: dist([r[k] for r in rs]) for k in
                      ("cold_s", "cold_objects", "cold_bytes", "session_s", "session_bytes")}
                for eng, rs in (("lazy", lz), ("normalized", nz))}
        per.append(row)
        samples.append({"consumer": name, "lazy": lazy_samples, "normalized": norm_samples})
        be = {op: row["break_even"][op]["session_s"]["queries"] for op in row["break_even"]}
        print(f"[{ci}/{len(consumers)}] {name}: closure {len(closure)}, normalize "
              f"{n.seconds:.2f} s, break-even (session s) {be}, mismatches {len(mism)}, "
              f"conv {conv['first_equal'] and conv['last_incremental_equal']}, "
              f"withdrawals ok {all(w['root_equal'] for w in withdrawals)}"
              + (f", history ok {history['root_equal']}" if history else "")
              + f" [{time.time() - started:.0f} s]", flush=True)

    env["loadavg_end"] = os.getloadavg()
    env["maxrss_bytes"] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    env["seconds"] = time.time() - started
    summary = report.summarize(cfg, env, manifest, per)
    run_id = (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-"
              + (env["commit"] or "nocommit")[:8])
    outdir = paths.RESULTS / run_id
    outdir.mkdir(parents=True, exist_ok=True)
    (outdir / "summary.json").write_text(json.dumps(summary, indent=1, sort_keys=True))
    (outdir / "configs.json.zst").write_bytes(
        zstd.compress(json.dumps(per, sort_keys=True).encode(), level=3))
    (outdir / "samples.json.zst").write_bytes(
        zstd.compress(json.dumps(samples, sort_keys=True).encode(), level=3))
    (outdir / "report.md").write_text(report.render(summary, run_id))
    print(f"results/{run_id}: {summary['verdict']['line']}", flush=True)
    # A correctness failure is a measurement result (reported, budget fails), not a
    # harness error; integrity errors (bad object ids, missing inputs) raise above.


if __name__ == "__main__":
    main()
