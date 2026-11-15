"""Clients with explicit capabilities, variant selection, and refusal semantics.

A client knows a set of schemas, hash algorithms, descriptor versions,
extensions and operations, and computes context keys under one key scheme for
one toolchain. For each unit in a query's scope it looks up the variants listed
for its own exact context and tries them in preference order. For each variant
it checks, in this fixed order, and records the first failure as the variant's
refusal reason:

  state       withdrawn / retired (listed status records carry no objects)
  descriptor  unknown variant descriptor version (unknown control schema, BOOT-7)
  capability  the variant lacks a facet or layer the operation needs
  schema      a needed schema is unknown to the client (MODEL-27: opaque)
  algorithm   a needed identity uses an algorithm outside its policy (EVOLVE-6)
  annotation  the facet's schema requires a linked annotation that is absent
  extension   a required extension for this operation is unknown (EVOLVE-1)
  malformed   bytes fail identity, canonical form, strict validation, or links

A unit with no usable variant is refused with the set of its variants' reasons
(or `uncovered` when nothing is listed for its context). Other operations are
not blocked by one operation's failure (EVOLVE-1). A scope operation with some
refused units is `incomplete` with the answered part; with none answered it is
`refused`. Nothing refused or unknown is ever rendered as an empty complete
result (EXTEND-4, EVOLVE-2).

Two **known-unsound control clients** must be caught by the oracle comparison:
`naive` takes the newest variant whatever its state or schema and reads missing
objects and fields as empty; `nearby_toolchain` substitutes another toolchain's
variant when its exact context is missing.
"""

import json
from collections import OrderedDict
from dataclasses import dataclass, field

from .model import (DECL_ANSWER, DEFINITIONS, DESCRIPTOR, Refusal, open_object,
                    verify_identity)

OPS = ("declaration", "prefix", "references", "refs-to-decl")
NEEDS = {"declaration": ("declarations",), "prefix": ("exports",),
         "references": ("references",), "refs-to-decl": ("references", "bindings")}
BINDINGS = "rust.bindings@2"
ALL_SPECS = frozenset(DEFINITIONS)


@dataclass(frozen=True)
class Client:
    name: str
    specs: frozenset
    algs: frozenset
    ops: frozenset
    scheme: str
    toolchain: str
    prefer: tuple = ()                       # declaration schemas, most preferred first
    extensions: frozenset = frozenset()
    descriptors: frozenset = frozenset({DESCRIPTOR})
    naive: bool = False                      # control: known-unsound
    nearby_toolchain: bool = False           # control: known-unsound

    @classmethod
    def from_config(cls, name, raw, scheme, toolchain):
        return cls(name, frozenset(raw["specs"]), frozenset(raw["algorithms"]),
                   frozenset(raw["operations"]), raw.get("scheme", scheme),
                   raw.get("toolchain", toolchain), tuple(raw.get("prefer", ())),
                   frozenset(raw.get("extensions", ())),
                   frozenset(raw.get("descriptors", [DESCRIPTOR])),
                   bool(raw.get("naive", False)), bool(raw.get("nearby_toolchain", False)))


@dataclass(frozen=True)
class Query:
    op: str
    scope: tuple       # ((unit label, ((scheme, toolchain, key), ...)), ...)
    args: tuple


@dataclass
class Answer:
    status: str        # complete | incomplete | refused
    value: object      # None when refused
    reasons: dict = field(default_factory=dict)   # unit label -> sorted reason tuple

    def as_json(self):
        return {"status": self.status, "value": self.value,
                "reasons": {k: list(v) for k, v in sorted(self.reasons.items())}}


def combine(op, results):
    """results: [(label, 'ok'|'refused', value, reasons set)] -> Answer."""
    reasons = {label: tuple(sorted(r)) for label, _, _, r in results if r}
    if op == "declaration":
        label, kind, value, r = results[0]
        if kind != "ok":
            return Answer("refused", None, reasons)
        return Answer("incomplete", None, reasons) if r else Answer("complete", value, reasons)
    oks = [value for _, kind, value, _ in results if kind == "ok"]
    if not oks:
        return Answer("refused", None, reasons)
    value = sorted(x for v in oks for x in v)
    return Answer("complete" if not reasons else "incomplete", value, reasons)


def segment(export_key):
    return export_key.partition("|")[0].rsplit("::", 1)[-1]


class Decoder:
    """Verified-decode cache keyed by object id.

    open_object's verdict depends only on the bytes (identity, canonical form,
    strict validation), so it is cached per identity. Per-client acceptance
    (algorithm policy, known schemas) is re-checked on every use.
    """

    def __init__(self, capacity=256):
        self.capacity = capacity
        self.cache = OrderedDict()
        self.opened = 0
        self.opened_bytes = 0

    def open(self, oid, data, algs, specs):
        alg = oid.partition(":")[0]
        if alg not in algs:
            raise Refusal("unsupported", "algorithm")
        hit = self.cache.get(oid)
        if hit is None:
            try:
                hit = open_object(oid, data, frozenset({alg}), ALL_SPECS)
            except Refusal as refusal:
                hit = refusal
            self.opened += 1
            self.opened_bytes += len(data)
            self.cache[oid] = hit
            if len(self.cache) > self.capacity:
                self.cache.popitem(last=False)
        else:
            self.cache.move_to_end(oid)
        if isinstance(hit, Refusal):
            raise hit
        name, body = hit
        if name not in specs:
            raise Refusal("unsupported", "schema")
        return name, body


class Evaluator:
    def __init__(self, decoder=None):
        self.decoder = decoder or Decoder()

    # ---------------------------------------------------------------- entry

    def evaluate(self, client, q, disc):
        if q.op not in client.ops:
            return Answer("refused", None, {"*": ("operation",)})
        return combine(q.op, [self._unit(client, q, label, ctxs, disc) for label, ctxs in q.scope])

    def _unit(self, c, q, label, contexts, disc):
        own = [ctx for ctx in contexts if ctx[0] == c.scheme and ctx[1] == c.toolchain]
        entries = disc.lookup(own[0]) if own else []
        if not entries and c.nearby_toolchain:
            for ctx in contexts:
                if ctx[0] == c.scheme and (entries := disc.lookup(ctx)):
                    break
        if not entries:
            return label, "refused", None, {"uncovered"}
        if c.naive:
            return self._naive(q, label, entries, disc)
        reasons = set()
        for v, state in sorted(entries, key=lambda e: self._rank(c, e[0])):
            reason = self._check(c, q.op, v, state)
            if reason:
                reasons.add(reason)
                continue
            try:
                bodies = self._open(c, q.op, v, disc)
            except Refusal as refusal:
                reasons.add("malformed" if refusal.kind == "malformed" else refusal.reason)
                continue
            if bodies is None:
                reasons.add("unavailable")
                continue
            value, notes = self._run(q, label, v, bodies)
            return label, "ok", value, notes
        return label, "refused", None, reasons

    @staticmethod
    def _rank(c, v):
        decl = v.schema("declarations")
        pref = c.prefer.index(decl) if decl in c.prefer else len(c.prefer)
        return pref, -v.release, v.vid

    # ---------------------------------------------------------------- checks

    @staticmethod
    def _needed(op, v):
        out = []
        for need in NEEDS[op]:
            if need == "bindings":
                out.append(("bindings", BINDINGS, v.annotation(BINDINGS)))
            else:
                out.append((need, v.schema(need), v.facet(need)))
        if op == "declaration" and v.schema("declarations") in DEFINITIONS:
            req = DEFINITIONS[v.schema("declarations")].get("requires", {}).get("declaration")
            if req:
                out.append(("annotation", req, v.annotation(req)))
        return out

    def _check(self, c, op, v, state):
        if state != "active":
            return "withdrawn" if state.startswith("withdrawn") else state
        if v.descriptor not in c.descriptors:
            return "descriptor"
        needed = self._needed(op, v)
        base = [n for n in needed if n[0] != "annotation"]
        if any(oid is None for _, _, oid in base):
            return "capability"
        if any(spec not in c.specs for _, spec, _ in base):
            return "schema"
        if any(oid.partition(":")[0] not in c.algs for _, _, oid in base):
            return "algorithm"
        for role, spec, oid in needed:
            if role == "annotation":
                if oid is None:
                    return "annotation"
                if spec not in c.specs:
                    return "schema"
                if oid.partition(":")[0] not in c.algs:
                    return "algorithm"
        for ext, ops in v.extensions:
            if op in ops and ext not in c.extensions:
                return "extension"
        return None

    def _open(self, c, op, v, disc):
        bodies, raw = {}, {}
        for role, spec, oid in self._needed(op, v):
            data = disc.fetch(oid)
            if data is None:
                return None
            name, body = self.decoder.open(oid, data, c.algs, c.specs)
            if name != spec:
                raise Refusal("malformed", "descriptor-mismatch")
            bodies[role] = body
            raw[role] = data
        # A linked layer names its subject by identity; the client must accept
        # that identity's algorithm and check it names the bytes it is using.
        for role, subject in (("annotation", "declarations"), ("bindings", "references")):
            if role in bodies:
                sid = bodies[role]["subject"]
                if sid.partition(":")[0] not in c.algs:
                    raise Refusal("unsupported", "algorithm")
                if verify_identity(sid, raw[subject]) is not True:
                    raise Refusal("malformed", "subject-link")
        return bodies

    # ---------------------------------------------------------------- operations

    @staticmethod
    def _run(q, label, v, bodies):
        op, args = q.op, q.args
        if op == "declaration":
            dk = args[0]
            rec = bodies["declarations"]["records"].get(dk)
            if rec is None:
                omitted = dict(v.coverage).get("omitted_kinds")
                return None, ({"omitted-kinds"} if omitted else set())
            if "annotation" not in bodies:
                return {f: rec[f] for f in DECL_ANSWER}, set()
            annot = bodies["annotation"]["records"]
            if dk not in annot:
                return None, {"annotation-entry"}
            ans = {f: rec[f] for f in DECL_ANSWER if f != "deprecation"}
            ans["deprecation"] = annot[dk]
            return ans, set()
        if op == "prefix":
            ex = bodies["exports"]
            value = [(label, k) for k in ex["records"] if segment(k).startswith(args[0])]
            return value, ({"unresolved-exports"} if ex["unresolved"] else set())
        refs = bodies["references"]["records"]
        if op == "references":
            want = args[0] + "|"
            return [(label, r["file"], r["line"], r["col"], r["len"])
                    for r in refs if r["target"].startswith(want)], set()
        bind = bodies["bindings"]["records"]
        want = f"{args[0]}|{args[1]}"
        notes = {"binding-entry"} if any(r["target"] not in bind for r in refs) else set()
        return [(label, r["file"], r["line"], r["col"], r["len"])
                for r in refs if bind.get(r["target"]) == want], notes

    # ---------------------------------------------------------------- control

    def _naive(self, q, label, entries, disc):
        """Known-unsound: newest variant whatever its state or schema; lenient reads."""
        v, _ = max(entries, key=lambda e: (e[0].release, e[0].vid))

        def body(oid):
            data = disc.fetch(oid) if oid else None
            return None if data is None else json.loads(data)["body"]

        op, args = q.op, q.args
        if op == "declaration":
            b = body(v.facet("declarations")) or {"records": {}}
            rec = b["records"].get(args[0])
            return label, "ok", None if rec is None else {f: rec.get(f) for f in DECL_ANSWER}, set()
        if op == "prefix":
            b = body(v.facet("exports")) or {"records": {}}
            return label, "ok", [(label, k) for k in b["records"]
                                 if segment(k).startswith(args[0])], set()
        refs = (body(v.facet("references")) or {"records": []})["records"]
        if op == "references":
            want = args[0] + "|"
            return label, "ok", [(label, r["file"], r["line"], r["col"], r["len"])
                                 for r in refs if r["target"].startswith(want)], set()
        bind = (body(v.annotation(BINDINGS)) or {"records": {}})["records"]
        want = f"{args[0]}|{args[1]}"
        return label, "ok", [(label, r["file"], r["line"], r["col"], r["len"])
                             for r in refs if bind.get(r["target"]) == want], set()
