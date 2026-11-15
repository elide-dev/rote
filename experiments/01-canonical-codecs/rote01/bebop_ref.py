"""Expected strict Bebop bytes for a typed pilot value, independent of the Java codec.

The wire primitives (fixed-width integers, strings, arrays, the indexed message layout with its
canonical directory and boundary choices, unions) are taken from truffledata's
`bebop/fixtures/gen.py` at the pinned commit: an encoder written from the wire rules that shares
no code with the codec. Only its function definitions are loaded (the script writes files when
run). The schema walk and the strict canonical rules (NaN patterns, set and map order by encoded
bytes, distinctness) are this module's.
"""

import ast
import struct
import uuid as uuidlib

from . import paths
from .reference import HostError, float_value, normalize

_GEN = None
CANONICAL_NAN = {"float16": 0x7E00, "bfloat16": 0x7FC0, "float32": 0x7FC00000, "float64": 0x7FF8000000000000}
INT_FORMAT = {"byte": "<B", "int8": "<b", "int16": "<h", "uint16": "<H", "int32": "<i", "uint32": "<I",
              "int64": "<q", "uint64": "<Q"}


def gen():
    global _GEN
    if _GEN is None:
        source = (paths.TRUFFLEDATA / "bebop/fixtures/gen.py").read_text()
        tree = ast.parse(source)
        tree.body = [n for n in tree.body if isinstance(n, ast.FunctionDef)]
        ns = {"struct": struct, "uuid": uuidlib}
        exec(compile(tree, "gen.py(functions)", "exec"), ns)
        _GEN = ns
    return _GEN


def encode(schema, t, v):
    g = gen()
    if isinstance(t, str):
        if t == "bool":
            return g["u8"](1 if v["bool"] else 0)
        if t in INT_FORMAT:
            return struct.pack(INT_FORMAT[t], normalize(schema, t, v))
        if t in ("int128", "uint128"):
            return g["i128"](normalize(schema, t, v))
        if t in CANONICAL_NAN:
            f = float_value(t, v)
            bits = CANONICAL_NAN[t] if f == ("nan",) else f[1]
            width = {"float16": 2, "bfloat16": 2, "float32": 4, "float64": 8}[t]
            return bits.to_bytes(width, "little")
        if t == "string":
            return g["string"](normalize(schema, t, v))
        if t == "uuid":
            return uuidlib.UUID(v["uuid"]).bytes
        if t in ("timestamp", "utc-instant"):
            _, s, n, o = normalize(schema, t, v)
            return g["timestamp"](s, n, o)
        if t == "duration":
            _, s, n = normalize(schema, t, v)
            return g["duration"](s, n)
        raise HostError(f"unsupported {t}")
    if "array" in t or "set" in t or "fixed" in t:
        elem = t.get("array") or t.get("set") or t["fixed"][0]
        if elem == "byte" and "bytes" in v:
            items = [bytes([b]) for b in bytes.fromhex(v["bytes"])]
        else:
            items = [encode(schema, elem, x) for x in (v.get("seq") if "seq" in v else v["set"])]
        if "set" in t:
            items = sorted(set(items))
        if "fixed" in t:
            return b"".join(items)
        return g["array"](items)
    if "map" in t:
        kt, vt = t["map"]
        entries = sorted((encode(schema, kt, k), encode(schema, vt, x)) for k, x in v["map"])
        keys = [k for k, _ in entries]
        if len(set(keys)) != len(keys):
            raise HostError("map keys collapse")
        return g["u32"](len(entries)) + b"".join(k + x for k, x in entries)
    kind, d = schema.defs[t["ref"]]
    if kind == "enum":
        return struct.pack(INT_FORMAT[d["base"]], normalize(schema, t, v)[2])
    if kind == "struct":
        return b"".join(encode(schema, f[1], x) for f, x in zip(d["fields"], v["record"]))
    if kind == "message":
        return g["message"]([(f[0], encode(schema, f[2], x)) for f, x in zip(d["fields"], v["record"]) if x is not None])
    disc, inner = v["union"]
    for b_disc, _name, bt in d["branches"]:
        if b_disc == disc:
            return g["union"](disc, encode(schema, bt, inner))
    raise HostError("unknown discriminator")
