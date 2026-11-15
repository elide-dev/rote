"""Control-object schemas (placeholder) and strict validation.

Each binding record is an in-toto v1 statement in a DSSE envelope (TRUST-13).
Predicates follow the spec's record-kind table for the kinds this experiment
needs: anchor, admission, result, discovery, status. Checkpoints and witness
cosignatures are log artifacts, not binding records, and use their own payload
types. Validation is strict: exact field sets, types and enumerations. An unknown
kind is an unsupported required control schema and blocks the operation (BOOT-7).
"""

from . import canon
from .envelope import PREDICATE_PREFIX, STATEMENT_TYPE, Refused

STATES = ("active", "superseded", "withdrawn")
REASONS = ("erroneous-facts", "hazardous-data", "confidential-content", "license",
           "signing-asset-revoked", "removed-upstream", "publisher-request")   # LIFE-2
PURGE_REASONS = ("confidential-content", "license", "hazardous-data")         # LIFE-7
DISPOSITIONS = ("retired", "compromised")                                     # AUTH-5
BUNDLE_SCHEMA = "rote.root-bundle/v0"
TIERS = ("operator", "publisher", "realm")

_str, _int = str, int


def _opt(t):
    return ("opt", t)


def _list(t):
    return ("list", t)


SIGNER = {"identity": _str, "tier": _str}
SCHEMAS = {
    "anchor": {"trust_domain": _str, "version": _int, "predecessor": _opt(_str),
               "expiry": _int, "signer": SIGNER,
               "signers": _list({"kid": _str, "pub": _str, "kinds": _list(_str)}),
               "update_authorities": _list({"kid": _str, "pub": _str}),
               "threshold": _int,
               "removals": _list({"kid": _str, "disposition": _str})},
    "admission": {"subject_kind": _str, "purl": _str, "artifact_id": _str, "sha256": _str,
                  "verification_profile": _str, "match_rule": _str, "signer": SIGNER},
    "result": {"action_key": _str, "output_root": _str, "admission": _str, "signer": SIGNER},
    "status": {"root": _str, "state": _str, "successor": _opt(_str), "reason": _opt(_str),
               "reverses": _opt(_str), "purge": _list(_str), "purge_scope": _str,
               "sequence": _int, "issued": _int, "expiry": _int, "signer": SIGNER},
    "discovery": {"purl": _str, "roots": dict, "layers": _list(_str),
                  "statuses": _list(_str), "bundle": {"digest": _str, "length": _int,
                                                      "schema": _str},
                  "sequence": _int, "issued": _int, "expiry": _int, "signer": SIGNER},
}
CHECKPOINT = {"log_id": _str, "tree_alg": _str, "size": _int, "root": _str,
              "issued": _int, "expiry": _int}
COSIG = {"log_id": _str, "tree_alg": _str, "size": _int, "root": _str, "cosigned": _int,
         "witness": _str}
BUNDLE = {"schema": _str, "purl": _str, "roots": _list(_str), "bindings": _list(_str),
          "delivery_directory": _str}


def _check(v, t, where):
    if isinstance(t, dict):
        if not isinstance(v, dict) or set(v) != set(t):
            raise Refused("schema", f"{where}: fields")
        for k, tt in t.items():
            _check(v[k], tt, f"{where}.{k}")
    elif isinstance(t, tuple) and t[0] == "opt":
        if v is not None:
            _check(v, t[1], where)
    elif isinstance(t, tuple) and t[0] == "list":
        if not isinstance(v, list):
            raise Refused("schema", f"{where}: not a list")
        for i, x in enumerate(v):
            _check(x, t[1], f"{where}[{i}]")
    elif t is dict:
        if not isinstance(v, dict) or not all(isinstance(a, str) and isinstance(b, str)
                                              for a, b in v.items()):
            raise Refused("schema", f"{where}: map")
    elif t is int:
        if not isinstance(v, int) or isinstance(v, bool) or v < 0:
            raise Refused("schema", f"{where}: int")
    elif not isinstance(v, t):
        raise Refused("schema", f"{where}: type")


def validate(obj, schema, where):
    _check(obj, schema, where)
    return obj


def parse_statement(body: bytes):
    """Return (kind, subjects, predicate) of a statement, validated (BOOT-3)."""
    try:
        st = canon.dec(body)
    except ValueError as e:
        raise Refused("malformed", str(e)) from None
    if not isinstance(st, dict) or set(st) != {"_type", "predicate", "predicateType", "subject"}:
        raise Refused("schema", "statement fields")
    if st["_type"] != STATEMENT_TYPE:
        raise Refused("schema", "statement type")
    pt = st["predicateType"]
    if not isinstance(pt, str) or not pt.startswith(PREDICATE_PREFIX) or not pt.endswith("/v0"):
        raise Refused("unsupported-schema", str(pt))
    kind = pt[len(PREDICATE_PREFIX):-3]
    if kind not in SCHEMAS:
        raise Refused("unsupported-schema", kind)
    validate(st["predicate"], SCHEMAS[kind], kind)
    p = st["predicate"]
    if p["signer"]["tier"] not in TIERS:
        raise Refused("schema", "tier")
    if kind == "status":
        _status_semantics(p)
    subjects = st["subject"]
    if not isinstance(subjects, list) or not subjects:
        raise Refused("schema", "subjects")
    return kind, subjects, p


def _status_semantics(p):
    if p["state"] not in STATES:
        raise Refused("schema", "status.state")
    if p["state"] == "withdrawn" and p["reason"] not in REASONS:
        raise Refused("schema", "status.reason")
    if p["state"] == "superseded" and not p["successor"]:
        raise Refused("schema", "status.successor")
    if p["state"] != "withdrawn" and (p["reason"] or p["purge"]):
        raise Refused("schema", "status.reason on non-withdrawal")
    if p["purge"] and p["reason"] not in PURGE_REASONS:
        raise Refused("schema", "status.purge without purge class")
