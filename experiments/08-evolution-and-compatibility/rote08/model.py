"""Versioned identities, canonical objects, strict schemas and converters.

Placeholders, recorded in every report. None of them is a DEC decision:
  encoding  `placeholder-json-v0`: canonical JSON (sorted keys, no whitespace, UTF-8)
  hashes    `sha256` and `blake2b-256`, two real algorithms standing in for DEC-2,
            so algorithm migration (EVOLVE-6) can be exercised
  SpecId    `<name>@<major>#<first 16 hex of sha256(canonical definition)>`

A schema identity binds its whole definition. Editing a definition changes the
SpecId, so an existing identity can never gain fields or meanings (EXTEND-1,
MODEL-28). `tests/test_model.py` pins the launch identities.
"""

import hashlib
import json

ENCODING = "placeholder-json-v0"
HASHES = {
    "sha256": lambda data: hashlib.sha256(data).hexdigest(),
    "blake2b-256": lambda data: hashlib.blake2b(data, digest_size=32).hexdigest(),
}
DESCRIPTOR = "rote.variant@1"          # the variant (root) descriptor every client knows
DESCRIPTOR_NEXT = "rote.variant@2"     # fixtures only: an unknown required control schema


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def digest(obj):
    return hashlib.sha256(canonical(obj)).hexdigest()


# rustdoc item kinds at rustdoc JSON format_version 61 (both pinned toolchains).
KINDS = ("assoc_const", "assoc_type", "attribute", "constant", "enum", "extern_crate",
         "extern_type", "function", "impl", "keyword", "macro", "module", "primitive",
         "proc_attribute", "proc_derive", "static", "struct", "struct_field", "trait",
         "trait_alias", "type_alias", "union", "use", "variant")
NEW_FORM = "new_form"   # hypothetical new type form, fixtures only (rust.decl@3)

DECL_V1 = {"path": "str", "kind": "kind", "span": "span?", "docs": "str?",
           "deprecation": "json?", "attrs": "json", "signature": "json", "links": "json"}
# decl@2 replaces decl@1: `deprecation` moves to a linked annotation (MODEL-28)
# and a derived `summary` (first documentation paragraph) is added.
DECL_V2 = {k: v for k, v in DECL_V1.items() if k != "deprecation"} | {"summary": "str?"}
# The answer of the `declaration` operation, whatever schema served it.
DECL_ANSWER = tuple(sorted(DECL_V1))

DEFINITIONS = {
    "rust.decl@1": {"role": "facet", "facet": "declarations", "shape": "map",
                    "fields": DECL_V1, "kinds": KINDS},
    "rust.decl@2": {"role": "facet", "facet": "declarations", "shape": "map",
                    "fields": DECL_V2, "kinds": KINDS, "replaces": "rust.decl@1",
                    "requires": {"declaration": "rust.deprecation@1"},
                    "preserves": ["declaration", "prefix", "references"],
                    "migration": {"from rust.decl@1": "preserving, with rust.deprecation@1",
                                  "to rust.decl@1": "lossy without rust.deprecation@1"}},
    "rust.decl@3": {"role": "facet", "facet": "declarations", "shape": "map",
                    "fields": DECL_V2, "kinds": (*KINDS, NEW_FORM), "replaces": "rust.decl@2",
                    "requires": {"declaration": "rust.deprecation@1"},
                    "preserves": ["declaration", "prefix", "references"],
                    "migration": {"to rust.decl@2": f"lossy: drops kind {NEW_FORM}"}},
    "rust.deprecation@1": {"role": "annotation", "subject": "rust.decl@2", "value": "json?"},
    "rust.exports@1": {"role": "facet", "facet": "exports", "shape": "map+unresolved",
                       "fields": {"path": "str", "kind": "str", "target": "str"}},
    "rust.refs@1": {"role": "facet", "facet": "references", "shape": "list",
                    "fields": {"file": "str", "line": "int", "col": "int", "len": "int",
                               "target": "str"}},
    "rust.bindings@2": {"role": "annotation", "subject": "rust.refs@1", "value": "str?",
                        "resolver": "resolve-decl-v2"},
}


def spec_id(name):
    return f"{name}#{hashlib.sha256(canonical(DEFINITIONS[name])).hexdigest()[:16]}"


SPECS = {name: spec_id(name) for name in DEFINITIONS}
BY_ID = {v: k for k, v in SPECS.items()}


# ------------------------------------------------------------------ objects

class Refusal(Exception):
    """An object cannot be used. `kind` is 'unsupported' or 'malformed' (MODEL-27)."""

    def __init__(self, kind, reason):
        super().__init__(f"{kind}: {reason}")
        self.kind = kind
        self.reason = reason


def encode(name, body, alg="sha256", spec=None):
    """Canonical bytes of an object and its algorithm-tagged identity."""
    data = canonical({"enc": ENCODING, "spec": spec or SPECS[name], "body": body})
    return f"{alg}:{HASHES[alg](data)}", data


def retag(oid, data, alg):
    """The same canonical bytes named under another algorithm (EVOLVE-6 rehash)."""
    if verify_identity(oid, data) is not True:
        raise ValueError("refusing to rehash bytes that do not match their identity")
    return f"{alg}:{HASHES[alg](data)}"


def verify_identity(oid, data):
    alg, _, hexd = oid.partition(":")
    if alg not in HASHES:
        return "unknown-algorithm"
    return HASHES[alg](data) == hexd


def relay_check(oid, data, algs):
    """What an opaque relay may do (MODEL-27, SAFE-6): byte identity only."""
    alg = oid.partition(":")[0]
    if alg not in algs:
        raise Refusal("unsupported", "algorithm")
    if verify_identity(oid, data) is not True:
        raise Refusal("malformed", "identity")
    return {"opaque": True, "verified": "byte-identity", "semantic_validity": None}


def open_object(oid, data, algs, specs):
    """Verify identity, canonical encoding, schema support and strict validity."""
    alg = oid.partition(":")[0]
    if alg not in algs:
        raise Refusal("unsupported", "algorithm")
    if verify_identity(oid, data) is not True:
        raise Refusal("malformed", "identity")
    try:
        doc = json.loads(data)
    except ValueError:
        raise Refusal("malformed", "encoding") from None
    if not isinstance(doc, dict) or set(doc) != {"enc", "spec", "body"}:
        raise Refusal("malformed", "header")
    if doc["enc"] != ENCODING:
        raise Refusal("unsupported", "encoding")
    if canonical(doc) != data:
        raise Refusal("malformed", "noncanonical")
    name = BY_ID.get(doc["spec"])
    if name is None or name not in specs:
        raise Refusal("unsupported", "schema")
    problem = validate(name, doc["body"])
    if problem:
        raise Refusal("malformed", f"schema-violation: {problem}")
    return name, doc["body"]


def object_spec(data):
    """Header SpecId of canonical bytes (no validation)."""
    return json.loads(data)["spec"]


# ------------------------------------------------------------------ validation

def _type_ok(kind, value, kinds):
    if kind.endswith("?"):
        if value is None:
            return True
        kind = kind[:-1]
    if kind == "str":
        return isinstance(value, str)
    if kind == "int":
        return isinstance(value, int) and not isinstance(value, bool)
    if kind == "json":
        return value is not None
    if kind == "kind":
        return value in kinds
    if kind == "span":
        return (isinstance(value, dict) and set(value) == {"file", "begin", "end"}
                and isinstance(value["file"], str)
                and all(isinstance(value[k], list) and len(value[k]) == 2
                        and all(isinstance(x, int) for x in value[k]) for k in ("begin", "end")))
    raise ValueError(f"unknown field type {kind}")


def _record_problem(fields, rec, kinds):
    if not isinstance(rec, dict):
        return "record is not a map"
    if set(rec) != set(fields):
        extra = sorted(set(rec) - set(fields))
        missing = sorted(set(fields) - set(rec))
        return f"fields differ (extra {extra}, missing {missing})"
    for name, kind in fields.items():
        if not _type_ok(kind, rec[name], kinds):
            return f"field {name} is not {kind}"
    return None


def validate(name, body):
    """Strict validation (MODEL-26): exact fields, defined enumeration values only."""
    d = DEFINITIONS[name]
    if not isinstance(body, dict):
        return "body is not a map"
    if d["role"] == "annotation":
        if set(body) != {"subject", "records"} or not isinstance(body["subject"], str) \
                or not isinstance(body["records"], dict):
            return "annotation shape"
        for k, v in body["records"].items():
            if not _type_ok(d["value"], v, ()):
                return f"annotation value for {k}"
        return None
    shape = d["shape"]
    expected = {"records", "unresolved"} if shape == "map+unresolved" else {"records"}
    if set(body) != expected:
        return "body keys"
    kinds = d.get("kinds", ())
    records = body["records"]
    if shape == "list":
        if not isinstance(records, list):
            return "records is not a list"
        items = records
    else:
        if not isinstance(records, dict):
            return "records is not a map"
        items = records.values()
    for rec in items:
        problem = _record_problem(d["fields"], rec, kinds)
        if problem:
            return problem
    if shape == "map+unresolved" and not isinstance(body["unresolved"], list):
        return "unresolved is not a list"
    return None


# ------------------------------------------------------------------ converters

def summary_of(docs):
    """First documentation paragraph, whitespace-collapsed (derived; preserving)."""
    if not docs:
        return None
    para = docs.strip().split("\n\n", 1)[0]
    return " ".join(para.split()) or None


def decl_v1_to_v2(body1):
    """rust.decl@1 -> (rust.decl@2 body, deprecation annotation records, report).

    Preserving: `summary` is derived, and every `deprecation` moves to the
    annotation, including explicit nulls, so absence never means "not deprecated".
    """
    records2, annot = {}, {}
    for key, rec in body1["records"].items():
        r = {k: v for k, v in rec.items() if k != "deprecation"}
        r["summary"] = summary_of(rec["docs"])
        records2[key] = r
        annot[key] = rec["deprecation"]
    report = {"direction": "rust.decl@1 -> rust.decl@2", "records": len(records2),
              "preserved": len(records2), "dropped": {}, "lossy": False}
    return {"records": records2}, annot, report


def decl_v2_to_v1(body2, annot_records=None):
    """rust.decl@2 (+ rust.deprecation@1) -> rust.decl@1, or a refusal report.

    Without the annotation every record's deprecation is unknown, and decl@1 has
    no way to say "unknown". Emitting null would claim "not deprecated", so the
    converter emits nothing and reports the loss (EVOLVE-5). Dropping `summary`
    loses nothing: decl@1 never carried it and it is derivable from `docs`.
    """
    records = body2["records"]
    if annot_records is None or any(k not in annot_records for k in records):
        missing = len(records) if annot_records is None else \
            sum(1 for k in records if k not in annot_records)
        return None, {"direction": "rust.decl@2 -> rust.decl@1", "records": len(records),
                      "preserved": 0, "lossy": True,
                      "dropped": {"deprecation (unknown, not representable)": missing},
                      "emitted": False}
    out = {}
    for key, rec in records.items():
        r = {k: v for k, v in rec.items() if k != "summary"}
        r["deprecation"] = annot_records[key]
        out[key] = r
    return {"records": out}, {"direction": "rust.decl@2 -> rust.decl@1", "records": len(out),
                              "preserved": len(out), "lossy": False,
                              "dropped": {"summary (derivable)": len(out)}, "emitted": True}


def decl_v3_to_v2(body3):
    """rust.decl@3 -> rust.decl@2: records of the new type form cannot be represented.

    The output variant must declare the omitted kinds in its coverage so a lookup
    that finds nothing is answered incomplete, never not-found (EXTEND-4).
    """
    kept = {k: r for k, r in body3["records"].items() if r["kind"] != NEW_FORM}
    dropped = len(body3["records"]) - len(kept)
    return {"records": kept}, {"direction": "rust.decl@3 -> rust.decl@2",
                               "records": len(body3["records"]), "preserved": len(kept),
                               "lossy": dropped > 0, "dropped": {f"kind {NEW_FORM}": dropped},
                               "omitted_kinds": [NEW_FORM] if dropped else []}
