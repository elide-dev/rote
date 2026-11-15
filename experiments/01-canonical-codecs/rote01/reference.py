"""Schema-aware abstract normalization and equality (TYPE-8), independent of both codecs.

Input values use the typed JSON value syntax of bebop-fixtures/1 (`{"int": "5"}`, `{"bits":
"7e00"}`, `{"set": [...]}`, `{"record": [...]}` ...). `normalize(schema, type, value)` maps a value
to its abstract canonical value (ASSURE-1) or raises `HostError` when the value has no mapping:

* integers are exact Python ints, range-checked per width (TYPE-2); enums must name a member;
* floats are `("nan",)` for every NaN or the exact bit pattern of the type's width (TYPE-3);
  a binary32 host value offered to a 16-bit type must convert exactly;
* strings are sequences of Unicode scalar values (lone surrogates are refused); no normalization;
* UUIDs are their 16 bytes (all patterns admitted);
* timestamps are (seconds, nanos, offset) with TYPE-4 ranges; `utc-instant` requires offset 0;
* durations must already be canonical (TYPE-6); the separate adapter `normalize_duration` exists;
* sequences keep order and repetition; sets are frozen sets (order and duplicates ignored);
* maps are key -> value functions; distinct host keys that collapse to one key are refused;
* message fields are absent (`None`) or present; struct fields are always present.

Leaf-local dictionaries (ENC-11) are dereferenced: the dictionary set is read in the order the
value lists it (for decoded values that is wire order) and every index column is replaced by
the strings it names. Unreferenced entries, duplicates and out-of-range indexes are refused.

Nothing here calls or imports a codec under test.
"""

import struct
import uuid as uuidlib

INT_RANGES = {
    "byte": (0, 2**8 - 1), "int8": (-2**7, 2**7 - 1), "int16": (-2**15, 2**15 - 1),
    "uint16": (0, 2**16 - 1), "int32": (-2**31, 2**31 - 1), "uint32": (0, 2**32 - 1),
    "int64": (-2**63, 2**63 - 1), "uint64": (0, 2**64 - 1),
    "int128": (-2**127, 2**127 - 1), "uint128": (0, 2**128 - 1),
}
FLOAT_WIDTH = {"float16": 16, "bfloat16": 16, "float32": 32, "float64": 64}
NANOS = 10**9
DAY_MS = 86_400_000
NAN = ("nan",)


class HostError(ValueError):
    """A value outside the abstract domain, or a host form without a defined mapping."""


class DictionaryError(HostError):
    """A leaf-local dictionary invariant (ENC-11) fails: a schema-level rule above the codec."""


class Schema:
    def __init__(self, doc):
        self.doc = doc
        self.defs = {}
        for d in doc["definitions"]:
            for kind in ("enum", "struct", "message", "union"):
                if kind in d:
                    self.defs[d[kind]] = (kind, d)
        self.dictionaries = {}
        for spec in doc.get("dictionaries", []):
            self.dictionaries[spec["message"]] = spec

    def field_type(self, message, name):
        _, d = self.defs[message]
        for f in d["fields"]:
            if f[-2] == name:
                return f[-1]
        raise KeyError(name)


# ----------------------------------------------------------------- float helpers

def _is_nan(width, bits, kind):
    if kind == "float16":
        return (bits & 0x7C00) == 0x7C00 and (bits & 0x03FF) != 0
    if kind == "bfloat16":
        return (bits & 0x7F80) == 0x7F80 and (bits & 0x007F) != 0
    if width == 32:
        return (bits & 0x7F800000) == 0x7F800000 and (bits & 0x007FFFFF) != 0
    return (bits & 0x7FF0000000000000) == 0x7FF0000000000000 and (bits & 0x000FFFFFFFFFFFFF) != 0


def _f32_to_f16_exact(bits32):
    """Exact binary32 -> binary16 bits, or None if not exactly representable."""
    f = struct.unpack("<f", struct.pack("<I", bits32))[0]
    try:
        packed = struct.pack("<e", f)
    except OverflowError:
        return None
    h = struct.unpack("<H", packed)[0]
    back = struct.unpack("<I", struct.pack("<f", struct.unpack("<e", packed)[0]))[0]
    return h if back == bits32 else None


def float_value(kind, v):
    width = FLOAT_WIDTH[kind]
    if "bits32" in v:
        if width != 16:
            raise HostError("bits32 is a host form for 16-bit floats only")
        b32 = int(v["bits32"], 16)
        if _is_nan(32, b32, "float32"):
            return NAN
        if kind == "bfloat16":
            if b32 & 0xFFFF:
                raise HostError("binary32 value not exactly representable as bfloat16")
            return ("bits", b32 >> 16)
        h = _f32_to_f16_exact(b32)
        if h is None:
            raise HostError("binary32 value not exactly representable as float16")
        return ("bits", h)
    text = v["bits"]
    if len(text) != width // 4:
        raise HostError(f"{kind} bits must be {width // 4} hex digits")
    bits = int(text, 16)
    return NAN if _is_nan(width, bits, kind) else ("bits", bits)


# ----------------------------------------------------------------- normalization

def _int(kind, v):
    if "int" not in v:
        raise HostError(f"expected an integer for {kind}")
    n = int(v["int"])
    lo, hi = INT_RANGES[kind]
    if not lo <= n <= hi:
        raise HostError(f"{n} outside {kind}")
    return n


def _string(v):
    if "string" not in v:
        raise HostError("expected a string")
    s = v["string"]
    for ch in s:
        if 0xD800 <= ord(ch) <= 0xDFFF:
            raise HostError("unpaired surrogate")
    return s


def _uuid(v):
    return uuidlib.UUID(v["uuid"]).bytes


def _timestamp(v, utc):
    s, n, o = (int(x) for x in v["timestamp"])
    if not INT_RANGES["int64"][0] <= s <= INT_RANGES["int64"][1]:
        raise HostError("timestamp seconds outside int64")
    if not 0 <= n < NANOS:
        raise HostError("timestamp nanoseconds outside [0, 1e9)")
    if not -DAY_MS <= o <= DAY_MS:
        raise HostError("timestamp offset outside one day")
    if utc and o != 0:
        raise HostError("utc-instant with nonzero offset")
    return ("ts", s, n, o)


def _duration(v):
    s, n = (int(x) for x in v["duration"])
    if not INT_RANGES["int64"][0] <= s <= INT_RANGES["int64"][1]:
        raise HostError("duration seconds outside int64")
    if not -NANOS < n < NANOS or (s > 0 and n < 0) or (s < 0 and n > 0):
        raise HostError("non-canonical duration")
    return ("dur", s, n)


def normalize_duration(seconds, nanos):
    """The optional host adapter of TYPE-6: exact total, truncated toward zero."""
    total = seconds * NANOS + nanos
    s = abs(total) // NANOS * (1 if total >= 0 else -1)
    n = total - s * NANOS
    return _duration({"duration": [str(s), str(n)]})


def normalize(schema, t, v):
    if v is None:
        raise HostError("missing value")
    if isinstance(t, str):
        if t == "bool":
            if "bool" not in v or not isinstance(v["bool"], bool):
                raise HostError("expected a boolean")
            return v["bool"]
        if t in INT_RANGES:
            return _int(t, v)
        if t in FLOAT_WIDTH:
            return ("f", t, float_value(t, v))
        if t == "string":
            return _string(v)
        if t == "uuid":
            return ("uuid", _uuid(v))
        if t == "timestamp":
            return _timestamp(v, False)
        if t == "utc-instant":
            return _timestamp(v, True)
        if t == "duration":
            return _duration(v)
        raise HostError(f"unsupported type {t}")
    if "array" in t or "set" in t or "fixed" in t:
        elem = t.get("array") or t.get("set") or t["fixed"][0]
        if elem == "byte" and "bytes" in v:
            items = list(bytes.fromhex(v["bytes"]))
        else:
            if "seq" in v:
                raw = v["seq"]
            elif "set" in v:
                raw = v["set"]
            elif "bytes" in v:
                raise HostError("bytes form for a non-byte array")
            else:
                raise HostError("expected a sequence or set")
            items = [normalize(schema, elem, x) for x in raw]
        if "fixed" in t and len(items) != t["fixed"][1]:
            raise HostError("fixed array length")
        if "set" in t:
            return ("set", frozenset(items))
        return ("seq", tuple(items))
    if "map" in t:
        kt, vt = t["map"]
        out = {}
        for k, val in v["map"]:
            key = normalize(schema, kt, k)
            if key in out:
                raise HostError("map keys collapse to one canonical key")
            out[key] = normalize(schema, vt, val)
        return ("map", frozenset(out.items()))
    name = t["ref"]
    kind, d = schema.defs[name]
    if kind == "enum":
        n = _int(d["base"], v)
        if n not in {int(m[1]) for m in d["members"]}:
            raise HostError(f"{n} is not a member of {name}")
        return ("enum", name, n)
    if kind == "struct":
        rec = v.get("record")
        if rec is None or len(rec) != len(d["fields"]):
            raise HostError(f"{name}: wrong field count")
        return ("struct", name, tuple(normalize(schema, f[1], x) for f, x in zip(d["fields"], rec)))
    if kind == "message":
        rec = v.get("record")
        if rec is None or len(rec) != len(d["fields"]):
            raise HostError(f"{name}: wrong field count")
        fields = [None if x is None else normalize(schema, f[2], x) for f, x in zip(d["fields"], rec)]
        if name in schema.dictionaries:
            fields = _dereference(schema.dictionaries[name], d, rec, fields)
        return ("msg", name, tuple(fields))
    # union
    d_val, inner = v["union"]
    for disc, _bname, bt in d["branches"]:
        if disc == d_val:
            return ("union", name, disc, normalize(schema, bt, inner))
    raise HostError(f"{name}: unknown discriminator {d_val}")


def _dereference(spec, d, rec, fields):
    names = [f[1] for f in d["fields"]]
    di = names.index(spec["dictionary"])
    cols = [names.index(c) for c in spec["columns"]]
    if rec[di] is None:
        if any(rec[c] is not None for c in cols):
            raise DictionaryError("dictionary columns without a dictionary")
        return fields
    listed = [_string(x) for x in rec[di]["set"]]
    if len(set(listed)) != len(listed):
        raise DictionaryError("duplicate dictionary entry")
    used = set()
    for c in cols:
        if rec[c] is None:
            continue
        strings = []
        for idx in fields[c][1]:
            if not 0 <= idx < len(listed):
                raise DictionaryError("dictionary index out of range")
            used.add(idx)
            strings.append(listed[idx])
        fields[c] = ("deref", tuple(strings))
    if len(used) != len(listed):
        raise DictionaryError("unreferenced dictionary entry (ENC-11)")
    return fields


def equal(schema, t, a, b):
    return normalize(schema, t, a) == normalize(schema, t, b)


# ----------------------------------------------------------------- canonical orders

def bebop_string_key(s):
    """Encoded-byte order of a Bebop string: u32 LE length, UTF-8, NUL (ENC-2)."""
    b = s.encode("utf-8")
    return struct.pack("<I", len(b)) + b + b"\0"


def utf8_key(s):
    """The Cap'n Proto mapping's logical order for strings: UTF-8 bytes."""
    return s.encode("utf-8")
