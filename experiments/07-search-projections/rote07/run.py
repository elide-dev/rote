"""`make run`: quality, exact-operation correctness, costs and maintenance on the real corpus.

Writes results/<utc>-<commit>/{summary.json, report.md, samples.json.zst}.
Exits nonzero after writing the report if an exact operation disagrees with
the independent reference, a hit's binding differs from the raw facts, the
index is nondeterministic, maintenance diverges from a clean rebuild, a
withdrawn unit leaks into an answer, or a stale cursor is accepted.
"""

import gc
import hashlib
import json
import os
import platform
import random
import resource
import subprocess
import sys
import time
import tomllib
from compression import zstd
from datetime import datetime, timezone

from . import corpus, index, judgments, maintenance, metrics, paths, project, reference, report

CONFIG = paths.CONFIG / "evaluation-v1.toml"
TOP_BINDINGS = 10   # bindings of every entry in each query's top-10 hits are checked


def load_config():
    raw = CONFIG.read_bytes()
    cfg = tomllib.loads(raw.decode())
    cfg["_path"] = str(CONFIG.relative_to(paths.HERE))
    cfg["_sha256"] = hashlib.sha256(raw).hexdigest()
    return cfg


def environment(cfg, manifest):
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
            "profile": manifest["profile"], "profile_id": manifest["profile_id"],
            "projections_digest": hashlib.sha256(project.MANIFEST.read_bytes()).hexdigest(),
            "nice": os.nice(0), "threads": 1, "loadavg_start": os.getloadavg(),
            "command": "make -C experiments/07-search-projections run"}


def configurations(cfg):
    r = cfg["ranking"]
    return {name: {"weights": c["weights"], "k1": r["k1"], "b": r["b"],
                   "max_candidates": r["max_candidates"]}
            for name, c in cfg["configs"].items()}


def sizes(serialized):
    out = {}
    for name, blob in serialized.items():
        out[name] = {"bytes": len(blob), "zst_bytes": len(zstd.compress(blob, level=3))}
    out["total"] = {k: sum(v[k] for v in out.values()) for k in ("bytes", "zst_bytes")}
    return out


def ranked_queries(idx, queries, confs, top_k, reps):
    """Every query under every configuration; the first repetition gives results."""
    results = {c: {} for c in confs}
    samples = {c: {} for c in confs}
    for rep in range(reps):
        for cname, conf in confs.items():
            gc.collect()
            gc.disable()
            for q in queries:
                t0 = time.perf_counter_ns()
                res = idx.search(q["query"], conf, top_k)
                dt = time.perf_counter_ns() - t0
                samples[cname].setdefault(q["id"], []).append(dt / 1e6)
                if rep == 0:
                    results[cname][q["id"]] = res
            gc.enable()
    return results, samples


def quality(idx, queries, results, samples, confs):
    out = {}
    for cname in confs:
        cells = {}
        for q in queries:
            res = results[cname][q["id"]]
            ranked = [g for g, _, _ in res["hits"]]
            m = metrics.ranking(ranked, q["relevant"])
            top = res["hits"][:10]
            versions = {}
            for g, _, _ in top:
                pkg, path, kind = g.split("|")
                versions.setdefault((pkg.rsplit("@", 1)[0], path, kind), set()).add(pkg)
            m["entries_per_hit_top10"] = (sum(len(e) for _, _, e in top) / len(top)) if top else 0.0
            m["cross_version_dup_slots_top10"] = sum(len(v) - 1 for v in versions.values())
            m["empty"] = 1.0 if not res["hits"] else 0.0
            for key in ((q["type"], q["split"]), (q["type"], "all")):
                cell = cells.setdefault(key, {"metrics": {}, "latency_ms": [], "lists": [],
                                              "postings_read": [], "candidates": [], "truncated": 0,
                                              "relevant_sizes": []})
                for k, v in m.items():
                    cell["metrics"].setdefault(k, []).append(v)
                cell["latency_ms"] += samples[cname][q["id"]]
                cell["lists"].append(res["lists"])
                cell["postings_read"].append(res["postings_read"])
                cell["candidates"].append(res["candidates"])
                cell["truncated"] += int(res["truncated"])
                cell["relevant_sizes"].append(len(q["relevant"]))
        out[cname] = {f"{t}/{s}": {
            "n": len(c["lists"]),
            "metrics": {k: metrics.mean(v) for k, v in c["metrics"].items()},
            "latency_ms": metrics.dist(c["latency_ms"]),
            "lists": metrics.dist(c["lists"]), "postings_read": metrics.dist(c["postings_read"]),
            "candidates": metrics.dist(c["candidates"]), "truncated": c["truncated"],
            "relevant_size": metrics.dist(c["relevant_sizes"])}
            for (t, s), c in sorted(cells.items())}
        all_lat = [x for q in queries for x in samples[cname][q["id"]]]
        out[cname]["_all"] = {"latency_ms": metrics.dist(all_lat)}
    return out


def relationship_coverage(idx):
    """Where indexed reference occurrences point (SEARCH-10: kept distinct)."""
    decl = {idx.decl_target(e) for e in idx.entries}
    live_keys = {u["self_key"] for u in idx.units.values()}
    cats = {}
    for t, d in idx.refs.items():
        n = sum(len(o) for o in d.values())
        key, _, rest = t.partition("|")
        if key == "toolchain":
            c = "toolchain (std; no exact context)"
        elif key == "url":
            c = "external URL (version, not exact context)"
        elif key.startswith("crate:"):
            c = "inexact crate (not a direct extern)"
        elif key.startswith("unproduced:"):
            c = "unresolved (target unit not produced)"
        elif rest.startswith("src:"):
            c = "source span in same unit (local/unpathed item)"
        elif "#" in rest:
            c = "member of a declaration (#anchor)"
        elif t in decl:
            c = "declaration in corpus"
        elif key in live_keys:
            c = "admitted unit, no public declaration at URL"
        elif len(key) == 64:
            c = "exact unit not in corpus"
        else:
            c = "other"
        cats[c] = cats.get(c, 0) + n
    total = sum(cats.values())
    referenced = sum(1 for e in idx.entries if idx.decl_target(e) in idx.refs)
    return {"occurrences": total, "categories": dict(sorted(cats.items(), key=lambda kv: -kv[1])),
            "entries": len(idx.entries), "entries_with_references": referenced,
            "units_without_references": sum(1 for u in idx.units.values() if not u["refs_produced"])}


def exact_checks(idx, rows, c, queries, negatives, cfg, results, confs):
    admitted = set(idx.units)
    names = sorted({q["query"] for q in queries if q["type"] == "name"})
    name_mism, name_samples = 0, []
    for name in names + negatives:
        got, want = idx.exact_name(name), reference.exact_name(c, name, admitted)
        if got != want:
            name_mism += 1
            name_samples.append({"name": name, "got": len(got), "want": len(want)})
    neg_nonempty = sum(1 for n in negatives if idx.exact_name(n))
    # References to a declaration: referenced and uniform subjects (sampled from raw facts).
    rng = random.Random(f"{cfg['queries']['seed']}:refs")
    eids = sorted(c.entries)
    referenced = [e for e in eids
                  if reference.raw_targets(*c.entries[e]) & c.targets]
    subjects = sorted(set(rng.sample(referenced, min(len(referenced), cfg["queries"]["refs_referenced_subjects"]))) |
                      set(rng.sample(eids, cfg["queries"]["refs_random_subjects"])))
    hit_entries = sorted({e for r in results.values() for res in r.values()
                          for _, _, es in res["hits"][:TOP_BINDINGS] for e in es})
    t0 = time.process_time()
    ref_answers, bindings = reference.answers(rows, admitted, subjects, hit_entries, c)
    ref_cpu = time.process_time() - t0
    refs_mism, refs_samples, sizes_, lat = 0, [], [], []
    for e in subjects:
        t1 = time.perf_counter_ns()
        got = idx.refs_to(e)
        lat.append((time.perf_counter_ns() - t1) / 1e6)
        want = ref_answers[e]
        sizes_.append(len(want))
        if got != want:
            refs_mism += 1
            refs_samples.append({"subject": e, "got": len(got), "want": len(want),
                                 "missing": len(set(want) - set(got)), "extra": len(set(got) - set(want))})
    bind_err, bind_samples = 0, []
    for e in hit_entries:
        got = idx.binding(e)
        got.pop("payload")
        if bindings.get(e) != got:
            bind_err += 1
            if len(bind_samples) < 10:
                bind_samples.append({"entry": e, "got": got, "want": bindings.get(e)})
    return {"exact_name": {"queries": len(names) + len(negatives), "positive": len(names),
                           "negative": len(negatives), "mismatches": name_mism,
                           "negative_nonempty": neg_nonempty, "samples": name_samples[:10]},
            "refs_to_decl": {"subjects": len(subjects), "referenced_pool": len(referenced),
                             "mismatches": refs_mism, "samples": refs_samples[:10],
                             "answer_size": metrics.dist(sizes_),
                             "empty_answers": sum(1 for s in sizes_ if s == 0),
                             "latency_ms": metrics.dist(lat)},
            "bindings": {"checked": len(hit_entries), "errors": bind_err, "samples": bind_samples},
            "reference_cpu_s": ref_cpu}


def projection_determinism(rows, projections, manifest, n=40):
    rng = random.Random("reproject")
    keys = rng.sample(sorted(projections), min(n, len(projections)))
    cfg = project.profile_config()
    bad = []
    for k in keys:
        proj = project.project_unit(rows[k], corpus.verified_facts(rows[k]), cfg, manifest["profile_id"])
        if hashlib.sha256(corpus.canonical(proj)).hexdigest() != manifest["units"][k]:
            bad.append(k)
    return {"reprojected": len(keys), "mismatches": len(bad)}


def main():
    t_start = time.time()
    cfg = load_config()
    projections, manifest = project.load()
    rows, inputs, _ = corpus.discover()
    if inputs != manifest["inputs_sha256"] or set(rows) != set(projections):
        raise SystemExit("experiment 00's facts changed since `make build`; run `make clean build`")
    env = environment(cfg, manifest)
    confs = configurations(cfg)
    top_k = cfg["ranking"]["top_k"]
    print(f"07 run: {len(projections)} units, profile {manifest['profile_id'][:16]}", flush=True)

    # Index construction (corpus production is 00's and `make build`'s, reported apart).
    gc.collect()
    t0, w0 = time.process_time(), time.perf_counter()
    idx = index.build(projections)
    build = {"cpu_s": time.process_time() - t0, "wall_s": time.perf_counter() - w0,
             "entries": len(idx.entries), "payloads": len(idx.payloads), "units": len(idx.units),
             "terms": {f: len(idx.postings[f]) for f in index.FIELDS},
             "postings": {f: sum(len(d) for d in idx.postings[f].values()) for f in index.FIELDS},
             "ref_targets": len(idx.refs),
             "projection_cpu_s": manifest["projection_cpu_s"]}
    build["entries_per_cpu_s"] = build["entries"] / build["cpu_s"] if build["cpu_s"] else None
    t0 = time.process_time()
    serialized = idx.serialize()
    build["serialize_cpu_s"] = time.process_time() - t0
    size = sizes(serialized)
    t0 = time.process_time()
    for blob in serialized.values():
        json.loads(blob)
    build["parse_serialized_cpu_s"] = time.process_time() - t0
    facts_zst = sum(r.facts_file.stat().st_size for r in rows.values())
    print(f"  index: {build['entries']} entries, {build['payloads']} payloads, "
          f"build {build['cpu_s']:.1f} s CPU, {size['total']['zst_bytes'] / 2**20:.1f} MiB zst", flush=True)

    # Determinism: another admission order, and re-projection from raw facts.
    order = sorted(projections)
    random.Random("order").shuffle(order)
    alt = index.build(projections, order=order)
    alt_ser = alt.serialize()
    del alt
    deterministic = {"other_order_equal": alt_ser == serialized,
                     "index_digest": hashlib.sha256(b"".join(
                         hashlib.sha256(serialized[k]).digest() for k in sorted(serialized))).hexdigest()}
    del alt_ser, serialized
    deterministic["projection"] = projection_determinism(rows, projections, manifest)

    # Judgments from raw facts.
    t0 = time.process_time()
    c = judgments.scan(rows)
    queries = judgments.sample(c, cfg["queries"])
    negatives = judgments.negative_names(c, cfg["queries"])
    judge_cpu = time.process_time() - t0
    print(f"  judgments: {len(queries)} queries, {len(negatives)} negative names "
          f"({judge_cpu:.1f} s)", flush=True)

    results, samples = ranked_queries(idx, queries, confs, top_k, cfg["timing"]["repetitions"])
    qual = quality(idx, queries, results, samples, confs)
    exact = exact_checks(idx, rows, c, queries, negatives, cfg, results, confs)
    rel = relationship_coverage(idx)
    print(f"  exact: name mismatches {exact['exact_name']['mismatches']}, refs mismatches "
          f"{exact['refs_to_decl']['mismatches']}, binding errors {exact['bindings']['errors']}", flush=True)
    per_query = {cname: {q["id"]: {"hits": [[g, s, e] for g, s, e in results[cname][q["id"]]["hits"][:10]],
                                   "latency_ms": samples[cname][q["id"]]}
                         for q in queries} for cname in confs}
    del idx, results
    gc.collect()

    maint = maintenance.run(projections, cfg, confs, queries)

    env["loadavg_end"] = os.getloadavg()
    env["elapsed_s"] = time.time() - t_start
    env["peak_rss_bytes"] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    summary = report.summarize(cfg, env, manifest, build, size, facts_zst, deterministic, qual,
                               exact, rel, maint, queries, judge_cpu)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = paths.RESULTS / f"{stamp}-{(env['commit'] or 'nogit')[:8]}"
    out.mkdir(parents=True, exist_ok=True)
    (out / "summary.json").write_text(json.dumps(summary, indent=1, sort_keys=True) + "\n")
    (out / "report.md").write_text(report.render(summary))
    raw = {"queries": queries, "negatives": negatives, "per_query": per_query}
    (out / "samples.json.zst").write_bytes(zstd.compress(json.dumps(raw, sort_keys=True).encode(), level=9))
    print(f"wrote {out.relative_to(paths.HERE)}")
    if summary["integrity_failures"]:
        for f in summary["integrity_failures"]:
            print(f"FAIL: {f}", file=sys.stderr)
        raise SystemExit(1)
