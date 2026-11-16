"""Layout primitives against hand-computed expectations (no 00 inputs needed)."""

import hashlib
import json
import struct
import unittest

from rote12 import layout


def H(b):
    return hashlib.sha256(b).digest()


class Entries(unittest.TestCase):
    def test_encoding_bytes(self):
        # count=1, klen=1, "a", vlen=2, "xy"
        self.assertEqual(layout.encode_entries([(b"a", b"xy")]),
                         bytes.fromhex("01000000" "01000000" "61" "02000000" "7879"))
        self.assertEqual(layout.encode_entries([]), b"\0\0\0\0")

    def test_roundtrip_and_trailing(self):
        e = [(b"k", b""), (b"k2", b"v")]
        self.assertEqual(layout.decode_entries(layout.encode_entries(e)), e)
        with self.assertRaises(ValueError):
            layout.decode_entries(layout.encode_entries(e) + b"\0")

    def test_cut(self):
        # Each entry is 8 + 2 + 1 = 11 bytes; a page holds 4 + 2 * 11 = 26.
        e = [(b"k1", b"v"), (b"k2", b"v"), (b"k3", b"v")]
        pages, over = layout.cut(e, 26)
        self.assertEqual([len(p) for p in pages], [2, 1])
        self.assertEqual(over, 0)
        pages, over = layout.cut(e, 25)
        self.assertEqual([len(p) for p in pages], [1, 1, 1])
        # An entry larger than a page gets its own page and is counted.
        pages, over = layout.cut([(b"a", b"x" * 100), (b"b", b"")], 64)
        self.assertEqual([len(p) for p in pages], [1, 1])
        self.assertEqual(over, 1)


class Keys(unittest.TestCase):
    def test_ref_key(self):
        # sha256("abc") = ba7816bf8f01cfea... (FIPS 180-2 test vector)
        self.assertEqual(layout.ref_key("abc"), b"abc\0" + bytes.fromhex("ba7816bf8f01cfea") + b"abc")
        k = layout.ref_key("dep@1|x::y")
        self.assertTrue(k.startswith(b"dep@1\0"))
        self.assertTrue(k.endswith(b"dep@1|x::y"))
        self.assertEqual(len(k), len(b"dep@1\0") + 8 + len(b"dep@1|x::y"))

    def test_sections(self):
        facts = {"declarations": {"b|fn": {"z": 1, "a": "é"}},
                 "exports": {"a::b|fn": {"path": "a::b", "kind": "fn", "target": "t"},
                             "a|mod": {"path": "a", "kind": "mod", "target": "t"}},
                 "references": [{"file": "f", "line": 2, "col": 3, "len": 1, "target": "d|t"},
                                {"file": "g", "line": 1, "col": 0, "len": 4, "target": "d|t"}],
                 "unresolved_exports": []}
        secs, has_refs = layout.sections(facts)
        self.assertTrue(has_refs)
        self.assertEqual(secs["decl"], [(b"b|fn", '{"a":"é","z":1}'.encode())])
        self.assertEqual(secs["name"], [(b"a\0a\0mod", b""), (b"b\0a::b\0fn", b"")])
        self.assertEqual(secs["ref"], [(layout.ref_key("d|t"), b'[["f",2,3,1],["g",1,0,4]]')])
        self.assertEqual(secs["misc"], [(b"unresolved_exports", b"[]")])
        _, has_refs = layout.sections({"declarations": {}, "exports": {}, "references": None})
        self.assertFalse(has_refs)


class Merkle(unittest.TestCase):
    def setUp(self):
        self.pages = [b"p0", b"p1", b"p2"]
        self.l = [H(b"\x00" + p) for p in self.pages]
        n01 = H(b"\x01" + self.l[0] + self.l[1])
        self.n01 = n01
        self.root = H(b"\x01" + n01 + self.l[2])  # l2 promoted unchanged

    def test_root_and_proofs(self):
        lv = layout.merkle_levels(self.l)
        self.assertEqual(lv[-1][0], self.root)
        self.assertEqual(layout.proof(lv, 0), [self.l[1], self.l[2]])
        self.assertEqual(layout.proof(lv, 1), [self.l[0], self.l[2]])
        self.assertEqual(layout.proof(lv, 2), [self.n01])
        for i, p in enumerate(self.pages):
            self.assertTrue(layout.verify(p, i, 3, layout.proof(lv, i), self.root))

    def test_rejections(self):
        lv = layout.merkle_levels(self.l)
        self.assertFalse(layout.verify(b"p0", 1, 3, layout.proof(lv, 1), self.root))  # wrong position
        self.assertFalse(layout.verify(b"pX", 0, 3, layout.proof(lv, 0), self.root))
        self.assertFalse(layout.verify(b"p2", 2, 3, [], self.root))                   # dropped sibling
        self.assertFalse(layout.verify(b"p2", 2, 3, [self.n01, self.n01], self.root))  # extra sibling

    def test_single_page(self):
        lv = layout.merkle_levels([H(b"\x00p")])
        self.assertEqual(lv[-1][0], H(b"\x00p"))
        self.assertTrue(layout.verify(b"p", 0, 1, [], H(b"\x00p")))


class Shard(unittest.TestCase):
    FACTS = {"declarations": {"x|fn": {"k": 1}}, "exports": {"c::x|fn": {"path": "c::x", "kind": "fn"}},
             "references": [], "unresolved_exports": []}

    def test_page_count_and_manifest(self):
        ident = lambda raw: raw  # noqa: E731  (no compression: inspect bytes)
        man, pages, root, st = layout.build(self.FACTS, 65536, ident)
        # decl, name, misc have one leaf each; ref is empty (no page, no directory).
        self.assertEqual((st["leaf_pages"], st["dir_pages"]), (3, 3))
        entries = layout.decode_entries(man)
        meta = json.loads(entries[0][1])
        self.assertEqual(entries[0][0], b"meta")
        self.assertEqual(meta["n_pages"], 6)
        self.assertTrue(meta["has_refs"])
        self.assertEqual(meta["merkle_root"], root.hex())
        # Directory page ids follow the leaves: decl dir = page 3 -> leaf 0.
        dirs = {k: struct.unpack("<I", v)[0] for k, v in entries[1:]}
        self.assertEqual(dirs[b"s:decl\0x|fn"], 3)
        self.assertEqual(layout.decode_entries(pages[3]), [(b"x|fn", struct.pack("<I", 0))])
        self.assertEqual(layout.decode_entries(pages[1]), [(b"x\0c::x\0fn", b"")])

    def test_deterministic(self):
        a = layout.build(self.FACTS, 65536, lambda r: r)
        b = layout.build(json.loads(json.dumps(self.FACTS)), 65536, lambda r: r)
        self.assertEqual(layout.release_root(a[0]), layout.release_root(b[0]))


if __name__ == "__main__":
    unittest.main()
