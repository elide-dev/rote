"""Hand-computed expectations for the TS comparison and source selection."""

import unittest

from rote11i import ts, ts_sources


class Compare(unittest.TestCase):
    def test_classification(self):
        tables = {"a@1.0.0": ({"x.d.ts::F", "x.d.ts::C.m"}, {"x.d.ts", "y.d.ts"})}
        truth = {"refs": [
            ["s.ts", 1, 0, 1, "a@1.0.0|x.d.ts::F"],          # bound
            ["s.ts", 2, 0, 1, "a@1.0.0|x.d.ts::C.m"],        # wrong (client names F)
            ["s.ts", 3, 0, 1, "a@1.0.0|y.d.ts::G"],          # bound_no_item (G not in table)
            ["s.ts", 4, 0, 1, "a@1.0.0|src:y.d.ts#3-4"],     # bound (file in artifact)
            ["s.ts", 5, 0, 1, "a@1.0.0|x.d.ts::F"],          # unbound (client unresolved)
            ["s.ts", 6, 0, 1, "a@1.0.0|x.d.ts::F"],          # unbound (client has no occurrence)
            ["s.ts", 7, 0, 1, "own|s.ts::z"],                # own, equal
            ["s.ts", 8, 0, 1, "toolchain|lib.es5.d.ts::Array"],  # toolchain, differs
        ], "decls": {"s.ts::z|function": [[1, "() => void"]], "s.ts::w|variable": [[2, "number"]]}}
        client = {"refs": [
            ["s.ts", 1, 0, 1, "a@1.0.0|x.d.ts::F"],
            ["s.ts", 2, 0, 1, "a@1.0.0|x.d.ts::F"],
            ["s.ts", 3, 0, 1, "a@1.0.0|y.d.ts::G"],
            ["s.ts", 4, 0, 1, "a@1.0.0|src:y.d.ts#3-4"],
            ["s.ts", 5, 0, 1, "unresolved:F"],
            ["s.ts", 7, 0, 1, "own|s.ts::z"],
            ["s.ts", 8, 0, 1, "toolchain|lib.es5.d.ts::ReadonlyArray"],
            ["s.ts", 9, 0, 1, "own|s.ts::z"],                # client-only
        ], "decls": {"s.ts::z|function": [[1, "() => void"]], "s.ts::w|variable": [[2, "any"]]}}
        c = ts.compare(truth, client, tables)
        r = c["references"]
        self.assertEqual((r["truth_dep"], r["bound"], r["bound_no_item"], r["unbound"], r["wrong"]),
                         (6, 2, 1, 2, 1))
        self.assertAlmostEqual(r["bound_fraction"], 2 / 6)
        self.assertEqual(c["other_references"], {"own": {"truth": 1, "equal": 1},
                                                 "toolchain": {"truth": 1, "equal": 0}})
        self.assertEqual(c["client_only_occurrences"], 1)
        d = c["declarations"]
        self.assertEqual((d["truth"], d["equal"], d["missing"], d["extra"]), (2, 1, 0, 0))

    def test_kinds(self):
        self.assertEqual(ts.kind_of("@types/node@24.1.0|fs.d.ts::readFile"), "dependency")
        self.assertEqual(ts.kind_of("toolchain|lib.d.ts::A & @types/node@24.1.0|g.d.ts::A"),
                         "dependency")  # merged global: lib + @types/node
        self.assertEqual(ts.kind_of("unresolved:foo"), "unresolved")
        self.assertEqual(ts.kind_of("own|src/a.ts::b"), "own")


class Sources(unittest.TestCase):
    def test_own_dir(self):
        self.assertEqual(ts_sources.own_dir('{"compilerOptions": {"rootDir": "./src"}}'), "src")
        self.assertEqual(ts_sources.own_dir('{"include": ["./lib/**/*"], // c\n}'), "lib")
        self.assertEqual(ts_sources.own_dir('{"compilerOptions": {/* x */}}'), "src")

    def test_is_own(self):
        self.assertTrue(ts_sources.is_own("src/a/b.ts", "src"))
        self.assertFalse(ts_sources.is_own("src/a/b.test.ts", "src"))
        self.assertFalse(ts_sources.is_own("src/__tests__/b.ts", "src"))
        self.assertTrue(ts_sources.is_own("src/types.d.ts", "src"))  # own ambient declarations
        self.assertFalse(ts_sources.is_own("lib/b.ts", "src"))
        self.assertFalse(ts_sources.is_own("src/a.js", "src"))


if __name__ == "__main__":
    unittest.main()
