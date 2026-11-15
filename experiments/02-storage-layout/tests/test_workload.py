import random
import unittest

from rote02 import edits, fixtures, workload
from rote02.objects import PlaceholderJson


def span(file, b, e):
    return {"file": file, "begin": list(b), "end": list(e)}


DECLS = {
    "demo|module": {"kind": "module", "span": span("$R/demo/src/lib.rs", (1, 0), (100, 0)),
                    "attrs": [], "deprecation": None, "links": {}, "signature": {},
                    "docs": "Crate docs."},
    "demo::f|function": {"kind": "function", "span": span("$R/demo/src/lib.rs", (10, 0), (20, 1)),
                         "attrs": [], "deprecation": None, "links": {},
                         "signature": {"function": {}}, "docs": None},
}
REFS = [
    {"file": "lib.rs", "line": 15, "col": 4, "len": 3, "target": "T|b"},
    {"file": "lib.rs", "line": 15, "col": 4, "len": 3, "target": "T|a"},   # same position
    {"file": "lib.rs", "line": 50, "col": 0, "len": 1, "target": "T|c"},
    {"file": "lib.rs", "line": 200, "col": 0, "len": 1, "target": "T|d"},
    {"file": "other.rs", "line": 1, "col": 0, "len": 1, "target": "T|e"},
]
META = {"src_dir": "$R/demo/src"}


class Conversion(unittest.TestCase):
    def test_innermost_owner_or_file_anchor(self):
        owners = workload.owners(DECLS, REFS, META["src_dir"])
        self.assertEqual(owners, ["demo::f|function", "demo::f|function", "demo|module",
                                  None, None])

    def test_facets_and_keys(self):
        unit, anchored = workload.convert({"declarations": DECLS, "exports": {},
                                           "references": REFS}, META)
        f = unit["facets"]
        self.assertEqual([k for k, _ in f["documentation"]], ["demo|module"])
        self.assertEqual(anchored, 2)
        keys = [k for k, _ in f["occurrences"]]
        sep = "\x1f"
        self.assertEqual(keys, [
            f"demo::f|function{sep}lib.rs{sep}0000015:00004:00003{sep}#0",
            f"demo::f|function{sep}lib.rs{sep}0000015:00004:00003{sep}#1",
            f"demo|module{sep}lib.rs{sep}0000050:00000:00001",
            f"~file:lib.rs{sep}lib.rs{sep}0000200:00000:00001",
            f"~file:other.rs{sep}other.rs{sep}0000001:00000:00001",
        ])
        self.assertEqual([v["t"] for _, v in f["occurrences"]][:2], ["T|a", "T|b"])
        self.assertEqual(f["types"][0], ["demo::f|function", {"signature": {"function": {}}}])

    def test_missing_references_are_not_analyzed(self):
        unit, _ = workload.convert({"declarations": DECLS, "exports": {}, "references": None},
                                   META)
        self.assertIsNone(unit["facets"]["occurrences"])


class Edits(unittest.TestCase):
    def test_rename_moves_owned_occurrences_and_counts_bytes(self):
        unit = fixtures.build({k: fixtures.decl(k) for k in ("a|fn", "b|fn")}, {"a|fn": "d"},
                              [("a|fn", "t"), ("b|fn", "u")])
        new, dirty, logical = edits.apply(unit, "rename", random.Random(0), target="a|fn")
        keys = [k for k, _ in new["facets"]["occurrences"]]
        self.assertTrue(keys[0].startswith("a_renamed|fn\x1f"))
        self.assertEqual(dirty["declarations"], {"a|fn", "a_renamed|fn"})
        old_rows = [r for f in ("declarations", "types", "documentation", "occurrences")
                    for r in unit["facets"][f] if r[0].startswith("a|fn")]
        # Every old row is removed and re-added with a key 8 bytes ("_renamed") longer.
        removed = sum(PlaceholderJson.row_size(k, v) for k, v in old_rows)
        self.assertEqual(logical, removed + removed + 8 * len(old_rows))

    def test_delete_removes_owned_occurrences(self):
        unit = fixtures.build({k: fixtures.decl(k) for k in ("a|fn", "b|fn")}, {},
                              [("a|fn", "t"), ("b|fn", "u")])
        new, dirty, _ = edits.apply(unit, "delete", random.Random(0), target="a|fn")
        self.assertEqual([k for k, _ in new["facets"]["declarations"]], ["b|fn"])
        self.assertEqual(len(new["facets"]["occurrences"]), 1)
        self.assertEqual(len(dirty["occurrences"]), 1)


if __name__ == "__main__":
    unittest.main()
