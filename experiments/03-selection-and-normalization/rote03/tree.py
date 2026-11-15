"""Deterministic facet trees: one layout for lazy sources and normalized indexes.

A facet tree is the Merkle hierarchy of MERKLE-1..6 over rows sorted by key:
leaves cut by 02's byte-aware rule (STORE-4), routing nodes grouped by 02's
key-hash rule until at most `root_max` descriptors remain (STORE-11), and a
facet root that commits to the children, the row count and the facet coverage.
Every object's header names its role and the layout profile identity, so the
same rows under a different profile never share an ObjectId.

Two tree shapes:
  flat    rows of one key domain (sources, and the normalized closure-wide
          facets `name` and `ref`).
  nested  routing over per-instance *regions*; each region is a complete flat
          facet tree (a source facet root reused under MERKLE-9, or a fresh
          encoding of normalized rows). A nested facet is addressed by
          instance first, then by the instance-local key.

Incremental encoding (MERKLE-5, REUSE-5): `encode_rows(old=..., dirty=...)`
re-cuts only dirty regions through 02's `recut`, which is exact because the
cut rules are stateless. Routing is regrouped from descriptors every time
(cheap; counted). Callers must get a root equal to a clean encode.

`Reader` is the verifying client: it starts from an ObjectId, hashes every
fetched object against its id, and counts objects and bytes fetched. One
Reader is one client cache: a fresh Reader per query is a cold query, a
shared Reader across a session is a warm one.
"""

import bisect
import hashlib
import mmap
import json
from collections import Counter

from .ext import CUT_SALT, ENCODINGS, HASHES, Rule, canonical_json, recut

START, END = "", None
SCHEMA = "rote03/tree/v0"


def succ(prefix):
    """Smallest string greater than every string that starts with `prefix`."""
    if not prefix:
        return END
    last = ord(prefix[-1])
    if last >= 0x10FFFF:
        return succ(prefix[:-1])
    return prefix[:-1] + chr(last + 1)


class MemStore:
    def __init__(self):
        self.objs = {}

    def put(self, oid, data):
        self.objs[oid] = data

    def get(self, oid):
        return self.objs[oid]

    def __contains__(self, oid):
        return oid in self.objs


class UnionStore:
    """Writes go to `out`; reads and presence checks see `out` and then `base`.

    The normalized index and the source layers share one content-addressed
    store: a region reused under MERKLE-9 is referenced, not copied, and an
    object that already exists in the sources is not counted as written.
    """

    def __init__(self, out, base):
        self.out, self.base = out, base

    def put(self, oid, data):
        if oid not in self.base:
            self.out.put(oid, data)

    def get(self, oid):
        if oid in self.out:
            return self.out.get(oid)
        return self.base.get(oid)

    def __contains__(self, oid):
        return oid in self.out or oid in self.base


class PackStore:
    """Read-only objects from build/sources (one pack file + index), via mmap."""

    def __init__(self, pack, index):
        self.index = json.loads(index.read_text())
        self._f = open(pack, "rb")
        self._m = mmap.mmap(self._f.fileno(), 0, access=mmap.ACCESS_READ)

    def get(self, oid):
        off, n = self.index[oid]
        return self._m[off:off + n]

    def __contains__(self, oid):
        return oid in self.index


class PackWriter:
    def __init__(self, pack, index):
        self.pack, self.index_path = pack, index
        self.index = {}
        self._f = open(pack, "wb")
        self.off = 0

    def put(self, oid, data):
        if oid in self.index:
            return
        self._f.write(data)
        self.index[oid] = (self.off, len(data))
        self.off += len(data)

    def __contains__(self, oid):
        return oid in self.index

    def close(self):
        self._f.close()
        self.index_path.write_text(json.dumps(self.index, sort_keys=True))


class Profile:
    """A layout profile: leaf and routing rules, encoding and hash, with an identity."""

    def __init__(self, spec, encoding_id, hash_id):
        self.spec = dict(spec)
        self.enc = ENCODINGS[encoding_id]
        self.hasher = HASHES[hash_id]
        self.leaf = Rule(spec["leaf"])
        self.routing = Rule(spec["routing"])
        if self.routing.kind == "key-hash" and self.routing.min < 2:
            raise ValueError("routing min must be >= 2 so grouping always shrinks")
        self.root_max = self.routing.max_count
        material = {"layout": self.spec, "encoding": encoding_id, "hash": hash_id,
                    "cut_salt": CUT_SALT.hex(), "schema": SCHEMA}
        self.identity = (f"{spec['id']}@"
                         f"{hashlib.sha256(canonical_json(material)).hexdigest()[:16]}")

    def encode(self, role, body):
        data = self.enc.encode({"role": role, "profile": self.identity, "schema": SCHEMA}, body)
        return self.hasher.digest(data), data

    def put(self, store, role, body, stats=None):
        oid, data = self.encode(role, body)
        if stats is not None:
            if oid not in store:
                stats["objects_written"] += 1
                stats["bytes_written"] += len(data)
            stats["objects_encoded"] += 1
            stats[f"encoded_{role}"] += 1
        store.put(oid, data)
        return oid, len(data)

    def row_size(self, row):
        return self.enc.row_size(row[0], row[1])


class Group:
    __slots__ = ("first", "n", "id", "len")

    def __init__(self, first, n, oid, length):
        self.first, self.n, self.id, self.len = first, n, oid, length


class FacetTree:
    """A flat facet: its root descriptor plus the state incremental encoding needs."""

    __slots__ = ("facet", "keys", "rows", "groups", "desc")

    def __init__(self, facet, keys, rows, groups, desc):
        self.facet, self.keys, self.rows, self.groups, self.desc = facet, keys, rows, groups, desc


def _group(profile, store, facet, descs, stats):
    depth = 0
    while len(descs) > profile.root_max:
        depth += 1
        keys = [d["lo"] for d in descs]
        nxt = []
        for s, e in profile.routing.cut(keys):
            ch = descs[s:e]
            oid, n = profile.put(store, "node", {"facet": facet, "children": ch}, stats)
            nxt.append({"lo": ch[0]["lo"], "hi": ch[-1]["hi"], "kind": "node", "id": oid,
                        "len": n, "count": sum(c["count"] for c in ch)})
        if len(nxt) >= len(descs):
            raise ValueError("routing rule made no progress")
        descs = nxt
    return descs, depth


def encode_rows(profile, store, facet, rows, cov, old=None, dirty=None, stats=None):
    """Encode sorted, unique rows [[key, value], ...] as a flat facet tree."""
    stats = stats if stats is not None else Counter()
    keys = [r[0] for r in rows]
    if any(keys[i] >= keys[i + 1] for i in range(len(keys) - 1)):
        raise ValueError(f"{facet}: rows are not sorted and unique")
    size = lambda i: profile.row_size(rows[i])  # noqa: E731
    if old is not None:
        spans, fresh = recut(profile.leaf, keys, size, [g.first for g in old.groups],
                             [g.n for g in old.groups], dirty or ())
    else:
        spans = [(s, e, None) for s, e in profile.leaf.cut(keys, size)]
        fresh = len(keys)
    stats["records_cut"] += fresh
    groups = []
    for s, e, h in spans:
        if h is not None:
            groups.append(old.groups[h])
            stats["leaves_reused"] += 1
            continue
        oid, n = profile.put(store, "leaf", {"facet": facet, "rows": rows[s:e]}, stats)
        groups.append(Group(keys[s], e - s, oid, n))
    descs = [{"lo": START if i == 0 else g.first,
              "hi": groups[i + 1].first if i + 1 < len(groups) else END,
              "kind": "leaf", "id": g.id, "len": g.len, "count": g.n}
             for i, g in enumerate(groups)]
    top, _ = _group(profile, store, facet, descs, stats)
    oid, n = profile.put(store, "facet-root", {"facet": facet, "cov": cov, "count": len(rows),
                                               "children": top}, stats)
    return FacetTree(facet, keys, rows, groups,
                     {"id": oid, "len": n, "count": len(rows), "cov": cov})


def encode_regions(profile, store, facet, regions, cov, stats=None):
    """Nested facet: `regions` is a sorted list of (instance, region facet-root desc)."""
    stats = stats if stats is not None else Counter()
    descs = [{"lo": START if i == 0 else inst,
              "hi": regions[i + 1][0] if i + 1 < len(regions) else END,
              "kind": "region", "inst": inst, "id": d["id"], "len": d["len"],
              "count": d["count"], "cov": d["cov"]}
             for i, (inst, d) in enumerate(regions)]
    top, _ = _group(profile, store, facet, descs, stats)
    count = sum(d["count"] for _, d in regions)
    oid, n = profile.put(store, "facet-root", {"facet": facet, "cov": cov, "count": count,
                                               "nested": True, "children": top}, stats)
    return {"id": oid, "len": n, "count": count, "cov": cov}


def _hits(d, lo, hi):
    """Does descriptor interval [d.lo, d.hi) meet the query interval [lo, hi)?"""
    if hi is not END and not d["lo"] < hi:
        return False
    return d["hi"] is END or lo < d["hi"]


class Reader:
    """Verifying client with an object cache; counts fetched objects and bytes."""

    def __init__(self, store, profile):
        self.store, self.profile = store, profile
        self.cache = {}
        self.objects = 0
        self.bytes = 0

    def body(self, oid):
        b = self.cache.get(oid)
        if b is not None:
            return b
        data = self.store.get(oid)
        if self.profile.hasher.digest(data) != oid:
            raise ValueError(f"object {oid} does not match its id")
        self.objects += 1
        self.bytes += len(data)
        header, b = self.profile.enc.decode(data)
        if header.get("profile") != self.profile.identity:
            raise ValueError(f"object {oid} has profile {header.get('profile')}")
        b["_role"] = header["role"]
        self.cache[oid] = b
        return b

    def range(self, root_id, lo, hi):
        """Rows with lo <= key < hi under a flat facet root."""
        out = []
        self._walk(self.body(root_id)["children"], lo, hi, out)
        return out

    def all_rows(self, root_id):
        return self.range(root_id, START, END)

    def _walk(self, children, lo, hi, out):
        for d in children:
            if not _hits(d, lo, hi):
                continue
            if d["kind"] == "leaf":
                rows = self.body(d["id"])["rows"]
                keys = [r[0] for r in rows]
                a = bisect.bisect_left(keys, lo)
                b = len(keys) if hi is END else bisect.bisect_left(keys, hi)
                out.extend(rows[a:b])
            elif d["kind"] == "node":
                self._walk(self.body(d["id"])["children"], lo, hi, out)
            else:
                raise ValueError(f"unexpected descriptor kind {d['kind']} in a flat facet")

    def region(self, root_id, inst):
        """The region descriptor for `inst` under a nested facet root, or None."""
        children = self.body(root_id)["children"]
        while True:
            hit = None
            for d in children:
                if _hits(d, inst, inst + "\0"):
                    hit = d
                    break
            if hit is None:
                return None
            if hit["kind"] == "region":
                return hit if hit["inst"] == inst else None
            children = self.body(hit["id"])["children"]
