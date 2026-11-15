"""Expected canonical Cap'n Proto bytes for a typed pilot value, independent of the Rust driver.

This module applies the documented mapping (rote01.capnp_gen) to write a Cap'n Proto text
literal, and the reference C++ implementation canonicalizes it:
`capnp convert text:canonical build/gen/pilot.capnp <Root>`. Host normalization (set order and
distinctness, map order, canonical NaN) is applied here, by the mapping's logical order.
"""

import math
import struct
import subprocess
import uuid as uuidlib

from . import paths
from .capnp_gen import Generator
from .reference import HostError, float_value, normalize

CANONICAL_NAN = {"float32": 0x7FC00000, "float64": 0x7FF8000000000000, "float16": 0x7E00, "bfloat16": 0x7FC0}


def logical_key(schema, t, v):
    """The mapping's order for set elements and map keys (abstract values compared exactly)."""
    a = normalize(schema, t, v)
    if isinstance(a, str):
        return (0, a.encode("utf-8"))
    if isinstance(a, bool) or isinstance(a, int):
        return (1, int(a))
    if isinstance(a, tuple) and a and a[0] == "uuid":
        return (2, a[1])
    if isinstance(a, tuple) and a and a[0] in ("ts", "dur"):
        return (3, a[1:])
    if isinstance(a, tuple) and a and a[0] == "enum":
        return (1, a[2])
    if isinstance(a, tuple) and a and a[0] == "struct" and not a[2]:
        return (4, ())
    if isinstance(a, tuple) and a and a[0] == "f":
        return (5, CANONICAL_NAN[a[1]] if a[2] == ("nan",) else a[2][1])
    raise HostError(f"no logical order defined for {t}")


def _float_lit(kind, bits):
    if kind == "float64":
        f = struct.unpack("<d", bits.to_bytes(8, "little"))[0]
    else:
        f = struct.unpack("<f", bits.to_bytes(4, "little"))[0]
    if math.isinf(f):
        return "inf" if f > 0 else "-inf"
    if f == 0 and math.copysign(1, f) < 0:
        return "-0.0"
    return repr(f)


def _text(s):
    out = []
    for ch in s:
        o = ord(ch)
        if ch == '"':
            out.append('\\"')
        elif ch == "\\":
            out.append("\\\\")
        elif o < 0x20 or o == 0x7F or ch in "()[]{}":
            # `capnp convert` splits its text input stream by bracket matching that ignores
            # string literals, so brackets inside strings are written as escapes.
            out.append(f"\\x{o:02x}")
        else:
            out.append(ch)
    return '"' + "".join(out) + '"'


class Writer:
    def __init__(self, schema):
        self.schema = schema
        self.gen = Generator(schema.doc)

    def lit(self, t, v):
        s = self.schema
        if isinstance(t, str):
            if t == "bool":
                return "true" if v["bool"] else "false"
            if t in ("float32", "float64"):
                f = float_value(t, v)
                return "nan" if f == ("nan",) else _float_lit(t, f[1])
            if t in ("float16", "bfloat16"):
                f = float_value(t, v)
                return str(CANONICAL_NAN[t] if f == ("nan",) else f[1])
            if t == "string":
                return _text(normalize(s, t, v))
            if t == "uuid":
                b = uuidlib.UUID(v["uuid"]).bytes
                return f"(hi = {int.from_bytes(b[:8], 'big')}, lo = {int.from_bytes(b[8:], 'big')})"
            if t in ("timestamp", "utc-instant"):
                _, sec, n, o = normalize(s, t, v)
                return f"(seconds = {sec}, nanos = {n}, offsetMs = {o})"
            if t == "duration":
                _, sec, n = normalize(s, t, v)
                return f"(seconds = {sec}, nanos = {n})"
            if t == "int128":
                n = normalize(s, t, v)
                return f"(lo = {n & (2**64 - 1)}, hi = {n >> 64})"
            if t == "uint128":
                n = normalize(s, t, v)
                return f"(lo = {n & (2**64 - 1)}, hi = {n >> 64})"
            return str(normalize(s, t, v))
        if "array" in t and t["array"] == "byte":
            data = bytes.fromhex(v["bytes"]) if "bytes" in v else bytes(int(x["int"]) for x in v["seq"])
            # The text parser rejects an empty hex literal; "" is the empty Data value.
            return f'0x"{data.hex()}"' if data else '""'
        if "array" in t or "set" in t or "fixed" in t:
            elem = t.get("array") or t.get("set") or t["fixed"][0]
            items = v["seq"] if "seq" in v else v["set"]
            if "set" in t:
                unique = {}
                for x in items:
                    unique.setdefault(logical_key(s, elem, x), x)
                items = [unique[k] for k in sorted(unique)]
            return "[" + ", ".join(self.lit(elem, x) for x in items) + "]"
        if "map" in t:
            kt, vt = t["map"]
            keyed = {}
            for k, x in v["map"]:
                key = logical_key(s, kt, k)
                if key in keyed:
                    raise HostError("map keys collapse")
                keyed[key] = (k, x)
            return "[" + ", ".join(f"(key = {self.lit(kt, keyed[key][0])}, value = {self.lit(vt, keyed[key][1])})"
                                   for key in sorted(keyed)) + "]"
        kind, d = s.defs[t["ref"]]
        if kind == "enum":
            n = normalize(s, t, v)[2]
            return next(m[0] for m in d["members"] if int(m[1]) == n)
        if kind == "struct":
            return "(" + ", ".join(f"{f[0]} = {self.lit(f[1], x)}" for f, x in zip(d["fields"], v["record"])) + ")"
        if kind == "message":
            parts = []
            for (_tag, name, ft), x in zip(d["fields"], v["record"]):
                if x is None:
                    continue
                inner = self.lit(ft, x)
                parts.append(f"{name} = {inner}" if self.gen.is_pointer(ft) else f"{name} = (value = {inner})")
            return "(" + ", ".join(parts) + ")"
        disc, inner = v["union"]
        for b_disc, name, bt in d["branches"]:
            if b_disc == disc:
                return f"({name} = {self.lit(bt, inner)})"
        raise HostError("unknown discriminator")


def canonical(schema, root, value):
    """Bytes from the reference C++ canonicalizer, or raises with its diagnostic."""
    text = Writer(schema).lit({"ref": root}, value)
    r = subprocess.run(["capnp", "convert", "text:canonical", str(paths.CAPNP_SCHEMA), root],
                       input=text.encode("utf-8"), capture_output=True)
    if r.returncode != 0 or b"*** ERROR" in r.stdout:
        raise RuntimeError(f"capnp convert failed: {(r.stderr or r.stdout).decode(errors='replace').strip()[:500]}")
    return r.stdout
