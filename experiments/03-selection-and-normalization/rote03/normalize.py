"""Normalizer: admitted layers -> NormalizedIndexRoot, clean or incremental.

Rules (pinned in the normalization profile identity):
  conflict   `explicit-v0`: equal facts collapse; differing singleton claims
             become one row {"$conflict": [values in canonical order]} (SEL-9).
  coverage   `union-max-v0` (model.merge_cov); instances in scope with no
             admitted layer are `missing`.
  locals     `resolve-v0`: layer-local references become instance keys.

Nested facets (decl, export): one region per instance. MERKLE-9 reuse: when an
instance has exactly one distinct admitted source root, no local references,
and the source was encoded under the target layout profile, the source facet
root *is* the normalized region: nothing is decoded below the layer root.
Otherwise the region's rows are read, merged and re-encoded with the same
profile, which gives the identical region whenever the facts are equal.

Flat facets (name, ref): every instance's rows are read and re-keyed with the
instance, then merged into one canonical tree.

The root commits to scope, context, projection, profiles, facet roots and the
coverage table; never to layer ids, producers, trust policy or history (SEL-4).
The derivation receipt (`receipt`) names the SelectionRoot (SEL-5) and the
exclusions, and is stored separately from the normalized bytes.

The normalizer only ever reads layers in `selection.admitted` (SEL-2): every
source access goes through the selection's source roots.
"""

import heapq
import time
from collections import Counter

from .ext import canonical_json
from .model import (CONFLICT, FACETS, FLAT, MISSING, NESTED, SEP, merge_cov,
                    merge_singleton, resolve_locals)
from .select import instance_inputs
from .tree import Reader, UnionStore, encode_regions, encode_rows

RULES = {"conflict": "explicit-v0", "coverage": "union-max-v0", "locals": "resolve-v0",
         "nested": list(NESTED), "flat": list(FLAT)}


def normalization_identity(hasher):
    return "norm-v0@" + hasher.digest(canonical_json(RULES)).split(":", 1)[1][:16]


class Normalized:
    __slots__ = ("root", "root_len", "regions", "flat", "contrib", "inputs", "coverage",
                 "conflicts", "selection_root", "stats", "seconds", "store")

    def __init__(self):
        self.regions = {f: {} for f in NESTED}   # facet -> inst -> region desc
        self.flat = {}                            # facet -> FacetTree
        self.contrib = {f: {} for f in FLAT}      # facet -> inst -> frozenset(keys)
        self.inputs = {}                          # inst -> distinct source roots
        self.coverage = {}                        # inst -> facet -> cov
        self.conflicts = {}                       # inst -> conflict rows
        self.stats = Counter()


class Normalizer:
    def __init__(self, profile, sources, out_store, *, scope, context, reuse=True):
        self.profile = profile
        self.reuse = reuse      # MERKLE-9 region reuse; False forces re-normalization
        self.sources = sources
        self.out = out_store if isinstance(out_store, UnionStore) else UnionStore(out_store,
                                                                                   sources)
        self.scope, self.context = scope, context
        self.identity = normalization_identity(profile.hasher)

    # -------------------------------------------------------------- inputs

    def _instance(self, inst, roots, reader, need_flat=True, need_nested=True):
        """Region descs, flat contributions, coverage and conflicts for one instance."""
        st = reader.stats
        layers = [reader.body(r) for r in roots]
        cov = {f: merge_cov(lr["facets"][f]["cov"] for lr in layers) for f in FACETS}
        regions, conflicts = {}, 0
        if need_nested:
            for f in NESTED:
                lr = layers[0]
                if self.reuse and len(layers) == 1 and not lr.get("locals"):
                    regions[f] = lr["facets"][f]
                    st["regions_reused"] += 1
                    continue
                merged = {}
                for lr in layers:
                    table = lr.get("locals") or []
                    for k, v in reader.all_rows(lr["facets"][f]["id"]):
                        merged.setdefault(k, []).append(resolve_locals(v, table) if table else v)
                        st["rows_read"] += 1
                rows = []
                for k in sorted(merged):
                    v, c = merge_singleton(merged[k])
                    conflicts += c
                    kept = len(v[CONFLICT]) if c else 1
                    st["duplicate_rows_dropped"] += len(merged[k]) - kept
                    rows.append([k, v])
                regions[f] = encode_rows(self.profile, self.out, f, rows, cov[f],
                                         stats=st).desc
                st["regions_normalized"] += 1
        contrib = {}
        if need_flat:
            for f in FLAT:
                keys, seen = set(), 0
                for lr in layers:
                    for k, _ in reader.all_rows(lr["facets"][f]["id"]):
                        head, rest = k.split(SEP, 1)
                        keys.add(f"{head}{SEP}{inst}{SEP}{rest}")
                        seen += 1
                st["rows_read"] += seen
                st["duplicate_rows_dropped"] += seen - len(keys)
                contrib[f] = frozenset(keys)
        return regions, contrib, cov, conflicts

    def _reader(self, stats):
        r = Reader(self.sources, self.profile)
        r.stats = stats
        return r

    # -------------------------------------------------------------- output

    def _seal(self, n, selection, stats):
        cov_rows = []
        for inst in selection.closure:
            c = n.coverage.get(inst)
            cov_rows.append([inst, c if c is not None else {f: MISSING for f in FACETS}])
        cov_id, cov_len = self.profile.put(self.out, "coverage", {"coverage": cov_rows}, stats)
        facets = {}
        for f in NESTED:
            facets[f] = encode_regions(self.profile, self.out, f, sorted(n.regions[f].items()),
                                       facet_cov(n.coverage, selection.closure, f), stats)
        for f in FLAT:
            facets[f] = n.flat[f].desc
        body = {"scope": self.scope, "context": self.context, "projection": list(FACETS),
                "profiles": {"layout": self.profile.identity, "normalization": self.identity},
                "facets": facets, "coverage": {"id": cov_id, "len": cov_len}}
        n.root, n.root_len = self.profile.put(self.out, "normalized-root", body, stats)
        n.selection_root = selection.root
        n.store = self.out
        return n

    def receipt(self, n, selection):
        """Derivation receipt: kept beside, never inside, the normalized bytes."""
        body = {"normalized_root": n.root, "selection_root": selection.root,
                "normalizer": self.identity, "layout": self.profile.identity,
                "exclusions": selection.excluded,
                "conflicts": sum(n.conflicts.values())}
        return canonical_json({"normalization-receipt": body})

    # -------------------------------------------------------------- clean

    def clean(self, selection):
        t0 = time.perf_counter()
        stats = Counter()
        reader = self._reader(stats)
        n = Normalized()
        n.inputs = instance_inputs(selection)
        for inst, roots in sorted(n.inputs.items()):
            regions, contrib, cov, conflicts = self._instance(inst, roots, reader)
            for f, d in regions.items():
                n.regions[f][inst] = d
            for f, keys in contrib.items():
                n.contrib[f][inst] = keys
            n.coverage[inst] = cov
            n.conflicts[inst] = conflicts
        for f in FLAT:
            keys = sorted(k for ks in n.contrib[f].values() for k in ks)
            stats[f"{f}_rows"] = len(keys)
            fcov = facet_cov(n.coverage, selection.closure, f)
            n.flat[f] = encode_rows(self.profile, self.out, f, [[k, {}] for k in keys], fcov,
                                    stats=stats)
        self._seal(n, selection, stats)
        stats["objects_read"] = reader.objects
        stats["bytes_read"] = reader.bytes
        n.stats = stats
        n.seconds = time.perf_counter() - t0
        return n

    # -------------------------------------------------------------- incremental

    def update(self, prev, selection):
        """Incremental normalization from `prev` to `selection` (REUSE-5, MERKLE-5)."""
        t0 = time.perf_counter()
        stats = Counter()
        reader = self._reader(stats)
        n = Normalized()
        n.inputs = instance_inputs(selection)
        changed = sorted(i for i in set(prev.inputs) | set(n.inputs)
                         if prev.inputs.get(i) != n.inputs.get(i))
        stats["instances_changed"] = len(changed)
        for f in NESTED:
            n.regions[f] = dict(prev.regions[f])
        for f in FLAT:
            n.contrib[f] = dict(prev.contrib[f])
        n.coverage = dict(prev.coverage)
        n.conflicts = dict(prev.conflicts)
        added = {f: set() for f in FLAT}
        removed = {f: set() for f in FLAT}
        for inst in changed:
            old = {f: prev.contrib[f].get(inst, frozenset()) for f in FLAT}
            if inst in n.inputs:
                regions, contrib, cov, conflicts = self._instance(inst, n.inputs[inst], reader)
                for f, d in regions.items():
                    n.regions[f][inst] = d
                for f in FLAT:
                    n.contrib[f][inst] = contrib[f]
                n.coverage[inst] = cov
                n.conflicts[inst] = conflicts
            else:
                for f in NESTED:
                    n.regions[f].pop(inst, None)
                for f in FLAT:
                    n.contrib[f].pop(inst, None)
                n.coverage.pop(inst, None)
                n.conflicts.pop(inst, None)
            for f in FLAT:
                new = n.contrib[f].get(inst, frozenset())
                added[f] |= new - old[f]
                removed[f] |= old[f] - new
        for f in FLAT:
            old_tree = prev.flat[f]
            fcov = facet_cov(n.coverage, selection.closure, f)
            dirty = added[f] | removed[f]
            if not dirty and fcov == old_tree.desc["cov"]:
                n.flat[f] = old_tree
                continue
            if dirty:
                gone = removed[f]
                kept = [k for k in old_tree.keys if k not in gone] if gone else old_tree.keys
                keys = list(heapq.merge(kept, sorted(added[f])))
                rows = [[k, {}] for k in keys]
            else:
                rows = old_tree.rows
            stats["dirty_keys"] += len(dirty)
            n.flat[f] = encode_rows(self.profile, self.out, f, rows, fcov, old=old_tree,
                                    dirty=sorted(dirty), stats=stats)
        self._seal(n, selection, stats)
        stats["objects_read"] = reader.objects
        stats["bytes_read"] = reader.bytes
        n.stats = stats
        n.seconds = time.perf_counter() - t0
        return n


def facet_cov(coverage, closure, f):
    """Coverage of a facet over the whole scope (the closure)."""
    covs = [coverage[i][f] if i in coverage else MISSING for i in closure]
    if covs and all(c == "complete" for c in covs):
        return "complete"
    if not covs or all(c == MISSING for c in covs):
        return MISSING
    if all(c in ("not-analyzed", MISSING) for c in covs):
        return "not-analyzed"
    return "partial"
