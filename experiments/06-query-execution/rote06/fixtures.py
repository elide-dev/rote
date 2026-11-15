"""Write build/fixtures/fixtures.json for the engine's `check`.

Valid cases carry leaves encoded by rote06.leaf and expected answers from the
logical oracle (rows, not bytes). Invalid cases are forged here, each with the
rule it breaks and the expected outcome class (`malformed` or `limit`). The
engine adds every truncation of every valid leaf, random leaves and byte
mutations of its own, and checks all variants at every start offset 0..63.
No 00 facts are needed.
"""

import json
import random

from . import leaf, paths
from .leaf import u8, u16, u32, string, u32_array


def ref_case(name, units, queries):
    """units: [(crate, [rows per leaf])]; queries: [target]."""
    out_units = []
    for crate, leaves in units:
        out_units.append({"crate": crate, "root": "RefLeaf",
                          "leaves": [leaf.encode_ref_leaf(leaf.ref_rows_sorted(r)).hex()
                                     for r in leaves]})
    out_q = []
    for t in queries:
        exp = leaf.answer_references(t, [(c, [x for r in ls for x in r]) for c, ls in units])
        out_q.append({"op": "references", "q": t, "expected_count": len(exp),
                      "expected_digest": leaf.answer_digest(exp)})
    return {"name": name, "units": out_units, "queries": out_q}


def export_case(name, units, queries):
    out_units = []
    for crate, leaves in units:
        out_units.append({"crate": crate, "root": "ExportLeaf",
                          "leaves": [leaf.encode_export_leaf(leaf.export_rows_sorted(r)).hex()
                                     for r in leaves]})
    out_q = []
    for p in queries:
        exp = leaf.answer_prefix(p, [(c, [x for r in ls for x in r]) for c, ls in units])
        out_q.append({"op": "prefix", "q": p, "expected_count": len(exp),
                      "expected_digest": leaf.answer_digest(exp)})
    return {"name": name, "units": out_units, "queries": out_q}


def pattern_rows(n, pattern):
    rows = []
    for i in range(n):
        hit = {"all": True, "none": False, "first": i == 0, "last": i == n - 1,
               "every3": i % 3 == 0, "tail15": i % 16 == 15}[pattern]
        rows.append((f"f{i % 5}.rs", i, i * 3, i % 9 + 1, "T" if hit else f"o{i % 4}"))
    return rows


def valid_cases():
    cases = []
    hand = [("a.rs", 1, 2, 3, "T"), ("a.rs", 4, 5, 6, "U"), ("b.rs", 7, 8, 9, "T")]
    # "a.rs" is in the dictionary but never a target: a dictionary hit with no rows.
    cases.append(ref_case("hand-3", [("c", [hand])], ["T", "U", "a.rs", "missing", ""]))
    cases.append(ref_case("empty-leaf", [("c", [[]])], ["T", ""]))
    cases.append(ref_case("single-row", [("c", [[("a.rs", 0, 0, 0, "T")]])], ["T", "a.rs"]))
    for n in (1, 2, 3, 4, 5, 7, 8, 9, 15, 16, 17, 31, 32, 33, 63, 64, 65, 127, 128, 129, 1000):
        for pat in ("all", "none", "first", "last", "every3", "tail15"):
            cases.append(ref_case(f"n{n}-{pat}", [("c", [pattern_rows(n, pat)])], ["T", "o1"]))
    big = 0xFFFFFFFF
    maxw = [("a.rs", big, big, big, "T"), ("a.rs", 0x80000000, 0x7FFFFFFF, 0, "T"),
            ("a.rs", 0, 0, big, "U")] + [(f"f{i}.rs", i, i, i, "T" if i % 7 == 0 else "V")
                                         for i in range(300)]
    cases.append(ref_case("max-widths-300-dict", [("c", [maxw])], ["T", "U", "V", "f299.rs"]))
    odd = ["x", "y" * 256, "é", "a\0b", "\U0001F600", "y" * 255, "y" * 257, "ab", "a"]
    rows = [(f"{s}.rs", i, 0, 1, s) for i, s in enumerate(odd)]
    cases.append(ref_case("string-order-quirks", [("c", [rows])], odd + ["a\0", "missing"]))
    # Dictionary id collision: id 0 means "X" in one leaf and "Y" in the other.
    cases.append(ref_case("dict-id-collision",
                          [("c1", [[("a", 1, 1, 1, "X")]]), ("c2", [[("a", 2, 2, 2, "Y")]])],
                          ["X", "Y", "a"]))
    cases.append(ref_case("multi-leaf-unit",
                          [("c", [pattern_rows(40, "every3"), pattern_rows(33, "last"), []])],
                          ["T", "o2"]))
    ex = [("c::ab", "function"), ("c::abc", "struct"), ("c::m::abd", "function"),
          ("c::ab" + "z" * 300, "macro"), ("c::b", "function"), ("c::αβ", "enum"),
          ("c::m", "module"), ("c::m::function", "function"), ("c::Ab", "trait")]
    cases.append(export_case("export-prefix-order", [("c", [ex])],
                             ["ab", "a", "abc", "", "α", "zz", "b", "func", "m", "A", "abz"]))
    cases.append(export_case("export-empty", [("c", [[]])], ["a", ""]))
    for n in (1, 3, 4, 5, 15, 16, 17, 65, 1000):
        rows = [(f"k::m{i % 3}::n{i}", "function" if i % 2 else "struct") for i in range(n)]
        cases.append(export_case(f"export-n{n}", [("k", [rows])],
                                 ["n", "n1", "n2", "n99", "n999", "x", "m"]))
    cases.append(export_case("export-collision",
                             [("c1", [[("c1::aa", "function")]]), ("c2", [[("c2::bb", "struct")]])],
                             ["aa", "bb", "c1"]))
    cases.extend(random_cases())
    return cases


def random_cases(seed=20261115, count=120):
    """Seeded random leaves: sizes 0..300, small alphabets so values repeat."""
    rng = random.Random(seed)
    alphabet = ["a", "b", "ab", "é", "a\0", "zz", "ü" * 3, "x" * 260, "T"]
    out = []
    for i in range(count):
        n = rng.choice([0, 1, rng.randrange(2, 40), rng.randrange(40, 301)])
        if i % 2 == 0:
            leaves = []
            for _ in range(rng.choice([1, 1, 2, 3])):
                leaves.append([(rng.choice(alphabet) + ".rs", rng.randrange(0, 1 << 32),
                                rng.randrange(0, 1 << 32), rng.randrange(0, 4),
                                rng.choice(alphabet)) for _ in range(n)])
            out.append(ref_case(f"random-ref-{i}", [("r", leaves)], alphabet[:5] + ["q"]))
        else:
            rows = sorted({(f"r::{rng.choice(alphabet)}::{rng.choice(alphabet)}{j}",
                            rng.choice(["function", "struct", "a"])) for j in range(n)})
            out.append(export_case(f"random-export-{i}", [("r", [rows])],
                                   ["a", "ab", "é", "x", "", "T", "zz1"]))
    return out


# ---------------------------------------------------------------- forged

def raw_message(fields, code=None, kind=None, directory=None, boundaries=None, length_delta=0,
                extra=b""):
    """Message builder with overridable canonical choices (for forging only)."""
    payload = b"".join(b for _, b in fields)
    canon = 0 if len(payload) <= 0xFF else 1 if len(payload) <= 0xFFFF else 2
    code = canon if code is None else code
    starts, at = [], 0
    for _, b in fields:
        starts.append(at)
        at += len(b)
    if boundaries is None:
        width = (u8, u16, u32)[code]
        boundaries = b"".join(width(s) for s in starts[1:])
    bnd = boundaries
    if directory is None:
        mask = 0
        for t, _ in fields:
            mask |= 1 << (t - 1)
        directory = u8(mask) if fields else b""
    if kind is None:
        kind = 4 if fields else 0
    content = payload + bnd + directory + u8(kind << 2 | code) + extra
    return u32(len(content) + length_delta) + content


def dict_raw(entries):
    return u32(len(entries)) + b"".join(entries)


def ref_fields(d, file, line, col, ln, target):
    return [(1, d), (2, u32_array(file)), (3, u32_array(line)), (4, u32_array(col)),
            (5, u32_array(ln)), (6, u32_array(target))]


def invalid_cases():
    good_d = dict_raw([string("a"), string("b")])  # ids: a=0, b=1
    ok = ref_fields(good_d, [0], [1], [1], [1], [1])
    bad = []

    def add(name, data, expect="malformed", root="RefLeaf"):
        bad.append({"name": name, "root": root, "hex": data.hex(), "expect": expect})

    add("control-valid", raw_message(ok), expect="valid")
    add("empty-object", b"")
    add("trailing-byte", raw_message(ok) + b"\0")
    add("length-prefix-short", raw_message(ok, length_delta=-1))
    add("byte-inside-region", raw_message(ok, extra=b"\0"))
    add("dict-unsorted", raw_message(ref_fields(dict_raw([string("b"), string("a")]),
                                                [1], [1], [1], [1], [0])))
    add("dict-duplicate", raw_message(ref_fields(dict_raw([string("a"), string("a")]),
                                                 [0], [1], [1], [1], [1])))
    add("dict-unused-entry", raw_message(ref_fields(dict_raw([string("a"), string("b"),
                                                              string("c")]),
                                                    [0], [1], [1], [1], [1])))
    add("index-out-of-range", raw_message(ref_fields(good_d, [0], [1], [1], [1], [2])))
    add("index-high-bit", raw_message(ref_fields(good_d, [0], [1], [1], [1], [0x80000001])))
    add("column-count-mismatch", raw_message(ref_fields(good_d, [0, 1], [1, 1], [1], [1, 1],
                                                        [1, 0])))
    add("bad-utf8", raw_message(ref_fields(dict_raw([u32(1) + b"\xff\0", string("b")]),
                                           [0], [1], [1], [1], [1])))
    add("surrogate-utf8", raw_message(ref_fields(dict_raw([u32(3) + b"\xed\xa0\x80\0",
                                                           string("b")]),
                                                 [0], [1], [1], [1], [1])))
    add("nonzero-terminator", raw_message(ref_fields(dict_raw([u32(1) + b"a\x01",
                                                               string("b")]),
                                                     [0], [1], [1], [1], [1])))
    add("dict-count-over-limit", raw_message(ref_fields(u32(0xFFFFFFFF), [], [], [], [], [])),
        expect="limit")
    add("column-count-over-limit",
        raw_message([(1, good_d), (2, u32(0x00200000)), (3, u32_array([])),
                     (4, u32_array([])), (5, u32_array([])), (6, u32_array([]))]),
        expect="limit")
    add("column-count-exceeds-bytes",
        raw_message([(1, good_d), (2, u32(5) + u32(0)), (3, u32_array([1])),
                     (4, u32_array([1])), (5, u32_array([1])), (6, u32_array([1]))]))
    add("string-length-overflow", raw_message(ref_fields(dict_raw([u32(0xFFFFFFF0) + b"a\0",
                                                                   string("b")]),
                                                         [0], [1], [1], [1], [1])))
    add("nonminimal-boundary-width", raw_message(ok, code=1))
    add("boundary-code-3", raw_message(ok, code=3, boundaries=b""))
    add("missing-column", raw_message(ok[:5]))
    add("unknown-tag-7", raw_message(ok + [(7, u32_array([]))]))
    add("tag-list-directory", raw_message(ok, kind=1, directory=b"\x01"))
    add("wide-mask-directory", raw_message(ok, kind=5, directory=u16(0x3F)))
    add("boundary-decreasing",
        raw_message(ok, boundaries=bytes([len(good_d), 0, 0, 0, 0])))
    add("boundary-past-payload", raw_message(ok, boundaries=bytes([len(good_d), 250, 250, 250,
                                                                    250])))
    add("export-control-valid",
        raw_message([(1, dict_raw([string("a"), string("fn"), string("c::a")])),
                     (2, u32_array([0])), (3, u32_array([2])), (4, u32_array([1]))]),
        expect="valid", root="ExportLeaf")
    add("export-unused-entry",
        raw_message([(1, dict_raw([string("a"), string("x"), string("fn"), string("c::a")])),
                     (2, u32_array([0])), (3, u32_array([3])), (4, u32_array([2]))]),
        root="ExportLeaf")
    add("export-as-refleaf",
        raw_message([(1, dict_raw([string("a"), string("fn"), string("c::a")])),
                     (2, u32_array([0])), (3, u32_array([2])), (4, u32_array([1]))]))
    return bad


def main():
    paths.FIXTURES.mkdir(parents=True, exist_ok=True)
    valid = valid_cases()
    invalid = invalid_cases()
    (paths.FIXTURES / "fixtures.json").write_text(json.dumps(
        {"format": "rote06-fixtures/1", "valid": valid, "invalid": invalid}))
    nq = sum(len(c["queries"]) for c in valid)
    print(f"fixtures: {len(valid)} valid cases ({nq} queries), {len(invalid)} forged leaves")


if __name__ == "__main__":
    main()
