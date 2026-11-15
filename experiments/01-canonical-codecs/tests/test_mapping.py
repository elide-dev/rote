"""The Cap'n Proto mapping and the producer-side dictionary adapter, by hand."""

import json
import unittest

from rote01 import capnp_gen, checks, paths, reference, workloads

DOC = json.loads(paths.SCHEMA.read_text())


class Mapping(unittest.TestCase):
    def setUp(self):
        self.text = capnp_gen.generate(DOC)

    def test_presence_rule(self):
        self.assertIn("kind :union { absent @1 :Void; value @2 :DeclKind; }", self.text)  # enum: not a pointer
        self.assertIn("  docs @3 :Text;", self.text)                                      # pointer: null = absent
        self.assertIn("  issued @2 :RoteTimestamp;", self.text)

    def test_collections(self):
        self.assertIn("contextKey @6 :Data;", self.text)
        self.assertIn("capabilities @7 :List(Text);", self.text)
        self.assertIn("struct MapEntry0 { key @0 :Text; value @1 :Text; }", self.text)
        self.assertIn("nested @32 :List(List(Int32));", self.text)
        self.assertIn("h16 :union { absent @20 :Void; value @21 :UInt16; }", self.text)

    def test_union_and_enum_ordinals(self):
        self.assertIn("struct Choice { union { named @0 :Named; coded @1 :Coded; stamp @2 :Stamp; } }", self.text)
        self.assertIn("enum DeclKind { moduleKind @0; structKind @1;", self.text)

    def test_file_id_is_deterministic(self):
        self.assertEqual(self.text, capnp_gen.generate(DOC))
        self.assertTrue(int(self.text.split("@0x")[1][:16], 16) >> 63)

    def test_dictionary_indexes_follow_each_codec_order(self):
        leaf = {"leaf": {"file": ["b.rs", "aa.rs", "b.rs"], "line": [1, 2, 3], "col": [0, 0, 0], "len": [0, 0, 0],
                         "target": ["t", "aa.rs", "t"]}}
        ints = lambda col: [int(x["int"]) for x in col["seq"]]
        b = workloads.materialize(leaf, reference.bebop_string_key)["record"]
        self.assertEqual([x["string"] for x in b[0]["set"]], ["t", "b.rs", "aa.rs"])  # length prefix first
        self.assertEqual((ints(b[1]), ints(b[5])), ([1, 2, 1], [0, 2, 0]))
        c = workloads.materialize(leaf, reference.utf8_key)["record"]
        self.assertEqual([x["string"] for x in c[0]["set"]], ["aa.rs", "b.rs", "t"])
        self.assertEqual((ints(c[1]), ints(c[5])), ([1, 0, 1], [2, 0, 2]))
        self.assertEqual(workloads.expected_answer("RefLeaf", leaf, {"kind": "line-sum"}), "6")

    def test_vector_edits(self):
        self.assertEqual(checks.edit("00aa00aa", {"replace": ["aa", "bb"], "occurrence": 1}), "00aa00bb")
        self.assertEqual(checks.edit("0102", {"append": "03", "truncate": 2}), "01")
        with self.assertRaises(ValueError):
            checks.edit("00aa00aa", {"replace": ["aa", "bb"]})  # ambiguous without an occurrence


if __name__ == "__main__":
    unittest.main()
