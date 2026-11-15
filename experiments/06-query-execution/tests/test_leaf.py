"""Encoder and oracle against hand-computed expectations (no 00 facts needed)."""

import unittest

from rote06 import fixtures, leaf


class EncoderTest(unittest.TestCase):
    def test_one_row_refleaf_bytes(self):
        # Worked by hand from the wire rules: dictionary {"a","b"} (a=0, b=1),
        # five one-element uint32 columns, payload 56 bytes -> one-byte
        # boundaries 16,24,32,40,48, bitmask 0x3f, trailer kind 4 code 0.
        expected = ("3f000000"
                    "02000000" "010000006100" "010000006200"
                    "0100000000000000" "0100000001000000" "0100000002000000"
                    "0100000003000000" "0100000001000000"
                    "1018202830" "3f" "10")
        self.assertEqual(leaf.encode_ref_leaf([("a", 1, 2, 3, "b")]).hex(), expected)

    def test_empty_refleaf_bytes(self):
        # Present-empty: dictionary count 0 and five empty columns, all present.
        expected = ("1f000000" + "00000000" * 6 + "0408" "0c1014" "3f" "10")
        self.assertEqual(leaf.encode_ref_leaf([]).hex(), expected)

    def test_dictionary_uses_encoded_byte_order(self):
        # A 256-byte string's length prefix is 00 01 00 00, which sorts before
        # a 1-byte string's 01 00 00 00: canonical order is not UTF-8 order.
        _, ids = leaf.dictionary(["x", "y" * 256, "a"])
        self.assertEqual(ids, {"y" * 256: 0, "a": 1, "x": 2})

    def test_two_byte_boundaries(self):
        rows = [(f"f{i}", i, i, i, "t") for i in range(40)]
        data = leaf.encode_ref_leaf(rows)
        self.assertEqual(data[-1], 4 << 2 | 1)
        self.assertEqual(len(data), leaf.ref_leaf_size(rows))

    def test_export_leaf_shares_dictionary(self):
        data = leaf.encode_export_leaf([("c::a", "fn")])
        # dictionary {"a", "fn", "c::a"} in encoded order: a(1) fn(2) c::a(4)
        self.assertEqual(data[4:8].hex(), "03000000")
        self.assertIn(bytes.fromhex("0100000001000000"), data)  # name -> id 0 ("a")
        self.assertEqual(len(data), leaf.export_leaf_size([("c::a", "fn")]))

    def test_cut_by_bytes(self):
        rows = leaf.ref_rows_sorted([(f"src/{i % 9}.rs", i, 1, 2, f"t{i % 50}")
                                     for i in range(5000)])
        groups = leaf.cut_by_bytes(rows, leaf.ref_leaf_size, 4096)
        self.assertEqual([r for g in groups for r in g], rows)
        for g in groups:
            self.assertLessEqual(len(leaf.encode_ref_leaf(g)), 4096)
        self.assertEqual(leaf.cut_by_bytes([], leaf.ref_leaf_size, 4096), [[]])


class OracleTest(unittest.TestCase):
    def test_references(self):
        scope = [("c2", [("b.rs", 1, 0, 1, "T")]), ("c1", [("a.rs", 9, 0, 1, "T"),
                                                           ("a.rs", 2, 0, 1, "U")]),
                 ("c3", None)]
        self.assertEqual(leaf.answer_references("T", scope),
                         [("c1", "a.rs", 9, 0, 1), ("c2", "b.rs", 1, 0, 1)])

    def test_prefix_on_final_segment(self):
        scope = [("c", [("c::ab::x", "module"), ("c::abc", "fn"), ("c::m::ab", "fn")])]
        self.assertEqual(leaf.answer_prefix("ab", scope),
                         [("c", "c::abc", "fn"), ("c", "c::m::ab", "fn")])

    def test_digest_format(self):
        # sha256("c\x1fa\x1f1\x1ed\x1fb\x1f2")
        import hashlib
        self.assertEqual(leaf.answer_digest([("c", "a", 1), ("d", "b", 2)]),
                         hashlib.sha256(b"c\x1fa\x1f1\x1ed\x1fb\x1f2").hexdigest())
        self.assertEqual(leaf.answer_digest([]), hashlib.sha256(b"").hexdigest())


class FixtureTest(unittest.TestCase):
    def test_forged_control_cases_decode(self):
        bad = {c["name"]: c for c in fixtures.invalid_cases()}
        self.assertEqual(bad["control-valid"]["hex"],
                         leaf.encode_ref_leaf([("a", 1, 1, 1, "b")]).hex())
        self.assertEqual(bad["export-control-valid"]["hex"],
                         leaf.encode_export_leaf([("c::a", "fn")]).hex())


if __name__ == "__main__":
    unittest.main()
