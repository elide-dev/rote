"""Unit tests with hand-computed expectations (no 00 or 11 inputs needed)."""

import hashlib
import struct
import types
import unittest

from rote14 import evaluate, filters, l11, outbound, query, truth


class Filters(unittest.TestCase):
    def test_key_hash_fips_vector(self):
        # SHA-256("abc") = ba7816bf 8f01cfea ...; first 8 bytes read little endian.
        self.assertEqual(filters.key_hash("abc"), 0xEACF018FBF1678BA)

    def test_xor8_size_and_members(self):
        keys = [filters.key_hash(f"k{i}") for i in range(3)]
        data = filters.xor8_build(keys)
        # L = (int(1.23 * 3) + 32 + 2) // 3 = 12; 3L = 36 bytes + 10 header.
        self.assertEqual(len(data), 46)
        self.assertEqual(data[:2], b"X8")
        f = filters.Xor8(data)
        self.assertEqual(f.L, 12)
        self.assertTrue(all(k in f for k in keys))
        big = [filters.key_hash(f"m{i}") for i in range(1000)]
        fb = filters.Xor8(filters.xor8_build(big))
        # L = (1230 + 34) // 3 = 421.
        self.assertEqual(fb.L, 421)
        self.assertTrue(all(k in fb for k in big))
        fp = sum(filters.key_hash(f"n{i}") in fb for i in range(20000))
        self.assertLess(fp, 20000 * 3 / 256)  # 2^-8 expected; 3x margin

    def test_bloom_bits_for_one_key(self):
        # h = 0xEACF018FBF1678BA: h1 = 0xBF1678BA (mod 16 = 10), h2 = 0xEACF018F (mod 16 = 15);
        # m = 16 bits; probes 10, 9, 8, 7, 6, 5, 4 -> bytes 0xF0 0x07.
        data = filters.bloom_build([0xEACF018FBF1678BA])
        self.assertEqual(data, b"BF" + struct.pack("<BI", 7, 16) + b"\xf0\x07")
        self.assertIn(0xEACF018FBF1678BA, filters.Bloom(data))

    def test_empty_filters(self):
        f = filters.Xor8(filters.xor8_build([]))
        self.assertEqual(f.L, 11)  # (0 + 32 + 2) // 3
        self.assertEqual(len(f.B), 33)


class Keys(unittest.TestCase):
    def test_entry_key(self):
        self.assertEqual(outbound.entry_key("x", "x|p.C|class"),
                         b"x\0" + bytes.fromhex("00aa43a545199050") + b"x|p.C|class")
        self.assertEqual(outbound.split_key(outbound.entry_key("x", "x|p.C|class")),
                         ("x", "x|p.C|class"))

    def test_key_of(self):
        self.assertEqual(l11.key_of("rust", "pserde@~1|serde/trait.Serialize.html"),
                         ("serde@~1", "serde@~1|serde/trait.Serialize.html"))
        self.assertEqual(l11.key_of("jvm", "x|g:a:1|p.C|class"), ("x", "x|p.C|class"))
        self.assertEqual(l11.key_of("jvm", "self|p.D|class"), ("self", "self|p.D|class"))
        self.assertEqual(l11.key_of("ts", "b@*|f::B & a@*|f::A"), ("a@*", "a@*|f::A & b@*|f::B"))
        self.assertEqual(l11.key_of("ts", "toolchain|lib.d.ts::X & z@*|f::X")[0], "z@*")
        self.assertEqual(l11.keys_of("ts", "@global:Buffer|@types/node@*|buffer.d.ts::Buffer"),
                         [("@global", "@global:Buffer"),
                          ("@types/node@*", "@types/node@*|buffer.d.ts::Buffer")])

    def test_external(self):
        self.assertTrue(l11.external("rust", "serde@~1", "foo@~0.1"))
        self.assertFalse(l11.external("rust", "foo@~0.1", "foo@~0.1"))
        self.assertFalse(l11.external("rust", "toolchain", "foo@~0.1"))
        self.assertTrue(l11.external("jvm", "x", "self"))
        self.assertFalse(l11.external("jvm", "self", "self"))
        self.assertTrue(l11.external("ts", "@global", "a@*"))
        self.assertFalse(l11.external("ts", "a@*", "a@*"))
        self.assertTrue(l11.external("ts", "b@*", "a@*"))
        self.assertFalse(l11.external("ts", "toolchain", "a@*"))

    def test_slotted(self):
        mods = {"rust": types.SimpleNamespace(split_release=lambda r: tuple(r.rsplit("@", 1)),
                                              slot_of=lambda n, v: f"{n}@~{v.split('.')[0]}"),
                "ts": types.SimpleNamespace(split_release=lambda r: tuple(r.rsplit("@", 1)))}
        self.assertEqual(query.slotted("rust", mods, "serde@1.0.228|serde/trait.S.html"),
                         "serde@~1|serde/trait.S.html")
        self.assertEqual(query.slotted("ts", mods, "b@2.0.0|f::B & a@1.0.0|f::A"),
                         "a@*|f::A & b@*|f::B")
        self.assertEqual(query.slotted("jvm", mods, "abc|p.C|class"), "x|p.C|class")


SHARD = {"sha": "s1", "references": {
    "A.java:1:1:1": [[["x|g:a:1|p.C|class", "toolchain|java.lang.String|class"], ["11", "17"]]],
    "A.java:2:1:1": [[["x|g:a:1|p.C|class"], ["17"]], [["x|g:a:2|p.C|class"], ["11"]]],
}}


class Outbound(unittest.TestCase):
    def test_postings(self):
        conds = []
        post = outbound.postings("jvm", SHARD, conds)
        self.assertEqual(conds, [["11", "17"], ["17"], ["11"]])
        self.assertEqual(post[("x", "x|p.C|class")], [
            ["A.java:1:1:1", "x|g:a:1|p.C|class", [[0, 1, ["toolchain|java.lang.String|class"]]]],
            ["A.java:2:1:1", "x|g:a:1|p.C|class", [[1, 1], [2, 0]]],
            ["A.java:2:1:1", "x|g:a:2|p.C|class", [[1, 0], [2, 1]]]])
        self.assertEqual(post[("toolchain", "toolchain|java.lang.String|class")],
                         [["A.java:1:1:1", "toolchain|java.lang.String|class",
                           [[0, 1, ["x|g:a:1|p.C|class"]]]]])

    def test_release_route_verify(self):
        lay = outbound.layout()
        rec, post = outbound.build_release("jvm", {}, SHARD, lay)
        root = hashlib.sha256(rec["manifest"]).digest()
        rel = outbound.Release("s1", rec["manifest"], rec["filters"], root, lay)
        self.assertEqual(rel.meta["keys"], 2)
        self.assertEqual(rel.meta["keys_external"], 1)
        self.assertEqual(rel.meta["n_pages"], 1)
        k = outbound.entry_key("x", "x|p.C|class")
        pid = rel.route(k)
        self.assertEqual(pid, 0)
        levels = lay.merkle_levels(rec["leaves"])
        ents = outbound.open_page(rel, pid, rec["pages"][0], lay.proof(levels, 0), lay)
        self.assertEqual([e[0] for e in ents], sorted([k, outbound.entry_key(
            "toolchain", "toolchain|java.lang.String|class")]))
        self.assertIn(filters.key_hash("x|p.C|class"), rel.filters["ext"])
        self.assertIn(filters.key_hash("toolchain|java.lang.String|class"), rel.filters["all"])
        bad = bytearray(rec["pages"][0])
        bad[-1] ^= 1
        with self.assertRaises(ValueError):
            outbound.open_page(rel, pid, bytes(bad), lay.proof(levels, 0), lay)
        with self.assertRaises(ValueError):
            outbound.Release("s1", rec["manifest"], rec["filters"], b"\0" * 32, lay)


class Pick(unittest.TestCase):
    def test_rust_pick(self):
        variants = [[["a", "b"], 1], [["c"], 0]]
        pick = l11.RustLink.pick
        self.assertEqual(pick(None, {"pids": frozenset({"a"}), "sandwich": False}, variants),
                         (variants[0], None))
        self.assertEqual(pick(None, {"pids": frozenset({"c"}), "sandwich": False}, variants),
                         (variants[1], None))
        self.assertEqual(pick(None, {"pids": frozenset({"a", "b"}), "sandwich": True}, variants),
                         (variants[0], None))
        self.assertEqual(pick(None, {"pids": frozenset({"a", "c"}), "sandwich": True}, variants),
                         (None, "condition-dependent fact (consumer features between profiles)"))
        self.assertEqual(pick(None, {"pids": frozenset({"z"}), "sandwich": False}, variants),
                         (None, None))


class Truth(unittest.TestCase):
    def test_jvm_indexed_counts_kotlin_only_units(self):
        self.assertTrue(truth.indexed({"counts": {"classes_indexed": 3}}))
        self.assertTrue(truth.indexed({"counts": {"classes_indexed": 0, "kotlin_files_indexed": 77}}))
        self.assertFalse(truth.indexed({"counts": {"classes_indexed": 0, "kotlin_files_indexed": 0}}))
        self.assertFalse(truth.indexed({}))

    def test_local_has_compares_unit_and_site(self):
        unit = {"key": "u", "facts": "f"}
        graph = types.SimpleNamespace(
            by_key={"u": unit},
            facts=lambda u: {"references": [{"target": "t", "file": "a.kt", "line": 1,
                                             "col": 2, "len": 3}]})
        self.assertTrue(evaluate.local_has(graph, "u", "t", "a.kt:1:2:3", {}))
        self.assertFalse(evaluate.local_has(graph, "u", "t", "a.kt:1:2:4", {}))
        self.assertFalse(evaluate.local_has(graph, "v", "t", "a.kt:1:2:3", {}))


if __name__ == "__main__":
    unittest.main()
