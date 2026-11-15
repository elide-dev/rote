"""Candidate partitioning profiles: one encoder, parameterized by profile.

A profile (config `[[layouts]]`) fixes four dimensions so that candidates differ
in one dimension at a time:

  alignment   `independent`: every facet is cut over its own keys (STORE-5,
              second paragraph). `aligned`: one partition is cut over the
              declaration keys and applied to the declaration, type,
              documentation and occurrence facets; each of those has exactly one
              descriptor per range: explicit empty, one leaf, or a bounded
              subtree inside the range (STORE-5, STORE-6). Exports keep their own
              key domain in both.
  leaf        the cut rule for leaves (cut.py).
  dictionary  `leaf-local` interning per leaf, `shared-bounded` one bounded
              dictionary object per facet, or `none` (STORE-8).
  outline     payload fields above `outline_bytes` become separately hashed
              objects, chunked below the object cap (STORE-7). 0 disables it;
              a row above the row bound is then refused, never dropped.

Objects (MERKLE-1/2): every leaf, routing node, facet root, partition root,
dictionary, outlined chunk and unit root is a canonical object whose header
names its role, schema and the profile identity. A parent commits to child
ObjectIds, intervals, record counts, coverage and canonical lengths. Leaves do
not repeat their interval; their parent descriptor binds it. Leaves contain no
unit identity, so equal leaves in different units share one ObjectId.

Incremental encoding (MERKLE-5): given the previous State and the keys an edit
touched, unchanged groups are reused by identity without re-encoding, and only
dirty regions are re-cut (cut.recut). Routing levels are recomputed from
descriptors without rehashing descendants. `check` and `run` require the
incremental root to equal a clean encode of the same records.
"""

import bisect
import hashlib
from collections import Counter

from .cut import Rule, recut
from .objects import ENCODINGS, HASHES, canonical_json

START = ""      # lowest key: every key compares >= ""
END = None      # beyond every key
FACETS = ("declarations", "types", "documentation", "occurrences", "exports")
ALIGNED_FACETS = ("declarations", "types", "documentation", "occurrences")
COMPLETE, PARTIAL, NOT_ANALYZED = "complete", "partial", "not-analyzed"
LOCAL_REF, SHARED_REF, OUTLINE_REF = "\u0000s", "\u0000S", "\u0000o"


class ResourceLimited(Exception):
    """The unit cannot be encoded within the profile's limits (ROUTE-4, STORE-7)."""

    def __init__(self, reason, **detail):
        super().__init__(reason)
        self.reason = reason
        self.detail = detail


def key_lt(a, b):
    """a < b where END (None) is greater than every key."""
    if b is None:
        return a is not None
    if a is None:
        return False
    return a < b


def aggregate(covs):
    covs = set(covs)
    if covs <= {COMPLETE}:
        return COMPLETE
    if covs == {NOT_ANALYZED}:
        return NOT_ANALYZED
    return PARTIAL


def desc(lo, hi, kind, oid=None, length=None, count=0, cov=COMPLETE):
    d = {"lo": lo, "hi": hi, "kind": kind, "count": count, "cov": cov}
    if oid is not None:
        d["id"], d["len"] = oid, length
    return d


def profile_identity(profile, limits, encoding_id, hash_id):
    material = {"profile": profile, "limits": limits, "encoding": encoding_id,
                "hash": hash_id, "facets": FACETS, "aligned_facets": ALIGNED_FACETS}
    return f"{profile['id']}@{hashlib.sha256(canonical_json(material)).hexdigest()[:16]}"


def canonical_order(facet, recs):
    """STORE-1: records sorted by storage key, no duplicates, whatever the arrival order."""
    if recs is None:
        return None
    if any(recs[i][0] >= recs[i + 1][0] for i in range(len(recs) - 1)):
        recs = sorted(recs, key=lambda r: r[0])
        for a, b in zip(recs, recs[1:]):
            if a[0] == b[0]:
                raise ValueError(f"{facet}: duplicate storage key {a[0][:80]!r}")
    return recs


class Group:
    __slots__ = ("first", "n", "id", "len", "objs")

    def __init__(self, first, n, oid, length, objs):
        self.first, self.n, self.id, self.len, self.objs = first, n, oid, length, objs


class RangeEntry:
    __slots__ = ("lo", "hi", "desc", "groups", "objs")

    def __init__(self, lo, hi, d, groups, objs):
        self.lo, self.hi, self.desc, self.groups, self.objs = lo, hi, d, groups, objs


class FacetState:
    def __init__(self, dictionary, groups=None, ranges=None):
        self.dictionary = dictionary   # None or {"id", "len", "strings"}
        self.groups = groups or []     # independent facets
        self.ranges = ranges or []     # aligned facets: one RangeEntry per range


class State:
    """An encoded unit: root, reachable objects, and what incremental reuse needs."""

    def __init__(self):
        self.root = None
        self.objs = {}
        self.roles = {}
        self.bundle = []
        self.facets = {}
        self.ranges = None        # aligned: list of (lo, hi, first_key, n)
        self.depth = {}
        self.stats = Counter()


def _walk_strings(value, fn):
    if isinstance(value, str):
        return fn(value)
    if isinstance(value, list):
        return [_walk_strings(v, fn) for v in value]
    if isinstance(value, dict):
        return {k: _walk_strings(v, fn) for k, v in value.items()}
    return value


def _count_strings(value, counter, min_len):
    if isinstance(value, str):
        if len(value) >= min_len:
            counter[value] += 1
    elif isinstance(value, list):
        for v in value:
            _count_strings(v, counter, min_len)
    elif isinstance(value, dict):
        for v in value.values():
            _count_strings(v, counter, min_len)


def bounded_dictionary(counter, max_entries, max_bytes):
    """Strings seen at least twice, most frequent first, within bounds; canonical order."""
    chosen, used = [], 0
    for s, c in sorted(counter.items(), key=lambda kv: (-kv[1], kv[0])):
        if c < 2 or len(chosen) >= max_entries:
            break
        size = len(s.encode()) + 3
        if used + size > max_bytes:
            continue
        chosen.append(s)
        used += size
    return sorted(chosen)


class Prepared:
    """Rows of one facet after outlining, computed lazily per record."""

    def __init__(self, layout, facet, recs, objs, roles):
        self.layout, self.facet, self.recs = layout, facet, recs
        self.objs, self.roles = objs, roles
        self.rows = [None] * len(recs)
        self.refs = [None] * len(recs)

    def row(self, i):
        if self.rows[i] is None:
            key, value = self.recs[i]
            refs = []
            value = self.layout.outline(self.facet, key, value, self.objs, self.roles, refs)
            self.layout.check_row(self.facet, key, value)
            self.rows[i] = [key, value]
            self.refs[i] = tuple(refs)
        return self.rows[i]

    def size(self, i, offset=0):
        k, v = self.row(i + offset)
        return self.layout.encoding.row_size(k, v)


class Layout:
    def __init__(self, profile, limits, encoding_id, hash_id, hit=None):
        self.profile = profile
        self.limits = limits
        self.encoding = ENCODINGS[encoding_id]
        self.hasher = HASHES[hash_id]
        self.id = profile["id"]
        self.identity = profile_identity(profile, limits, encoding_id, hash_id)
        self.aligned = profile["alignment"] == "aligned"
        self.leaf_rule = Rule(profile["leaf"], hit)
        self.routing_rule = Rule(profile["routing"], hit)
        self.partition_rule = Rule(profile["partition"], hit) if self.aligned else None
        self.dictionary = profile["dictionary"]
        self.outline_bytes = profile.get("outline_bytes", 0)
        self.root_max = self.routing_rule.max_count
        if self.routing_rule.kind == "key-hash" and self.routing_rule.min < 2:
            raise ValueError("routing min must be >= 2 so grouping always shrinks")
        if self.aligned and self.partition_rule.kind == "byte-aware":
            raise ValueError("STORE-3: aligned ranges are cut by keys and counts only")

    # ------------------------------------------------------------ objects

    def header(self, role, facet):
        return {"fam": "rote02", "role": role, "schema": f"rote02/{role}/v0",
                "profile": self.identity, "facet": facet}

    def put(self, objs, roles, role, facet, body):
        data = self.encoding.encode(self.header(role, facet), body)
        if len(data) > self.limits["object_cap_bytes"]:
            raise ResourceLimited("object-cap", role=role, facet=facet, bytes=len(data))
        oid = self.hasher.digest(data)
        objs[oid] = data
        roles[oid] = role
        return oid, len(data)

    def check_row(self, facet, key, value):
        kb = len(key.encode())
        if kb > self.limits["max_key_bytes"]:
            raise ResourceLimited("max-key-bytes", facet=facet, key=key[:80], bytes=kb)
        rb = self.encoding.row_size(key, value)
        if rb > self.limits["max_row_bytes"]:
            raise ResourceLimited("max-row-bytes", facet=facet, key=key[:80], bytes=rb)

    def outline(self, facet, key, value, objs, roles, refs):
        if not self.outline_bytes or not isinstance(value, dict):
            return value
        out = value
        for field in self.limits["outline_fields"]:
            if field not in value:
                continue
            text = canonical_json(value[field]).decode()
            if len(text.encode()) <= self.outline_bytes:
                continue
            step = self.limits["outline_chunk_chars"]
            ids = []
            for i in range(0, len(text), step):
                oid, _ = self.put(objs, roles, "outline", facet, {"part": text[i:i + step]})
                ids.append(oid)
                refs.append(oid)
            if out is value:
                out = dict(value)
            out[field] = {OUTLINE_REF: ids, "n": len(text.encode())}
        return out

    # ------------------------------------------------------------ leaves

    def leaf(self, facet, prep, s, e, dictionary, objs, roles):
        rows = [prep.row(i) for i in range(s, e)]
        refs = tuple(r for i in range(s, e) for r in prep.refs[i])
        strings = []
        if self.dictionary == "leaf-local":
            counter = Counter()
            for _, v in rows:
                _count_strings(v, counter, self.limits["dict_min_string"])
            strings = bounded_dictionary(counter, self.limits["dict_max_entries"],
                                         self.limits["dict_max_bytes"])
            if strings:
                index = {s_: i for i, s_ in enumerate(strings)}
                rows = [[k, _walk_strings(v, lambda x: {LOCAL_REF: index[x]} if x in index
                                          else x)] for k, v in rows]
        elif self.dictionary == "shared-bounded" and dictionary:
            index = dictionary["index"]
            rows = [[k, _walk_strings(v, lambda x: {SHARED_REF: index[x]} if x in index
                                      else x)] for k, v in rows]
        body = {"facet": facet, "dict": dictionary["id"] if dictionary else None,
                "strings": strings, "rows": rows}
        oid, length = self.put(objs, roles, "leaf", facet, body)
        return Group(rows[0][0], e - s, oid, length, (oid,) + refs)

    def shared_dictionary(self, facet, prep, objs, roles):
        counter = Counter()
        for i in range(len(prep.recs)):
            _count_strings(prep.row(i)[1], counter, self.limits["dict_min_string"])
        strings = bounded_dictionary(counter, self.limits["dict_max_entries"],
                                     self.limits["dict_max_bytes"])
        if not strings:
            return None
        oid, length = self.put(objs, roles, "dictionary", facet,
                               {"facet": facet, "strings": strings})
        return {"id": oid, "len": length, "strings": strings,
                "index": {s: i for i, s in enumerate(strings)}}

    # ------------------------------------------------------------ routing

    def group(self, facet, descs, limit, objs, roles, created, stats):
        """STORE-11: group descriptors into routing nodes until at most `limit` remain."""
        depth = 0
        while len(descs) > limit:
            depth += 1
            if depth > self.limits["max_depth"]:
                raise ResourceLimited("max-depth", facet=facet, depth=depth)
            keys = [d["lo"] for d in descs]
            nxt = []
            for s, e in self.routing_rule.cut(keys):
                ch = descs[s:e]
                body = {"facet": facet, "lo": ch[0]["lo"], "hi": ch[-1]["hi"], "children": ch}
                oid, length = self.put(objs, roles, "node", facet, body)
                created.append(oid)
                stats["nodes_encoded"] += 1
                stats["entries"] += len(ch)
                nxt.append(desc(ch[0]["lo"], ch[-1]["hi"], "node", oid, length,
                                sum(c["count"] for c in ch), aggregate(c["cov"] for c in ch)))
            if len(nxt) >= len(descs):
                raise ValueError(f"{self.id}: routing rule made no progress")
            descs = nxt
        if stats["entries"] > self.limits["max_total_entries"]:
            raise ResourceLimited("max-total-entries", entries=stats["entries"])
        return descs, depth

    @staticmethod
    def leaf_descs(groups, lo, hi):
        out = []
        for i, g in enumerate(groups):
            dlo = lo if i == 0 else g.first
            dhi = groups[i + 1].first if i + 1 < len(groups) else hi
            out.append(desc(dlo, dhi, "leaf", g.id, g.len, g.n, COMPLETE))
        return out

    def cut_groups(self, facet, prep, keys, offset, old_groups, dirty, dictionary,
                   objs, roles, old_objs, stats):
        """Leaf groups for keys[offset:offset+len(keys)], reusing old groups when given."""
        size = (lambda i: prep.size(i, offset))
        if old_groups is not None:
            spans, fresh = recut(self.leaf_rule, keys, size, [g.first for g in old_groups],
                                 [g.n for g in old_groups], dirty)
        else:
            spans = [(s, e, None) for s, e in self.leaf_rule.cut(keys, size)]
            fresh = len(keys)
        stats["records_cut"] += fresh
        groups = []
        for s, e, h in spans:
            if h is not None:
                g = old_groups[h]
                for oid in g.objs:
                    objs[oid] = old_objs.objs[oid]
                    roles[oid] = old_objs.roles[oid]
                stats["leaves_reused"] += 1
            else:
                g = self.leaf(facet, prep, offset + s, offset + e, dictionary, objs, roles)
                stats["leaves_encoded"] += 1
            groups.append(g)
        return groups

    # ------------------------------------------------------------ facets

    def facet_dictionary(self, facet, prep, objs, roles, stats):
        if self.dictionary != "shared-bounded":
            return None
        stats["dictionary_rebuilds"] += 1
        return self.shared_dictionary(facet, prep, objs, roles)

    @staticmethod
    def same_dictionary(old_fs, dictionary):
        if old_fs is None:
            return False
        return (old_fs.dictionary or {}).get("id") == (dictionary or {}).get("id")

    def independent_facet(self, facet, recs, old, dirty, objs, roles, stats):
        created = []
        if recs is None:
            top = [desc(START, END, "empty", count=0, cov=NOT_ANALYZED)]
            return FacetState(None), top, 0, created
        keys = [r[0] for r in recs]
        prep = Prepared(self, facet, recs, objs, roles)
        dictionary = self.facet_dictionary(facet, prep, objs, roles, stats)
        old_fs = old.facets.get(facet) if old else None
        reuse = self.same_dictionary(old_fs, dictionary) if old else False
        groups = self.cut_groups(facet, prep, keys, 0, old_fs.groups if reuse else None,
                                 sorted(dirty), dictionary, objs, roles, old, stats)
        descs = self.leaf_descs(groups, START, END) or [desc(START, END, "empty")]
        top, depth = self.group(facet, descs, self.root_max, objs, roles, created, stats)
        return FacetState(dictionary, groups=groups), top, depth, created

    def partition(self, recs, old, dirty, stats):
        keys = [r[0] for r in recs]
        if old is not None:
            spans, fresh = recut(self.partition_rule, keys, None, [r[2] for r in old.ranges],
                                 [r[3] for r in old.ranges], sorted(dirty))
        else:
            spans = [(s, e, None) for s, e in self.partition_rule.cut(keys)]
            fresh = len(keys)
        stats["partition_keys_cut"] += fresh
        if not spans:
            return [(START, END, None, 0)]
        return [(START if i == 0 else keys[s],
                 keys[spans[i + 1][0]] if i + 1 < len(spans) else END, keys[s], e - s)
                for i, (s, e, _) in enumerate(spans)]

    def aligned_facet(self, facet, recs, ranges, old, dirty, objs, roles, stats):
        created = []
        old_fs = old.facets.get(facet) if old else None
        if recs is None:
            entries = [RangeEntry(lo, hi, desc(lo, hi, "empty", cov=NOT_ANALYZED), [], ())
                       for lo, hi, _, _ in ranges]
            dictionary = None
        else:
            keys = [r[0] for r in recs]
            prep = Prepared(self, facet, recs, objs, roles)
            dictionary = self.facet_dictionary(facet, prep, objs, roles, stats)
            reuse = self.same_dictionary(old_fs, dictionary)
            old_entries = {(e.lo, e.hi): e for e in old_fs.ranges} if reuse else {}
            dirty = sorted(dirty)
            entries = []
            for lo, hi, _, _ in ranges:
                a = bisect.bisect_left(keys, lo)
                b = len(keys) if hi is None else bisect.bisect_left(keys, hi)
                dk = dirty[bisect.bisect_left(dirty, lo):
                           len(dirty) if hi is None else bisect.bisect_left(dirty, hi)]
                prev = old_entries.get((lo, hi))
                if prev is not None and not dk:
                    for oid in prev.objs:
                        objs[oid] = old.objs[oid]
                        roles[oid] = old.roles[oid]
                    stats["ranges_reused"] += 1
                    entries.append(prev)
                    continue
                groups = self.cut_groups(facet, prep, keys[a:b], a,
                                         prev.groups if prev is not None else None, dk,
                                         dictionary, objs, roles, old, stats)
                descs = self.leaf_descs(groups, lo, hi)
                inner = []
                if not descs:
                    d = desc(lo, hi, "empty")
                elif len(descs) == 1:
                    d = descs[0]
                else:
                    top, _ = self.group(facet, descs, 1, objs, roles, inner, stats)
                    d = top[0]
                entries.append(RangeEntry(lo, hi, d, groups,
                                          tuple(o for g in groups for o in g.objs) + tuple(inner)))
                stats["ranges_encoded"] += 1
        top, depth = self.group(facet, [e.desc for e in entries], self.root_max, objs, roles,
                                created, stats)
        return FacetState(dictionary, ranges=entries), top, depth, created

    # ------------------------------------------------------------ unit

    def encode(self, unit, old=None, dirty=None):
        """Encode a unit: {"facets": {name: sorted [[key, value], ...] or None}}."""
        dirty = dirty or {}
        st = State()
        objs, roles, stats = st.objs, st.roles, st.stats
        facets = {f: canonical_order(f, recs) for f, recs in unit["facets"].items()}
        ranges = None
        if self.aligned:
            ranges = self.partition(facets["declarations"], old, dirty.get("declarations", ()),
                                    stats)
            st.ranges = ranges
        roots = {}
        for facet in FACETS:
            recs = facets.get(facet)
            if self.aligned and facet in ALIGNED_FACETS:
                fs, top, depth, _ = self.aligned_facet(facet, recs, ranges, old,
                                                       dirty.get(facet, ()), objs, roles, stats)
            else:
                fs, top, depth, _ = self.independent_facet(facet, recs, old,
                                                           dirty.get(facet, ()), objs, roles,
                                                           stats)
            st.facets[facet] = fs
            st.depth[facet] = depth
            d = fs.dictionary
            body = {"facet": facet, "lo": START, "hi": END, "aligned": self.aligned and
                    facet in ALIGNED_FACETS, "dict": {"id": d["id"], "len": d["len"]} if d else None,
                    "children": top}
            oid, length = self.put(objs, roles, "facet-root", facet, body)
            roots[facet] = {"id": oid, "len": length, "count": sum(c["count"] for c in top),
                            "cov": aggregate(c["cov"] for c in top)}
            st.bundle.append(oid)
        partition = None
        if self.aligned:
            rdescs = [desc(lo, hi, "range", count=n) for lo, hi, _, n in ranges]
            top, _ = self.group("partition", rdescs, self.root_max, objs, roles, [], stats)
            oid, length = self.put(objs, roles, "partition-root", "partition",
                                   {"facet": "partition", "lo": START, "hi": END,
                                    "children": top})
            partition = {"id": oid, "len": length, "count": len(ranges)}
            st.bundle.append(oid)
        oid, length = self.put(objs, roles, "unit-root", None,
                               {"profile": self.identity, "facets": roots,
                                "partition": partition})
        st.root = oid
        st.bundle.insert(0, oid)
        return st
