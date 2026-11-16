"""Per-release factoring (run in worker processes) and per-ecosystem aggregation."""

import hashlib
import os
from collections import Counter, defaultdict

from . import core

EXAMPLES = 3            # examples kept per (part, category, label) per release
TYPE_DEPENDENT = ("method call (type-dependent)", "field access (type-dependent)",
                  "associated path (type-relative)", "unknown (no source)")


def run_release(adapter, rid, ctxs):
    """Factor one release over its contexts. Returns a JSON-able summary."""
    norm = getattr(adapter, "NORMALIZED", None)
    before = dict(norm) if norm is not None else {}
    per_context, tables = [], []
    h = hashlib.sha256()
    for c in ctxs:
        for f in (getattr(c, "files", None) or [c.facts_path]):
            with open(f, "rb") as fh:
                h.update(hashlib.sha256(fh.read()).digest())
        parts, table = adapter.decompose(adapter.load_facts(c))
        per_context.append(parts)
        tables.append(table)
    dims, groups, fallback, pairs = adapter.dims_for(ctxs, per_context, rid)
    source = adapter.source(ctxs) if hasattr(adapter, "source") else None
    edges = defaultdict(lambda: {"n": 0, "versions": set()})
    unbounded = Counter()
    examples = defaultdict(list)
    edge_part = getattr(adapter, "EDGE_PART", "references")

    sites = defaultdict(lambda: defaultdict(set))   # site -> context index -> {sym}

    def on_fact(part, ident, status, category, label, values, idx):
        info = None
        if part == edge_part:
            site, _, sym = ident.partition(">")
            for i, v in zip(idx, values):
                if v is not None:
                    sites[site][i].add(sym)
            info = adapter.edge_info(ident, [None if v is None else v[0] for v in values],
                                     source, rid)
            if info is not None:
                cls = status or category
                e = edges[(info["slot"], info["item"] or "", info["syntax"], cls)]
                e["n"] += 1
                e["versions"].update(info["versions"])
                if status is None and "dependency" in (category or "") \
                        and info["syntax"] in TYPE_DEPENDENT:
                    unbounded[part] += 1
        if status is None:
            ex = examples[(part, category, label)]
            if len(ex) < EXAMPLES:
                ex.append({"identity": ident[:300],
                           "present_in": [ctxs[i].label for i, v in zip(idx, values)
                                          if v is not None],
                           "absent_in": [ctxs[i].label for i, v in zip(idx, values)
                                         if v is None],
                           "distinct_values": len({v[1] for v in values if v is not None})})

    stats = core.factor_release(per_context, dims, [c.dims for c in ctxs], groups, fallback,
                                on_fact, pairs)
    # Interface tables per group (Rust: target triple; signatures there are
    # target-dependent), merged over the group's contexts.
    group_of = getattr(adapter, "iface_group", lambda c: "")
    merged = {}
    for c, t in zip(ctxs, tables):
        g = merged.setdefault(group_of(c), {})
        for path, ds in t.items():
            g.setdefault(path, set()).update(ds)
    site_stats = Counter()
    for site, per in sites.items():
        site_stats["sites"] += 1
        if len({frozenset(v) for v in per.values()}) > 1:
            site_stats["sites whose symbolic target differs between contexts"] += 1
        if len(per) < len(ctxs):
            site_stats["sites absent from some context"] += 1
    normalized = {k: v - before.get(k, 0) for k, v in (norm or {}).items()
                  if v - before.get(k, 0)}
    return {
        "release": rid,
        "inputs": h.hexdigest(),
        "normalized": normalized,
        "contexts": len(ctxs),
        "sides": dict(Counter(c.source for c in ctxs)),
        "labels": [c.label for c in ctxs],
        "parts": {p: s.to_json() for p, s in stats.items()},
        "unbounded": dict(unbounded),
        "sites": dict(site_stats),
        "table": {g: {p: sorted(d.hex() for d in ds) for p, ds in t.items()}
                  for g, t in merged.items()},
        "edges": [{"slot": k[0], "item": k[1], "syntax": k[2], "class": k[3], "n": v["n"],
                   "versions": sorted(v["versions"])} for k, v in edges.items()],
        "examples": [{"part": k[0], "category": k[1], "label": k[2], "examples": v}
                     for k, v in examples.items()],
    }


def _worker(args):
    module, rid, ctxs = args
    try:
        os.nice(5)
    except OSError:
        pass
    import importlib
    adapter = importlib.import_module(module)
    return run_release(adapter, rid, ctxs)


def run_all(adapter, workers, only=None, log=print):
    """Factor every release seen under >= 2 contexts. Returns (rows, skipped)."""
    import multiprocessing as mp
    allctx = adapter.contexts()
    jobs, skipped = [], []
    for rid, ctxs in sorted(allctx.items()):
        if only and rid not in only:
            continue
        if len(ctxs) < 2:
            skipped.append({"release": rid, "contexts": len(ctxs),
                            "reason": "seen under fewer than 2 contexts"})
            continue
        jobs.append((adapter.__name__, rid, ctxs))
    # Largest first, so the tail is short.
    jobs.sort(key=lambda j: -sum(_size(c) for c in j[2]))
    rows = []
    if workers <= 1:
        for j in jobs:
            rows.append(_worker(j))
    else:
        ctx = mp.get_context("spawn")
        with ctx.Pool(workers) as pool:
            for i, row in enumerate(pool.imap_unordered(_worker, jobs, chunksize=1), 1):
                rows.append(row)
                if i % 50 == 0 or i == len(jobs):
                    log(f"  {adapter.NAME}: {i}/{len(jobs)} releases")
    rows.sort(key=lambda r: r["release"])
    return rows, skipped


def _size(c):
    try:
        return os.path.getsize(c.facts_path)
    except (OSError, TypeError):
        return 0


def aggregate(rows):
    """{part: PartStats} merged over releases, plus `all items` and `all edges`."""
    parts = defaultdict(core.PartStats)
    unbounded = Counter()
    sites = Counter()
    for r in rows:
        for p, s in r["parts"].items():
            parts[p].add(core.PartStats.from_json(s))
        unbounded.update(r["unbounded"])
        sites.update(r.get("sites") or {})
    return dict(parts), unbounded, dict(sites)
