"""Prepare build/trace/: canonical leaves and query traces from experiment 00.

Real traces are experiment 00's own sampled queries, reproduced with 00's
harness (read-only import) and its frozen query seed, so they are exactly the
queries 00 scored: per run, `references` (target equality over every
dependency unit whose closure contains the defining unit) and `prefix` (export
name prefix over the direct dependencies). Declaration lookups are point reads
by path, not column scans, and are not part of this experiment.

Expected answers come from 00's `answer()` over its JSON facts. They are
cross-checked against this experiment's logical oracle on the same rows, and
never computed from the encoded leaves.

The synthetic suite holds single-leaf RefLeafs of chosen sizes and
selectivities, for kernel break-even. It is labelled synthetic everywhere.
"""

import hashlib
import json
import random
import sys
import time
import tomllib
from compression import zstd

from . import leaf, paths

FORMAT = "rote06-trace/1"


def need_00():
    hint = ("experiment 00's facts are missing ({}): run 00 first "
            "(mise exec -- make -C experiments run ONLY=00-useful-coverage)")
    if not paths.EXP00_FACTS.is_dir() or not any(paths.EXP00_FACTS.glob("*/*/units.json")):
        raise SystemExit(hint.format(paths.EXP00_FACTS.relative_to(paths.HERE.parent)))
    sys.path.insert(0, str(paths.EXP00))
    from rote00 import analyze, manifest
    from rote00 import paths as p00
    return analyze, manifest, p00


def load_config():
    raw = paths.CONFIG.read_bytes()
    cfg = tomllib.loads(raw.decode())
    cfg["_sha256"] = hashlib.sha256(raw).hexdigest()
    return cfg


class Store:
    """Deduplicated compressed objects plus per-unit leaf lists."""

    def __init__(self, level):
        self.level = level
        self.blob = bytearray()
        self.objects = []
        self.by_id = {}

    def add(self, root, data, rows):
        oid = hashlib.sha256(data).hexdigest()
        if oid not in self.by_id:
            z = zstd.compress(data, self.level)
            self.by_id[oid] = len(self.objects)
            self.objects.append({"id": oid, "root": root, "offset": len(self.blob),
                                 "zlen": len(z), "len": len(data), "rows": rows})
            self.blob += z
        return self.by_id[oid]


def leaves_for(store, root, rows, leafing, cfg):
    encode = leaf.encode_ref_leaf if root == "RefLeaf" else leaf.encode_export_leaf
    size = leaf.ref_leaf_size if root == "RefLeaf" else leaf.export_leaf_size
    if leafing == "unit":
        if len(rows) > leaf.MAX_COUNT:
            return None  # refused: over the collection limit
        return [store.add(root, encode(rows), len(rows))]
    groups = leaf.cut_by_bytes(rows, size, cfg["leafings"]["cut_max_bytes"])
    out = []
    for g in groups:
        data = encode(g)
        assert len(data) == size(g)
        out.append(store.add(root, data, len(g)))
    return out


def real(cfg, store, units, queries, stats):
    analyze, manifest, p00 = need_00()
    ev00 = tomllib.loads((p00.CONFIG / "evaluation-v1.toml").read_text())
    qcfg = ev00["queries"]
    corpus = manifest.load_corpus()
    runs = analyze.load_runs(corpus)
    good = [r for r in runs if analyze.ok(r)]
    if not good:
        raise SystemExit("experiment 00 has no successful runs: run 00 first")
    unit_index = {}
    input_digests = {}

    def unit_of(r, u, facts):
        key = u["key"]
        if key in unit_index:
            i = unit_index[key]
            if units[i]["crate"] != u["crate"]:
                raise SystemExit(f"unit {key}: crate differs between runs")
            return i
        refs = facts["references"]
        ref_rows = None if refs is None else leaf.ref_rows_sorted(
            [(o["file"], o["line"], o["col"], o["len"], o["target"]) for o in refs])
        exp_rows = leaf.export_rows_sorted([(e["path"], e["kind"])
                                            for e in facts["exports"].values()])
        if ref_rows is not None:
            dup = len(ref_rows) - len(set(ref_rows))
            stats["duplicate_reference_rows"] += dup
        entry = {"key": key, "crate": u["crate"], "suite": "real",
                 "ref_rows": None if ref_rows is None else len(ref_rows),
                 "export_rows": len(exp_rows), "refs": {}, "exports": {}}
        for leafing in cfg["leafings"]["names"]:
            entry["refs"][leafing] = None if ref_rows is None else \
                leaves_for(store, "RefLeaf", ref_rows, leafing, cfg)
            entry["exports"][leafing] = leaves_for(store, "ExportLeaf", exp_rows, leafing, cfg)
            if ref_rows is not None and entry["refs"][leafing] is None:
                stats["refused_leaves"].append({"unit": key, "leafing": leafing,
                                                "rows": len(ref_rows)})
        unit_index[key] = len(units)
        units.append(entry)
        logical[key] = (u["crate"], ref_rows, exp_rows)
        return unit_index[key]

    logical = {}
    for r in good:
        rid = f"{r['project']}/{r['config']}"
        graph = analyze.RunGraph(r)
        local = {}
        for u in graph.units:
            if u["tool"] == "rustdoc" and u.get("facts"):
                path = p00.BUILD / "facts" / r["project"] / r["config"] / u["facts"]
                input_digests[str(path.relative_to(p00.HERE))] = \
                    hashlib.sha256(path.read_bytes()).hexdigest()
                local[u["key"]] = analyze.load_facts(r, u)
        rng = random.Random(f"{qcfg['seed']}:{rid}")
        sampled = analyze.sample_queries(r, graph, qcfg, rng, local)
        direct = analyze.direct_dep_docs(graph)
        for op in ("references", "prefix"):
            for qi, q in enumerate(sampled[op]):
                scope = direct if op == "prefix" else \
                    graph.dependents_scope(q.split("|", 1)[0])
                idx = [unit_of(r, u, local[u["key"]]) for u in scope]
                expected = analyze.answer(op, q, scope, lambda k: local[k])
                rows = [logical[units[i]["key"]] for i in idx]
                mine = leaf.answer_references(q, [(c, rr) for c, rr, _ in rows]) \
                    if op == "references" else \
                    leaf.answer_prefix(q, [(c, er) for c, _, er in rows])
                if [tuple(h) for h in expected] != mine:
                    raise SystemExit(f"{rid} {op} {q!r}: logical oracle disagrees with 00")
                queries.append({"suite": "real", "run": rid, "op": op, "index": qi,
                                "q": q, "scope": idx, "expected_count": len(expected),
                                "expected_digest": leaf.answer_digest(expected)})
    stats["runs"] = len(good)
    stats["failed_runs"] = [f"{r['project']}/{r['config']}" for r in runs if not analyze.ok(r)]
    return {"exp00_config_sha256": hashlib.sha256(
                (p00.CONFIG / "evaluation-v1.toml").read_bytes()).hexdigest(),
            "query_seed": qcfg["seed"], "facts_files": len(input_digests),
            "facts_digest": hashlib.sha256(json.dumps(
                sorted(input_digests.items())).encode()).hexdigest()}


def synthetic(cfg, store, units, queries):
    """Single-leaf RefLeafs: rows x matching rows, evenly spread matches."""
    syn = cfg["synthetic"]
    for n in syn["rows"]:
        for sel in syn["selectivity"]:
            m = max(1, round(sel * n)) if sel > 0 else 1
            m = min(m, n)
            step = n / m
            hit_rows = {int(i * step) for i in range(m)}
            rows = []
            for i in range(n):
                target = "hit" if i in hit_rows else f"miss{i % 61}"
                rows.append((f"src/f{i % 7}.rs", i + 1, (i * 7) % 120, 1 + i % 13, target))
            rows = leaf.ref_rows_sorted(rows)
            crate = f"syn_{n}_{sel}"
            key = f"synthetic:{n}:{sel}"
            entry = {"key": key, "crate": crate, "suite": "synthetic", "ref_rows": n,
                     "export_rows": 0, "refs": {}, "exports": {}}
            for leafing in cfg["leafings"]["names"]:
                entry["refs"][leafing] = [store.add("RefLeaf", leaf.encode_ref_leaf(rows), n)]
                entry["exports"][leafing] = [store.add("ExportLeaf", leaf.encode_export_leaf([]), 0)]
            units.append(entry)
            expected = leaf.answer_references("hit", [(crate, rows)])
            queries.append({"suite": "synthetic", "run": "synthetic", "op": "references",
                            "index": 0, "q": "hit", "scope": [len(units) - 1],
                            "expected_count": len(expected), "rows": n, "selectivity": sel,
                            "expected_digest": leaf.answer_digest(expected)})


def main():
    t0 = time.time()
    cfg = load_config()
    store = Store(cfg["store"]["compression_level"])
    units, queries = [], []
    stats = {"duplicate_reference_rows": 0, "refused_leaves": []}
    source = real(cfg, store, units, queries, stats)
    synthetic(cfg, store, units, queries)
    paths.TRACE.mkdir(parents=True, exist_ok=True)
    (paths.TRACE / "objects.bin").write_bytes(bytes(store.blob))
    blob_digest = hashlib.sha256(store.blob).hexdigest()
    manifest = {"format": FORMAT, "config_sha256": cfg["_sha256"],
                "schema_sha256": hashlib.sha256(paths.SCHEMA.read_bytes()).hexdigest(),
                "leafings": cfg["leafings"]["names"], "source": source, "stats": stats,
                "objects_sha256": blob_digest, "objects": store.objects,
                "units": units, "queries": queries}
    (paths.TRACE / "manifest.json").write_text(json.dumps(manifest))
    real_q = [q for q in queries if q["suite"] == "real"]
    print(f"trace: {source['facts_files']} 00 fact files, {stats['runs']} runs, "
          f"{len(real_q)} real queries, {len(units)} units, {len(store.objects)} leaf objects "
          f"({len(store.blob) / 2**20:.1f} MiB compressed), "
          f"{len(stats['refused_leaves'])} refused unit leaves, {time.time() - t0:.1f} s",
          flush=True)
