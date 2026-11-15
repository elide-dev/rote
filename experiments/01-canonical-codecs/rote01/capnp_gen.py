"""Generate the Cap'n Proto schema for the pilot subset (the documented mapping, README §Mapping).

The pilot schema JSON is the only source. The Rust driver applies the same rules through
Cap'n Proto reflection, so a rule changed here must change in `capnp-driver/src/mapping.rs`.

Rules:
* bool and integers to 64 bits map to the same Cap'n Proto type; 128-bit integers to a struct
  {lo, hi :UInt64}; float32/64 to Float32/64; float16 and bfloat16 to UInt16 holding the bits;
  string to Text (embedded NULs kept: readers use the list length); uuid to {hi, lo :UInt64} (big-endian halves, so (hi, lo) order = byte order);
  timestamp and utc-instant to {seconds :Int64, nanos :Int32, offsetMs :Int32}; duration to
  {seconds :Int64, nanos :Int32}; array<byte> to Data; arrays and sets to List; maps to a List
  of generated entry structs {key, value}.
* enum members map to enumerants in declaration order (ordinal i = i-th member).
* a union maps to a struct holding an unnamed union of its branches in declaration order.
* message presence: a field whose mapped type is a pointer (Text, Data, List, struct) is absent
  exactly when the pointer is null. Any other field is a group union {absent :Void, value :T}
  with `absent` first, so the all-zero struct is the all-absent message.
"""

import hashlib

PRIM = {
    "bool": "Bool", "byte": "UInt8", "int8": "Int8", "int16": "Int16", "uint16": "UInt16",
    "int32": "Int32", "uint32": "UInt32", "int64": "Int64", "uint64": "UInt64",
    "float32": "Float32", "float64": "Float64", "float16": "UInt16", "bfloat16": "UInt16",
    "string": "Text", "uuid": "RoteUuid", "timestamp": "RoteTimestamp",
    "utc-instant": "RoteTimestamp", "duration": "RoteDuration", "int128": "RoteInt128",
    "uint128": "RoteUInt128",
}
POINTER_PRIMS = {"string", "uuid", "timestamp", "utc-instant", "duration", "int128", "uint128"}

BUILTINS = """\
struct RoteUuid { hi @0 :UInt64; lo @1 :UInt64; }
struct RoteTimestamp { seconds @0 :Int64; nanos @1 :Int32; offsetMs @2 :Int32; }
struct RoteDuration { seconds @0 :Int64; nanos @1 :Int32; }
struct RoteInt128 { lo @0 :UInt64; hi @1 :Int64; }
struct RoteUInt128 { lo @0 :UInt64; hi @1 :UInt64; }
"""


def type_key(t):
    if isinstance(t, str):
        return t
    k = next(iter(t))
    v = t[k]
    if k in ("array", "set"):
        return f"{k}<{type_key(v)}>"
    if k == "fixed":
        return f"fixed<{type_key(v[0])},{v[1]}>"
    if k == "map":
        return f"map<{type_key(v[0])},{type_key(v[1])}>"
    return v


class Generator:
    def __init__(self, schema_doc):
        self.doc = schema_doc
        self.kinds = {}
        for d in schema_doc["definitions"]:
            for kind in ("enum", "struct", "message", "union"):
                if kind in d:
                    self.kinds[d[kind]] = kind
        self.entries = {}  # type_key(map) -> (name, key type, value type)

    def is_pointer(self, t):
        if isinstance(t, str):
            return t in POINTER_PRIMS
        if "ref" in t:
            return self.kinds[t["ref"]] != "enum"
        return True  # lists, data, map entry lists

    def cap(self, t):
        if isinstance(t, str):
            return PRIM[t]
        if "array" in t or "set" in t or "fixed" in t:
            elem = t.get("array") or t.get("set") or t["fixed"][0]
            if elem == "byte" and "array" in t:
                return "Data"
            return f"List({self.cap(elem)})"
        if "map" in t:
            key = type_key(t)
            if key not in self.entries:
                self.entries[key] = (f"MapEntry{len(self.entries)}", t["map"][0], t["map"][1])
            return f"List({self.entries[key][0]})"
        return t["ref"]

    def render(self):
        out = []
        for d in self.doc["definitions"]:
            if "enum" in d:
                members = " ".join(f"{m[0]} @{i};" for i, m in enumerate(d["members"]))
                out.append(f"enum {d['enum']} {{ {members} }}")
            elif "struct" in d:
                fields = " ".join(f"{f[0]} @{i} :{self.cap(f[1])};" for i, f in enumerate(d["fields"]))
                out.append(f"struct {d['struct']} {{ {fields} }}")
            elif "message" in d:
                parts, ordinal = [], 0
                for _tag, name, ft in d["fields"]:
                    if self.is_pointer(ft):
                        parts.append(f"  {name} @{ordinal} :{self.cap(ft)};")
                        ordinal += 1
                    else:
                        parts.append(f"  {name} :union {{ absent @{ordinal} :Void; value @{ordinal + 1} :{self.cap(ft)}; }}")
                        ordinal += 2
                out.append(f"struct {d['message']} {{\n" + "\n".join(parts) + "\n}")
            else:
                branches = " ".join(f"{b[1]} @{i} :{self.cap(b[2])};" for i, b in enumerate(d["branches"]))
                out.append(f"struct {d['union']} {{ union {{ {branches} }} }}")
        # Entries are discovered while rendering; render them until no new ones appear.
        done = set()
        while len(done) < len(self.entries):
            for key, (name, kt, vt) in list(self.entries.items()):
                if key in done:
                    continue
                out.append(f"struct {name} {{ key @0 :{self.cap(kt)}; value @1 :{self.cap(vt)}; }}")
                done.add(key)
        digest = hashlib.sha256(repr(self.doc["definitions"]).encode()).digest()
        file_id = int.from_bytes(digest[:8], "big") | (1 << 63)
        header = f"# Generated from schema {self.doc['schema']} by rote01.capnp_gen. Do not edit.\n@0x{file_id:016x};\n\n"
        return header + BUILTINS + "\n".join(out) + "\n"


def generate(schema_doc):
    return Generator(schema_doc).render()
