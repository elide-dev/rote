"""The abstract reference against hand-computed expectations (TYPE-8)."""

import json
import unittest

from rote01 import paths, reference
from rote01.reference import DictionaryError, HostError, normalize

SCHEMA = reference.Schema(json.loads(paths.SCHEMA.read_text()))
I = lambda n: {"int": str(n)}
S = lambda s: {"string": s}


def probe(**f):
    names = [x[1] for x in SCHEMA.defs["Probe"][1]["fields"]]
    return {"record": [f.get(n) for n in names]}


class Reference(unittest.TestCase):
    def eq(self, t, a, b):
        return normalize(SCHEMA, t, a) == normalize(SCHEMA, t, b)

    def test_sets_ignore_order_and_duplicates_sequences_do_not(self):
        self.assertTrue(self.eq({"set": "string"}, {"set": [S("b"), S("a"), S("b")]}, {"set": [S("a"), S("b")]}))
        self.assertFalse(self.eq({"array": "string"}, {"seq": [S("b"), S("a")]}, {"seq": [S("a"), S("b")]}))
        self.assertFalse(self.eq({"array": "string"}, {"seq": [S("a"), S("a")]}, {"seq": [S("a")]}))

    def test_nested_sets(self):
        t = {"array": {"set": "int32"}}
        self.assertTrue(self.eq(t, {"seq": [{"set": [I(2), I(1), I(1)]}]}, {"seq": [{"set": [I(1), I(2)]}]}))

    def test_map_key_collision_is_refused(self):
        with self.assertRaises(HostError):
            normalize(SCHEMA, {"map": ["int32", "int64"]}, {"map": [[I(1), I(1)], [I(1), I(2)]]})
        self.assertTrue(self.eq({"map": ["int32", "int64"]}, {"map": [[I(2), I(0)], [I(1), I(0)]]}, {"map": [[I(1), I(0)], [I(2), I(0)]]}))

    def test_presence(self):
        absent = probe()
        present_zero = probe(i8=I(0))
        self.assertFalse(self.eq({"ref": "Probe"}, absent, present_zero))
        self.assertFalse(self.eq({"ref": "Declaration"}, {"record": [None] * 9}, {"record": [S("")] + [None] * 8}))

    def test_floats(self):
        f = lambda b: {"bits": b}
        self.assertTrue(self.eq("float64", f("7ff8000000000000"), f("fff0000000000001")))  # one NaN
        self.assertFalse(self.eq("float64", f("0000000000000000"), f("8000000000000000")))  # signed zeros differ
        self.assertTrue(self.eq("float16", f("7e00"), f("7c01")))
        self.assertEqual(normalize(SCHEMA, "float16", {"bits32": "3f800000"}), ("f", "float16", ("bits", 0x3C00)))
        with self.assertRaises(HostError):
            normalize(SCHEMA, "float16", {"bits32": "3dcccccd"})  # 0.1f has no exact binary16
        with self.assertRaises(HostError):
            normalize(SCHEMA, "bfloat16", {"bits32": "3f800001"})
        with self.assertRaises(HostError):
            normalize(SCHEMA, "float32", {"bits": "7fc0"})  # wrong width

    def test_integers(self):
        self.assertEqual(normalize(SCHEMA, "uint64", I(2**64 - 1)), 2**64 - 1)
        for t, n in (("byte", 256), ("int8", -129), ("uint64", -1), ("int128", 2**127)):
            with self.assertRaises(HostError):
                normalize(SCHEMA, t, I(n))

    def test_temporal(self):
        self.assertFalse(self.eq("timestamp", {"timestamp": ["0", "0", "0"]}, {"timestamp": ["0", "0", "3600000"]}))
        with self.assertRaises(HostError):
            normalize(SCHEMA, "utc-instant", {"timestamp": ["0", "0", "1"]})
        for s, n in (("0", "1000000000"), ("0", "-1")):
            with self.assertRaises(HostError):
                normalize(SCHEMA, "timestamp", {"timestamp": [s, n, "0"]})
        for s, n in (("1", "-1"), ("-1", "1"), ("0", "1000000000")):
            with self.assertRaises(HostError):
                normalize(SCHEMA, "duration", {"duration": [s, n]})
        self.assertEqual(normalize(SCHEMA, "duration", {"duration": ["0", "-5"]}), ("dur", 0, -5))
        # docs/BEBOP.md: (-1, +500000000) normalizes to (0, -500000000).
        self.assertEqual(reference.normalize_duration(-1, 500_000_000), ("dur", 0, -500_000_000))
        with self.assertRaises(HostError):
            reference.normalize_duration(2**63 - 1, 1_000_000_000)

    def test_strings(self):
        self.assertEqual(normalize(SCHEMA, "string", S("a\u0000b")), "a\u0000b")
        self.assertNotEqual(normalize(SCHEMA, "string", S("é")), normalize(SCHEMA, "string", S("é")))
        with self.assertRaises(HostError):
            normalize(SCHEMA, "string", S("\ud800"))

    def test_enum_and_union(self):
        with self.assertRaises(HostError):
            normalize(SCHEMA, {"ref": "DeclKind"}, I(0))
        with self.assertRaises(HostError):
            normalize(SCHEMA, {"ref": "Choice"}, {"union": [9, {"record": []}]})

    def test_dictionary_dereference(self):
        u32 = lambda xs: {"seq": [I(x) for x in xs]}
        leaf = lambda d, f, t: {"record": [{"set": [S(x) for x in d]}, u32(f), u32([1, 2]), u32([0, 0]), u32([0, 0]), u32(t)]}
        a = leaf(["x", "y"], [0, 1], [1, 1])
        b = leaf(["y", "x"], [1, 0], [0, 0])
        self.assertTrue(self.eq({"ref": "RefLeaf"}, a, b))
        with self.assertRaises(DictionaryError):
            normalize(SCHEMA, {"ref": "RefLeaf"}, leaf(["x", "y", "z"], [0, 1], [1, 1]))  # unused entry
        with self.assertRaises(DictionaryError):
            normalize(SCHEMA, {"ref": "RefLeaf"}, leaf(["x"], [0, 1], [0, 0]))  # index out of range

    def test_encoded_byte_order(self):
        # ENC-2: a u32 length prefix leads, so "b" sorts before "aa" in Bebop, after it in UTF-8 order.
        self.assertLess(reference.bebop_string_key("b"), reference.bebop_string_key("aa"))
        self.assertGreater(reference.utf8_key("b"), reference.utf8_key("aa"))


if __name__ == "__main__":
    unittest.main()
