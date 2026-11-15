"""Verifying lookup client and the independent logical oracle.

The client starts from a unit root ObjectId and nothing else (STORE-12). It
fetches the root bundle (unit root, facet roots, and the partition root for an
aligned profile), then answers a batch of interval queries by ordered search
(STORE-10). Every fetched object is checked against the expected identity and
length from its authenticated parent (MERKLE-4), and every descriptor it
interprets is checked: children tile the parent's interval, counts and coverage
agree (MERKLE-2, ROUTE-2, STORE-18), and leaf rows are sorted, unique, inside
the leaf's interval, and equal in number to the descriptor's count (ROUTE-2).

Fetches whose ObjectIds are known at the same time go out in one wave; a wave is
one round trip. Requests, round trips, bytes and validated objects are counted.
An answer is `complete` only when every intersecting descriptor on the path is
complete; otherwise it is `unknown` and no absence may be claimed (STORE-19).

The oracle answers the same queries directly from the unit's logical records,
with no layout code.
"""

import bisect
import json

from .layout import (COMPLETE, END, LOCAL_REF, OUTLINE_REF, SHARED_REF, START, aggregate,
                     key_lt)


class VerificationError(Exception):
    pass


def exact(key):
    return key, key + "\x00"


def prefix_end(p):
    return p[:-1] + chr(ord(p[-1]) + 1) if p else END


def owned(owner):
    return owner + "\x1f", owner + "\x20"


def intersects(d, lo, hi):
    return key_lt(d["lo"], hi) and key_lt(lo, d["hi"])


class Trace:
    def __init__(self):
        self.requests = 0
        self.round_trips = 0
        self.bytes = 0
        self.validated = 0


class Client:
    def __init__(self, layout, root_id, fetch):
        self.layout = layout
        self.fetch = fetch
        self.trace = Trace()
        self.bootstrap = Trace()
        self.cache = {}
        self.dicts = {}
        t = self.trace
        self.trace = self.bootstrap
        self.bootstrap.round_trips = 1
        root = self._get(root_id, None, "unit-root", None)
        if root["profile"] != layout.identity:
            raise VerificationError("root names a different profile identity")
        self.roots = {}
        for facet, d in sorted(root["facets"].items()):
            body = self._get(d["id"], d["len"], "facet-root", facet)
            self._check_children(body, {"lo": START, "hi": END, "count": d["count"],
                                        "cov": d["cov"]}, facet)
            self.roots[facet] = body
        if root.get("partition"):
            p = root["partition"]
            self._get(p["id"], p["len"], "partition-root", "partition")
        self.trace = t

    # ---------------------------------------------------------- verification

    def _get(self, oid, length, role, facet):
        if oid in self.cache:
            return self.cache[oid]
        data = self.fetch(oid)
        self.trace.requests += 1
        self.trace.bytes += len(data)
        if self.layout.hasher.digest(data) != oid:
            raise VerificationError(f"object bytes do not match {oid}")
        if length is not None and len(data) != length:
            raise VerificationError("canonical length differs from descriptor")
        header, body = self.layout.encoding.decode(data)
        if header.get("role") != role or header.get("profile") != self.layout.identity \
                or header.get("facet") != facet:
            raise VerificationError(f"unexpected header {header} for {role}/{facet}")
        self.trace.validated += 1
        self.cache[oid] = body
        return body

    def _check_children(self, body, parent, facet):
        ch = body["children"]
        if not ch or body.get("facet") != facet:
            raise VerificationError("node without children or for another facet")
        if body["lo"] != parent["lo"] or body["hi"] != parent["hi"]:
            raise VerificationError("node interval differs from its descriptor")
        if ch[0]["lo"] != parent["lo"] or ch[-1]["hi"] != parent["hi"]:
            raise VerificationError("children do not cover the parent interval")
        for a, b in zip(ch, ch[1:]):
            if a["hi"] != b["lo"] or not key_lt(a["lo"], a["hi"]):
                raise VerificationError("children are not ordered, disjoint and contiguous")
        if not key_lt(ch[-1]["lo"], ch[-1]["hi"]):
            raise VerificationError("empty or inverted interval")
        if sum(c["count"] for c in ch) != parent["count"]:
            raise VerificationError("child counts do not sum to the parent count")
        if aggregate(c["cov"] for c in ch) != parent["cov"]:
            raise VerificationError("parent coverage disagrees with its children")
        for c in ch:
            if c["kind"] == "empty" and (c["count"] != 0 or "id" in c):
                raise VerificationError("empty descriptor with records or identity")
            if c["kind"] in ("leaf", "node") and "id" not in c:
                raise VerificationError("materialized descriptor without identity")

    def _check_leaf(self, body, d, facet):
        rows = body["rows"]
        root_dict = self.roots[facet].get("dict")
        if body.get("facet") != facet or body.get("dict") != (root_dict or {}).get("id"):
            raise VerificationError("leaf facet or dictionary differs from its facet root")
        if len(rows) != d["count"] or not rows:
            raise VerificationError("leaf row count differs from descriptor")
        for a, b in zip(rows, rows[1:]):
            if not a[0] < b[0]:
                raise VerificationError("leaf rows not strictly ordered")
        if key_lt(rows[0][0], d["lo"]) or not key_lt(rows[-1][0], d["hi"]):
            raise VerificationError("leaf row outside the descriptor interval")

    # ---------------------------------------------------------- decoding

    def _decode(self, value, strings, shared):
        if isinstance(value, dict):
            if LOCAL_REF in value and len(value) == 1:
                return strings[value[LOCAL_REF]]
            if SHARED_REF in value and len(value) == 1:
                return shared[value[SHARED_REF]]
            return {k: self._decode(v, strings, shared) for k, v in value.items()}
        if isinstance(value, list):
            return [self._decode(v, strings, shared) for v in value]
        return value

    # ---------------------------------------------------------- lookup

    def lookup(self, queries):
        """queries: [(facet, lo, hi)] -> [(status, rows)] with fully resolved values."""
        self._queries = queries
        results = [[] for _ in queries]
        incomplete = [False] * len(queries)
        pending = []
        for qi, (facet, lo, hi) in enumerate(queries):
            pending += [(qi, facet, None, c) for c in self.roots[facet]["children"]
                        if intersects(c, lo, hi)]
        dict_wanted = {f: self.roots[f]["dict"] for f, _, _ in queries if self.roots[f]["dict"]}
        while pending:
            wave = {}
            for qi, facet, _, d in pending:
                if d["kind"] in ("leaf", "node") and d["id"] not in self.cache:
                    wave[d["id"]] = (d, facet)
            for f, dd in list(dict_wanted.items()):
                if f not in self.dicts:
                    wave[dd["id"]] = ({"len": dd["len"], "kind": "dictionary"}, f)
            if wave:
                self.trace.round_trips += 1
            for oid, (d, facet) in sorted(wave.items()):
                role = {"leaf": "leaf", "node": "node", "dictionary": "dictionary"}[d["kind"]]
                body = self._get(oid, d["len"], role, facet)
                if role == "node":
                    self._check_children(body, d, facet)
                elif role == "leaf":
                    self._check_leaf(body, d, facet)
                else:
                    self.dicts[facet] = body["strings"]
            nxt = []
            for qi, facet, _, d in pending:
                _, lo, hi = queries[qi]
                if d["cov"] != COMPLETE:
                    incomplete[qi] = True
                if d["kind"] == "node":
                    nxt += [(qi, facet, None, c) for c in self.cache[d["id"]]["children"]
                            if intersects(c, lo, hi)]
                elif d["kind"] == "leaf":
                    body = self.cache[d["id"]]
                    shared = self.dicts.get(facet)
                    for k, v in body["rows"]:
                        if not key_lt(k, lo) and key_lt(k, hi):
                            results[qi].append([k, self._decode(v, body["strings"], shared)])
            pending = nxt
        self._resolve_outlines(results)
        return [("unknown" if incomplete[i] else COMPLETE, rows)
                for i, rows in enumerate(results)]

    def _resolve_outlines(self, results):
        refs = {}
        for i, rows in enumerate(results):
            for r in rows:
                if isinstance(r[1], dict):
                    for field, v in r[1].items():
                        if isinstance(v, dict) and OUTLINE_REF in v:
                            refs[(i, r[0], field)] = v
        if not refs:
            return
        wanted = sorted({oid for v in refs.values() for oid in v[OUTLINE_REF]
                         if oid not in self.cache})
        if wanted:
            self.trace.round_trips += 1
        parts = {}
        for i, rows in enumerate(results):
            for r in rows:
                for field in list(r[1]) if isinstance(r[1], dict) else ():
                    ref = refs.get((i, r[0], field))
                    if ref is None:
                        continue
                    facet = self._facet_of(i)
                    text = "".join(self._outline_part(oid, facet, parts) for oid in ref[OUTLINE_REF])
                    if len(text.encode()) != ref["n"]:
                        raise VerificationError("outlined payload length mismatch")
                    r[1] = dict(r[1])
                    r[1][field] = json.loads(text)

    def _outline_part(self, oid, facet, parts):
        if oid not in parts:
            parts[oid] = self._get(oid, None, "outline", facet)["part"]
        return parts[oid]

    def _facet_of(self, i):
        return self._queries[i][0]


# -------------------------------------------------------------- oracle

class Oracle:
    """Answers from the logical records alone: dicts and sorted key lists."""

    def __init__(self, unit):
        self.facets = {}
        for facet, recs in unit["facets"].items():
            if recs is None:
                self.facets[facet] = None
            else:
                self.facets[facet] = ([k for k, _ in recs], {k: v for k, v in recs})

    def answer(self, facet, lo, hi):
        data = self.facets.get(facet)
        if data is None:
            return ("unknown", [])
        keys, values = data
        a = bisect.bisect_left(keys, lo)
        b = len(keys) if hi is END else bisect.bisect_left(keys, hi)
        return (COMPLETE, [[k, values[k]] for k in keys[a:b]])
