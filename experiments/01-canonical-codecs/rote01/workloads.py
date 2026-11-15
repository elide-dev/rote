"""Logical pilot values: random (differential fuzzing), synthetic workloads, and experiment-00 facts.

Values are typed JSON (bebop-fixtures/1 syntax) except for one logical form: a reference leaf is
written `{"leaf": {"file": [str], "line": [int], "col": [int], "len": [int], "target": [str]}}`.
`materialize(..., order)` turns it into a RefLeaf record whose dictionary set is listed in the
codec's canonical order (`order` is a key function) and whose index columns point into it. That
is the producer-side adapter ENC-11 implies: indexes name positions in the canonical set order,
which differs between strict Bebop (encoded bytes, length prefix first) and the Cap'n Proto
mapping (UTF-8 bytes).
"""

import glob
import hashlib
import json
import os
import random
import struct
import uuid as uuidlib
from compression import zstd

from .reference import INT_RANGES

I = lambda n: {"int": str(n)}
S = lambda s: {"string": s}
REC = lambda *v: {"record": list(v)}


def materialize(value, order):
    if isinstance(value, list):
        return [materialize(x, order) for x in value]
    if not isinstance(value, dict):
        return value
    if "leaf" in value:
        leaf = value["leaf"]
        used = sorted(set(leaf["file"]) | set(leaf["target"]), key=order)
        index = {s: i for i, s in enumerate(used)}
        u32 = lambda xs: {"seq": [I(x) for x in xs]}
        return REC({"set": [S(s) for s in used]}, u32(index[f] for f in leaf["file"]), u32(leaf["line"]),
                   u32(leaf["col"]), u32(leaf["len"]), u32(index[t] for t in leaf["target"]))
    return {k: materialize(v, order) for k, v in value.items()}


# ----------------------------------------------------------------- random values

EDGE_STRINGS = ["", "a", "aa", "b", "\u0000", "a\u0000b", "é", "ÿ", "\U0001F600", "z" * 300,
                " ", "line\nbreak", "\"quote\"", "back\\slash"]
F64_EDGES = [0x0000000000000000, 0x8000000000000000, 0x7FF0000000000000, 0xFFF0000000000000,
             0x0000000000000001, 0x800FFFFFFFFFFFFF, 0x3FF0000000000000, 0x7FEFFFFFFFFFFFFF,
             0x7FF8000000000000, 0x7FF0000000000001, 0xFFF8000000000000, 0x7FFFFFFFFFFFFFFF]
F32_EDGES = [0x00000000, 0x80000000, 0x7F800000, 0xFF800000, 0x00000001, 0x3F800000, 0x7FC00000,
             0x7F800001, 0xFFC00000]
F16_EDGES = [0x0000, 0x8000, 0x7C00, 0xFC00, 0x0001, 0x03FF, 0x3C00, 0x7E00, 0x7C01, 0xFE00, 0x7FFF]
BF16_EDGES = [0x0000, 0x8000, 0x7F80, 0xFF80, 0x0001, 0x3F80, 0x7FC0, 0x7F81, 0xFFC0]


class Random:
    """Random typed values for a schema, biased to boundaries, nesting and presence."""

    def __init__(self, schema, seed, max_items=6, depth=4):
        self.s = schema
        self.r = random.Random(seed)
        self.max_items = max_items
        self.depth = depth

    def string(self):
        r = self.r
        if r.random() < 0.5:
            return r.choice(EDGE_STRINGS)
        return "".join(chr(r.choice([r.randrange(0x20, 0x7F), r.randrange(0xA0, 0xD7FF), r.randrange(0x10000, 0x10FFFF)]))
                       for _ in range(r.randrange(0, 12)))

    def bits(self, edges, width):
        r = self.r
        return r.choice(edges) if r.random() < 0.6 else r.getrandbits(width)

    def value(self, t, depth=0):
        r = self.r
        if isinstance(t, str):
            if t == "bool":
                return {"bool": r.random() < 0.5}
            if t in INT_RANGES:
                lo, hi = INT_RANGES[t]
                return I(r.choice([lo, hi, 0, 1, -1 if lo < 0 else 2, r.randint(lo, hi)]))
            if t == "float64":
                return {"bits": f"{self.bits(F64_EDGES, 64):016x}"}
            if t == "float32":
                return {"bits": f"{self.bits(F32_EDGES, 32):08x}"}
            if t == "float16":
                return {"bits": f"{self.bits(F16_EDGES, 16):04x}"}
            if t == "bfloat16":
                return {"bits": f"{self.bits(BF16_EDGES, 16):04x}"}
            if t == "string":
                return S(self.string())
            if t == "uuid":
                b = r.choice([bytes(16), b"\xff" * 16, bytes(range(16)), r.randbytes(16)])
                return {"uuid": str(uuidlib.UUID(bytes=b))}
            if t in ("timestamp", "utc-instant"):
                s = r.choice([-2**63, 2**63 - 1, 0, -1, r.randint(-2**40, 2**40)])
                n = r.choice([0, 999_999_999, r.randrange(10**9)])
                o = 0 if t == "utc-instant" else r.choice([0, 86_400_000, -86_400_000, 3_600_000, r.randint(-86_400_000, 86_400_000)])
                return {"timestamp": [str(s), str(n), str(o)]}
            if t == "duration":
                s = r.choice([-2**63, 2**63 - 1, 0, 1, -1, r.randint(-2**40, 2**40)])
                if s > 0:
                    n = r.choice([0, 999_999_999, r.randrange(10**9)])
                elif s < 0:
                    n = -r.choice([0, 999_999_999, r.randrange(10**9)])
                else:
                    n = r.choice([0, 5, -5, 999_999_999, -999_999_999])
                return {"duration": [str(s), str(n)]}
            raise ValueError(t)
        deep = depth >= self.depth
        if "array" in t or "set" in t:
            elem = t.get("array") or t.get("set")
            n = 0 if deep else r.randrange(0, self.max_items + 1)
            if elem == "byte" and "array" in t:
                return {"bytes": r.randbytes(n).hex()}  # the fixture format's form for byte arrays
            items = [self.value(elem, depth + 1) for _ in range(n)]
            if "set" in t and items and r.random() < 0.5:
                items.append(r.choice(items))  # a host duplicate, removed by normalization
                r.shuffle(items)
            return {"set" if "set" in t else "seq": items}
        if "map" in t:
            kt, vt = t["map"]
            n = 0 if deep else r.randrange(0, self.max_items + 1)
            keys, seen = [], set()
            for _ in range(n * 3):
                k = self.value(kt, depth + 1)
                key = json.dumps(k, sort_keys=True)
                if key not in seen:
                    seen.add(key)
                    keys.append(k)
                if len(keys) == n:
                    break
            return {"map": [[k, self.value(vt, depth + 1)] for k in keys]}
        kind, d = self.s.defs[t["ref"]]
        if kind == "enum":
            return I(r.choice(d["members"])[1])
        if kind == "struct":
            return REC(*(self.value(f[1], depth + 1) for f in d["fields"]))
        if kind == "message":
            if t["ref"] == "RefLeaf":
                return self.leaf(r.randrange(0, 8))
            p = 0.15 if r.random() < 0.3 else 0.7  # some values sparse, some dense
            return REC(*(self.value(f[2], depth + 1) if (r.random() < p and not deep) else None for f in d["fields"]))
        disc, _name, bt = r.choice(d["branches"])
        return {"union": [disc, self.value(bt, depth + 1)]}

    def leaf(self, rows):
        r = self.r
        pool = [self.string() for _ in range(4)]
        return {"leaf": {"file": [r.choice(pool) for _ in range(rows)], "line": [r.choice([0, 1, 2**32 - 1, r.randrange(2**32)]) for _ in range(rows)],
                         "col": [r.randrange(200) for _ in range(rows)], "len": [r.randrange(40) for _ in range(rows)],
                         "target": [r.choice(pool) for _ in range(rows)]}}


# ----------------------------------------------------------------- synthetic workloads

def _header(seed):
    r = random.Random(seed)
    return REC(S("rote-facts/1"), {"uuid": str(uuidlib.UUID(bytes=r.randbytes(16)))},
               {"timestamp": ["1794787200", "0", "0"]}, {"timestamp": ["1794787200", "123000000", "3600000"]},
               {"duration": ["86400", "0"]}, S("experiment-01"), {"bytes": r.randbytes(32).hex()},
               {"set": [S("declarations"), S("exports"), S("references")]})


def _decl(r, path, docs_len=None, sparse=False):
    if sparse:
        return REC(S(path), None, None, None, None, None, None, None, None)
    docs = "".join(r.choice("abcdefghij klmnop\n") for _ in range(docs_len if docs_len is not None else r.randrange(0, 200)))
    return REC(S(path), I(r.choice([1, 2, 5, 6, 8])), S(docs), {"seq": [S("#[inline]")] * r.randrange(0, 3)}, None,
               {"map": [[S(f"link{i}"), S(f"crate::target{i}")] for i in range(r.randrange(0, 3))]},
               S('{"function":{"inputs":[],"output":null}}'), S("src/lib.rs"),
               REC(I(r.randrange(1, 5000)), I(r.randrange(1, 100)), I(r.randrange(1, 5000)), I(r.randrange(1, 100))))


def _leaf(r, rows, files=500, targets=2000):
    fpool = [f"src/module_{i}/file_{i}.rs" for i in range(files)]
    tpool = [f"{r.getrandbits(64):016x}|crate/path/struct.Item{i}.html" for i in range(targets)]
    file = sorted(r.choice(fpool) for _ in range(rows))
    return {"leaf": {"file": file, "line": [r.randrange(1, 20000) for _ in range(rows)],
                     "col": [r.randrange(1, 120) for _ in range(rows)], "len": [r.randrange(1, 40) for _ in range(rows)],
                     "target": [r.choice(tpool) for _ in range(rows)]}}


def _probe(**fields):
    names = ["i8", "u8", "i16", "u16", "i32", "u32", "i64", "u64", "f32", "f64", "h16", "b16", "flag", "id", "at",
             "instant", "span", "kind", "nested", "tagged", "choice", "stamps", "floats", "halfs", "times", "voids",
             "voidSet", "wide", "counts", "text", "blob", "uuids", "spans"]
    return REC(*(fields.get(n) for n in names))


def synthetic(seed):
    """Named workload groups of (name, root, logical value, query)."""
    r = random.Random(seed)
    out = {}
    out["tiny-header"] = [(f"header-{i}", "Header", _header(seed + i), None) for i in range(20)]
    out["tiny-sparse-decl"] = [(f"sparse-{i}", "Declaration", _decl(r, f"crate::item{i}", sparse=True), None) for i in range(20)]
    out["dense-decl"] = [(f"dense-{i}", "Declaration", _decl(r, f"crate::module::item{i}"), None) for i in range(20)]
    out["long-strings"] = [(f"docs-{n}", "Declaration", _decl(r, "crate::documented", docs_len=n), None)
                           for n in (64 * 1024, 1024 * 1024)]
    leaves = []
    for rows in (1_000, 100_000):
        leaves.append((f"leaf-{rows}", "RefLeaf", _leaf(r, rows), {"kind": "line-sum"}))
    out["large-leaf"] = leaves
    floats = [f"{r.getrandbits(64) & 0x3FFFFFFFFFFFFFFF:016x}" for _ in range(100_000)]
    out["float-column"] = [("floats-100000", "Probe", _probe(floats={"seq": [{"bits": b} for b in floats]}), {"kind": "float-sum"})]
    nested = _probe(
        nested={"seq": [{"set": [I(r.randint(-2**31, 2**31 - 1)) for _ in range(10)]} for _ in range(1000)]},
        tagged={"map": [[{"uuid": str(uuidlib.UUID(bytes=r.randbytes(16)))}, {"set": [S(f"tag{j}") for j in range(r.randrange(1, 6))]}]
                        for _ in range(200)]},
        stamps={"seq": [REC({"timestamp": [str(r.randint(0, 2**33)), str(r.randrange(10**9)), "0"]}, I(i)) for i in range(500)]},
        counts={"map": [[I(k), I(r.randint(-2**63, 2**63 - 1))] for k in r.sample(range(-10**6, 10**6), 500)]})
    out["nested"] = [("nested-probe", "Probe", nested, None)]
    extremes = _probe(i8=I(-128), u8=I(255), i16=I(-32768), u16=I(65535), i32=I(-2**31), u32=I(2**32 - 1),
                      i64=I(-2**63), u64=I(2**64 - 1), f32={"bits": "80000000"}, f64={"bits": "7ff8000000000000"},
                      h16={"bits": "0001"}, b16={"bits": "ff80"}, flag={"bool": True},
                      id={"uuid": "ffffffff-ffff-ffff-ffff-ffffffffffff"}, at={"timestamp": [str(-2**63), "999999999", "-86400000"]},
                      instant={"timestamp": [str(2**63 - 1), "0", "0"]}, span={"duration": [str(-2**63), "-999999999"]},
                      kind=I(20), wide=REC(I(-2**127), I(2**128 - 1)), text=S("a\u0000b\U0001F600"), blob={"bytes": "00ff"},
                      voids={"seq": [REC()] * 5}, voidSet={"set": [REC(), REC()]})
    out["extremes"] = [("extremes-probe", "Probe", extremes, None)]
    return out


# ----------------------------------------------------------------- experiment-00 facts

KIND = {"module": 1, "struct": 2, "enum": 3, "trait": 4, "function": 5, "constant": 6, "static": 7,
        "type_alias": 8, "macro": 9, "assoc_const": 10, "assoc_type": 11, "struct_field": 12, "union": 13,
        "variant": 14, "trait_alias": 15, "primitive": 16, "proc_attribute": 17, "proc_derive": 18,
        "extern_crate": 19, "use": 20}


def canonical_json(x):
    return json.dumps(x, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def facts_files(root, stride, limit):
    files = sorted(glob.glob(os.path.join(root, "*", "*", "*.json.zst")))
    return files[::stride][:limit], len(files)


def fact_unit(path, root):
    """One experiment-00 facts file as a logical Unit value, plus mapping notes."""
    rel = os.path.relpath(path, root)
    facts = json.loads(zstd.decompress(open(path, "rb").read()))
    digest = hashlib.sha256(rel.encode()).digest()
    key = os.path.basename(path).split(".")[0]
    header = REC(S("rote-facts/00"), {"uuid": str(uuidlib.UUID(bytes=digest[:16]))},
                 {"timestamp": ["1794787200", "0", "0"]}, {"timestamp": ["1794787200", "0", "3600000"]},
                 {"duration": ["86400", "0"]}, S("experiment-00"),
                 {"bytes": key if len(key) == 64 else digest.hex()},
                 {"set": [S("declarations"), S("exports"), S("references")]})
    unmapped = 0
    decls = []
    for _k, d in sorted(facts["declarations"].items()):
        kind = KIND.get(d["kind"])
        if kind is None:
            unmapped += 1
            continue
        span = d.get("span") or {}
        begin, end = span.get("begin") or [0, 0], span.get("end") or [0, 0]
        decls.append(REC(
            S(d["path"]), I(kind), None if d.get("docs") is None else S(d["docs"]),
            {"seq": [S(a if isinstance(a, str) else canonical_json(a)) for a in d.get("attrs") or []]},
            None if d.get("deprecation") is None else S(canonical_json(d["deprecation"])),
            {"map": [[S(k), S(v if isinstance(v, str) else canonical_json(v))] for k, v in sorted((d.get("links") or {}).items())]},
            None if d.get("signature") is None else S(canonical_json(d["signature"])),
            None if not span else S(span.get("file", "")),
            None if not span else REC(I(begin[0]), I(begin[1]), I(end[0]), I(end[1]))))
    refs = facts["references"]
    leaf = {"leaf": {"file": [x["file"] for x in refs], "line": [x["line"] for x in refs], "col": [x["col"] for x in refs],
                     "len": [x["len"] for x in refs], "target": [x["target"] for x in refs]}}
    exports = {"map": [[S(k), S(v.get("target") if isinstance(v, dict) and isinstance(v.get("target"), str) else canonical_json(v))]
                       for k, v in sorted(facts["exports"].items())]}
    unresolved = {"set": [S(x if isinstance(x, str) else canonical_json(x)) for x in facts.get("unresolved_exports") or []]}
    value = REC(header, {"seq": decls}, exports, leaf if refs else None, unresolved)
    query = None
    if decls:
        query = {"kind": "decl-docs", "path": decls[len(decls) // 2]["record"][0]["string"]}
    return rel, value, query, {"unmapped_kinds": unmapped}


# ----------------------------------------------------------------- expected query answers

def expected_answer(root, value, query):
    """Query answers computed from the logical value (independent of both codecs)."""
    if query is None:
        return None
    kind = query["kind"]
    if root == "RefLeaf":
        return str(sum(value["leaf"]["line"]))
    rec = value["record"]
    if kind == "line-sum":
        leaf = rec[3]
        if leaf is None:
            return "-1"
        return str(sum(leaf["leaf"]["line"]))
    if kind == "decl-docs":
        for d in rec[1]["seq"]:
            if d["record"][0]["string"] == query["path"]:
                docs = d["record"][2]
                return str(-1 if docs is None else len(docs["string"].encode("utf-8")))
        return "-2"
    if kind == "float-sum":
        total = 0
        for b in rec[22]["seq"]:
            bits = int(b["bits"], 16)
            if (bits & 0x7FF0000000000000) == 0x7FF0000000000000 and bits & 0x000FFFFFFFFFFFFF:
                bits = 0x7FF8000000000000
            total += bits >> 32
        return str(total)
    raise ValueError(kind)
