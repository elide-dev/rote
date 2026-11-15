"""Facets, relation cardinality (SEL-9), coverage, and source-layer encoding.

Unit facts use experiment 00's canonical shape:
  {"declarations": {"path|kind": value}, "exports": {"path|kind": value},
   "references": [{"file","line","col","len","target"}] or None,
   "unresolved_exports": [...]}
plus two fields that only fixtures use: "locals" (a layer-local key table: a value
{"$local": n} names locals[n] in the same instance, as a cyclic group would) and
"references_partial" (the producer analyzed only some files).

Facets of the projection `closure-v1` (MERKLE-10):
  decl    nested, singleton  key `path|kind`; value = 00's declaration.
  export  nested, singleton  key `path|kind`; value = 00's export.
  name    flat, set          source key `last\\x1fpath|kind`, normalized key
                             `last\\x1finstance\\x1fpath|kind`; last = final path
                             segment. Serves closure-wide prefix lookup.
  ref     flat, set          source key `target\\x1ffile\\x1fLLLLLLL:CCCCC:NNNNN`,
                             normalized `target\\x1finstance\\x1ffile\\x1fpos`.
                             Serves closure-wide references-by-target.
Sources carry the same per-unit `name` and `ref` indexes, so lazy execution is
not handicapped by a missing index: normalization only merges them.
"""

from .ext import canonical_json
from .tree import MemStore, encode_rows

SEP = "\x1f"
NESTED = ("decl", "export")
FLAT = ("name", "ref")
FACETS = NESTED + FLAT
CARDINALITY = {"decl": "singleton", "export": "singleton", "name": "set", "ref": "set"}
FACT_SCHEMA = "rote03-facts/v0"
SUPPORTED_SCHEMAS = frozenset({FACT_SCHEMA})

COMPLETE, PARTIAL, NOT_ANALYZED = "complete", "partial", "not-analyzed"
MISSING = "missing"      # no admitted layer for the instance (excluded, absent)
CONFLICT = "$conflict"
LOCAL, REF = "$local", "$ref"


def last_segment(key):
    return key.split("|", 1)[0].rsplit("::", 1)[-1]


def pos(line, col, length):
    return f"{line:07d}:{col:05d}:{length:05d}"


def merge_cov(covs):
    """Coverage of the union of admitted claims for one instance and facet.

    Pinned rule `union-max-v0`: a complete claim covers the facet; otherwise any
    partial claim makes it partial; otherwise it was not analyzed. Instances with
    no admitted layer are MISSING (set by the caller, never inferred as empty).
    """
    covs = set(covs)
    if COMPLETE in covs:
        return COMPLETE
    if PARTIAL in covs:
        return PARTIAL
    return NOT_ANALYZED


def facet_rows(facts):
    """{facet: (cov, sorted rows)} for one unit's facts, in source (unit-local) keys."""
    decls = facts["declarations"]
    exports = facts["exports"]
    exp_cov = PARTIAL if facts.get("unresolved_exports") else COMPLETE
    refs = facts.get("references")
    if refs is None:
        ref_cov, ref_rows = NOT_ANALYZED, []
    else:
        ref_cov = PARTIAL if facts.get("references_partial") else COMPLETE
        keys = {f"{r['target']}{SEP}{r['file']}{SEP}{pos(r['line'], r['col'], r['len'])}"
                for r in refs}
        ref_rows = [[k, {}] for k in sorted(keys)]
    return {
        "decl": (COMPLETE, [[k, decls[k]] for k in sorted(decls)]),
        "export": (exp_cov, [[k, exports[k]] for k in sorted(exports)]),
        "name": (exp_cov, [[k, {}] for k in sorted(f"{last_segment(e)}{SEP}{e}"
                                                    for e in exports)]),
        "ref": (ref_cov, ref_rows),
    }


def encode_layer(profile, store, instance, facts, schema=FACT_SCHEMA, stats=None):
    """Encode one unit's facts as a source layer; returns the layer root ObjectId.

    The layer root binds schema, instance, the facet roots and the local key table.
    It carries no producer: equal facts for the same instance have one source root
    whoever produced them (the producer is in the layer *record*).
    """
    facets = {}
    for f, (cov, rows) in facet_rows(facts).items():
        facets[f] = encode_rows(profile, store, f, rows, cov, stats=stats).desc
    oid, _ = profile.put(store, "layer-root",
                         {"schema": schema, "instance": instance, "facets": facets,
                          "locals": facts.get("locals")}, stats)
    return oid


def layer_record(hasher, producer, instance, schema, source_root):
    material = {"producer": producer, "instance": instance, "schema": schema,
                "source_root": source_root}
    return {"layer": hasher.digest(canonical_json(material)), **material}


def resolve_locals(value, table):
    """Replace {"$local": n} by {"$ref": table[n]} (canonical, history-free)."""
    if isinstance(value, dict):
        if set(value) == {LOCAL}:
            return {REF: table[value[LOCAL]]}
        return {k: resolve_locals(v, table) for k, v in value.items()}
    if isinstance(value, list):
        return [resolve_locals(v, table) for v in value]
    return value


def merge_singleton(values):
    """SEL-9: equal facts collapse; differing claims stay explicit (rule `explicit-v0`)."""
    distinct = {canonical_json(v): v for v in values}
    if len(distinct) == 1:
        return next(iter(distinct.values())), False
    return {CONFLICT: [distinct[k] for k in sorted(distinct)]}, True


def new_store():
    return MemStore()
