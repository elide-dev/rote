"""Measure every candidate layout on workload-v1 and the synthetic extremes.

Timing boundaries: `encode_ms` is one clean encode of one unit from its records
in memory. `cold_ms` is a new client (bootstrap fetch + verification) plus the
lookup; `lookup_ms` is the lookup alone after bootstrap. Objects are served from
an in-process map of canonical bytes, so no network or disk time is included:
round trips and requests are reported as counts for a network model to price.
Every fetched object is hashed and validated inside the timed region. Python
3.14 single-threaded; another process may share the host (load average is
recorded).
"""

import json
import os
import platform
import random
import subprocess
import time
import tracemalloc
from collections import Counter, defaultdict
from compression import zstd
from datetime import datetime, timezone

from . import config as configmod, edits, fixtures, paths, report, workload
from .client import Client, Oracle, exact, owned, prefix_end
from .layout import ALIGNED_FACETS, ResourceLimited

HOVER = ("declarations", "types", "documentation")
DATA_ROLES = ("leaf", "outline")


# ------------------------------------------------------------------ queries

def make_queries(unit, rng, q):
    f = unit["facets"]
    decls = [k for k, _ in f["declarations"]]
    out = []
    for _ in range(min(q["hover_present"], len(decls))):
        k = rng.choice(decls)
        out.append(("hover", k, [(fa,) + exact(k) for fa in HOVER]))
    for i in range(q["hover_absent"]):
        k = rng.choice(decls) if decls else "a|fn"
        path, _, kind = k.partition("|")
        absent = [f"{path}_absent{i}|{kind}", f"{path[:-1]}|{kind}" if len(path) > 1 else "!|fn"]
        k = next((a for a in absent if a not in set(decls)), absent[0] + "x")
        out.append(("hover-absent", k, [(fa,) + exact(k) for fa in HOVER]))
    exports = [k for k, _ in f["exports"]]
    for _ in range(q["prefix"] if exports else 0):
        e = rng.choice(exports).partition("|")[0]
        n = rng.randint(min(q["prefix_min_len"], len(e)), len(e))
        p = e[:n]
        out.append(("prefix", p, [("exports", p, prefix_end(p))]))
    if f["occurrences"] is None:
        owners = decls          # not analyzed: every answer must be "unknown"
    else:
        owners = sorted({k.split("\x1f", 1)[0] for k, _ in f["occurrences"]} & set(decls))
    for _ in range(q["occurrences"] if owners else 0):
        k = rng.choice(owners)
        out.append(("occurrences", k, [("occurrences",) + owned(k)]))
    return out


def run_query(lay, st, oracle, kind, key, qs):
    t0 = time.perf_counter()
    client = Client(lay, st.root, st.objs.__getitem__)
    t1 = time.perf_counter()
    got = client.lookup(qs)
    t2 = time.perf_counter()
    want = [oracle.answer(*q) for q in qs]
    return {"op": kind, "requests": client.trace.requests,
            "round_trips": client.trace.round_trips, "bytes": client.trace.bytes,
            "validated": client.trace.validated, "rows": sum(len(r) for _, r in got),
            "status": "unknown" if any(s != "complete" for s, _ in got) else "complete",
            "bootstrap_requests": client.bootstrap.requests,
            "bootstrap_bytes": client.bootstrap.bytes,
            "cold_ms": (t2 - t0) * 1e3, "lookup_ms": (t2 - t1) * 1e3,
            "mismatch": got != want}


# ------------------------------------------------------------------ per unit

def size_stats(lay, st, unit):
    by_role = Counter()
    count_role = Counter()
    for oid, data in st.objs.items():
        by_role[st.roles[oid]] += len(data)
        count_role[st.roles[oid]] += 1
    empties = 0
    if lay.aligned:
        empties = sum(1 for f in ALIGNED_FACETS for e in st.facets[f].ranges
                      if e.desc["kind"] == "empty")
    total = sum(by_role.values())
    _, root = lay.encoding.decode(st.objs[st.root])
    stored = sum(f["count"] for f in root["facets"].values())
    logical = sum(len(r) for r in unit["facets"].values() if r is not None)
    return {"row_count_mismatch": abs(stored - logical),"bytes": total, "objects": len(st.objs), "bytes_by_role": dict(by_role),
            "objects_by_role": dict(count_role),
            "metadata_bytes": total - sum(by_role[r] for r in DATA_ROLES),
            "bootstrap_bytes": sum(len(st.objs[o]) for o in st.bundle),
            "bootstrap_objects": len(st.bundle), "empty_range_descriptors": empties,
            "max_depth": max(st.depth.values()) if st.depth else 0,
            "ranges": len(st.ranges) if st.ranges else None}


def edit_measure(lay, st, new_unit, dirty, logical):
    t0 = time.perf_counter()
    inc = lay.encode(new_unit, st, dirty)
    t1 = time.perf_counter()
    clean = lay.encode(new_unit)
    t2 = time.perf_counter()
    new = set(inc.objs) - set(st.objs)
    new_bytes = sum(len(inc.objs[o]) for o in new)
    roles = Counter(inc.roles[o] for o in new)
    oracle = Oracle(new_unit)
    mismatches = 0
    for f, keys in dirty.items():
        for k in sorted(keys)[:4]:
            owner = k.split("\x1f", 1)[0]
            qs = [(fa,) + exact(owner) for fa in HOVER] + [("occurrences",) + owned(owner)]
            c = Client(lay, inc.root, inc.objs.__getitem__)
            mismatches += c.lookup(qs) != [oracle.answer(*q) for q in qs]
    return {"new_objects": len(new), "new_bytes": new_bytes, "logical_bytes": logical,
            "amplification": new_bytes / logical if logical else None,
            "new_by_role": dict(roles), "records_cut": inc.stats["records_cut"],
            "leaves_encoded": inc.stats["leaves_encoded"],
            "inc_ms": (t1 - t0) * 1e3, "clean_ms": (t2 - t1) * 1e3,
            "root_mismatch": inc.root != clean.root or set(inc.objs) != set(clean.objs),
            "answer_mismatches": mismatches}


def shuffled(unit, rng):
    out = {"facets": {}}
    for f, recs in unit["facets"].items():
        if recs is None:
            out["facets"][f] = None
        else:
            r = list(recs)
            rng.shuffle(r)
            out["facets"][f] = r
    return out


# ------------------------------------------------------------------ fixtures

def run_fixtures(lays, cfg):
    out = {}
    for name, unit in fixtures.catalog().items():
        rows = {}
        for lay in lays:
            try:
                st = lay.encode(unit)
            except ResourceLimited as e:
                rows[lay.id] = {"status": "refused", "reason": e.reason, "detail": e.detail}
                continue
            row = {"status": "encoded", **size_stats(lay, st, unit)}
            oracle = Oracle(unit)
            qs = make_queries(unit, random.Random(f"{cfg['queries']['seed']}:{name}"),
                              cfg["queries"])
            samples = [run_query(lay, st, oracle, *q) for q in qs]
            row["query_mismatches"] = sum(s["mismatch"] for s in samples)
            row["unknown_answers"] = sum(s["status"] == "unknown" for s in samples)
            row["hover_requests_max"] = max((s["requests"] for s in samples
                                             if s["op"].startswith("hover")), default=None)
            decls = [k for k, _ in unit["facets"]["declarations"]]
            first_n = (st.ranges[0][3] if lay.aligned else
                       st.facets["declarations"].groups[0].n) if decls else 0
            edits_out = {}
            for label, key in (("insert-at-front", decls[0] if decls else None),
                               ("insert-near-forced-cut",
                                decls[first_n - 1] if decls and first_n > 1 else None)):
                if key is None:
                    continue
                new_unit, dirty, logical = edits.insert_before(unit, key)
                edits_out[label] = edit_measure(lay, st, new_unit, dirty, logical)
            res = edits.apply(unit, "doc_edit", random.Random(1))
            if res:
                edits_out["doc_edit"] = edit_measure(lay, st, *res)
            row["edits"] = edits_out
            rows[lay.id] = row
        out[name] = rows
        print(f"fixture {name}: " + ", ".join(
            f"{k}={'refused:' + v['reason'] if v['status'] == 'refused' else v['objects']}"
            for k, v in rows.items()), flush=True)
    return out


# ------------------------------------------------------------------ main

def environment(cfg, manifest, lays):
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
            "config": cfg["_path"], "config_sha256": cfg["_sha256"],
            "workload": manifest["definition"], "workload_digest": manifest["digest"],
            "encoding": cfg["encoding"]["id"], "hash": cfg["encoding"]["hash"],
            "layouts": {l.id: l.identity for l in lays},
            "loadavg_start": os.getloadavg(), "threads": 1,
            "command": "make -C experiments/02-storage-layout run"}


def edit_sample(entries, n):
    ordered = sorted(entries, key=lambda e: (e["records"], e["key"]))
    if n >= len(ordered):
        return {e["key"] for e in ordered}
    return {ordered[round(i * (len(ordered) - 1) / (n - 1))]["key"] for i in range(n)}


def main():
    workload.require_00()
    if not workload.MANIFEST.is_file():
        raise SystemExit("build/workload/manifest.json missing: run `make build` first")
    cfg = configmod.load()
    lays = configmod.layouts(cfg)
    manifest = json.loads(workload.MANIFEST.read_text())
    env = environment(cfg, manifest, lays)
    entries = manifest["units"]
    sample = edit_sample(entries, cfg["edits"]["units"])
    memory_units = {e["key"] for e in sorted(entries, key=lambda e: -e["records"])
                    [:cfg["edits"]["memory_units"]]}
    per = {l.id: defaultdict(list) for l in lays}
    refused = {l.id: [] for l in lays}
    store = {l.id: {} for l in lays}
    unit_rows = []
    samples = []
    nondeterministic = Counter()
    started = time.time()
    for n, entry in enumerate(entries, start=1):
        key = entry["key"]
        unit = workload.load_unit(key)
        oracle = Oracle(unit)
        qs = make_queries(unit, random.Random(f"{cfg['queries']['seed']}:{key}"),
                          cfg["queries"])
        row = {"key": key, "package": entry["package"], "records": entry["records"],
               "layouts": {}}
        for lay in lays:
            t0 = time.perf_counter()
            try:
                st = lay.encode(unit)
            except ResourceLimited as e:
                refused[lay.id].append({"key": key, "reason": e.reason, "detail": e.detail})
                continue
            enc_ms = (time.perf_counter() - t0) * 1e3
            s = size_stats(lay, st, unit)
            s["encode_ms"] = enc_ms
            for oid, data in st.objs.items():
                store[lay.id][oid] = len(data)
            for q in qs:
                r = run_query(lay, st, oracle, *q)
                r["layout"], r["unit"] = lay.id, key
                samples.append(r)
            if key in memory_units:
                tracemalloc.start()
                lay.encode(unit)
                s["encode_peak_bytes"] = tracemalloc.get_traced_memory()[1]
                tracemalloc.stop()
            if key in sample:
                again = lay.encode(shuffled(unit, random.Random(key)))
                if again.root != st.root or set(again.objs) != set(st.objs):
                    nondeterministic[lay.id] += 1
                s["edits"] = {}
                for kind in cfg["edits"]["kinds"]:
                    res = edits.apply(unit, kind, random.Random(f"{cfg['queries']['seed']}:"
                                                                f"{key}:{kind}"))
                    if res is not None:
                        s["edits"][kind] = edit_measure(lay, st, *res)
            row["layouts"][lay.id] = s
        unit_rows.append(row)
        if n % 50 == 0 or n == len(entries):
            print(f"run: {n}/{len(entries)} units, {time.time() - started:.0f}s", flush=True)
    env["loadavg_end"] = os.getloadavg()
    env["elapsed_s"] = time.time() - started
    fixture_rows = run_fixtures(lays, cfg)
    result = report.summarize(cfg, env, lays, unit_rows, samples, refused, store,
                              nondeterministic, fixture_rows, manifest)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = paths.RESULTS / f"{stamp}-{(env['commit'] or 'nogit')[:8]}"
    out.mkdir(parents=True, exist_ok=True)
    (out / "summary.json").write_text(json.dumps(result, indent=1, sort_keys=True,
                                                 default=str))
    (out / "units.json.zst").write_bytes(zstd.compress(json.dumps(unit_rows).encode(), 10))
    (out / "samples.json.zst").write_bytes(zstd.compress(json.dumps(samples).encode(), 10))
    (out / "report.md").write_text(report.render(result, cfg))
    print(f"wrote {out.relative_to(paths.HERE)}/report.md", flush=True)
    bad = result["correctness_failures"]
    if bad:
        raise SystemExit(f"correctness failures: {bad} (measurement recorded in the report)")
