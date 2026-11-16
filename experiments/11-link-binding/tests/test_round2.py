"""Round 2: feature-delta composition, augmentation edges. Hand-computed, no 00 inputs."""

import unittest

from rote11 import rust, ts


class Composition(unittest.TestCase):
    T = "aarch64-apple-darwin"

    def test_parse_pid(self):
        self.assertEqual(rust.parse_pid(f"default+serde-{self.T}"), ("default", "serde", self.T))
        self.assertEqual(rust.parse_pid(f"none-{self.T}"), ("none", None, self.T))
        self.assertEqual(rust.parse_pid(f"all-{self.T}"), ("all", None, self.T))

    def test_compose(self):
        # Base value kept when no delta changes it; one changing delta wins; two
        # deltas changing it differently are an interaction (unbound); a fact only
        # one delta adds is present; a fact one delta removes is absent.
        vals = [["v0", ["b", "f1"]], ["v1", ["f2"]]]
        self.assertEqual(rust.compose(vals, "b", ["f1"]), ("v0", None))
        self.assertEqual(rust.compose(vals, "b", ["f1", "f2"]), ("v1", None))
        vals = [["v0", ["b"]], ["v1", ["f1"]], ["v2", ["f2"]]]
        self.assertIsNone(rust.compose(vals, "b", ["f1", "f2"])[0])
        self.assertIsNotNone(rust.compose(vals, "b", ["f1", "f2"])[1])
        self.assertEqual(rust.compose([["x", ["f1"]]], "b", ["f1", "f2"]), ("x", None))
        self.assertEqual(rust.compose([["x", ["b", "f2"]]], "b", ["f1", "f2"]), (None, None))
        self.assertEqual(rust.compose([["x", ["f1", "f2"]]], "b", ["f1", "f2"]), ("x", None))

    def test_additivity_checks_against_all(self):
        t = self.T
        prof = {f"default-{t}": {"base": "default"},
                f"default+a-{t}": {"base": "default", "feature": "a", "target": t},
                f"default+b-{t}": {"base": "default", "feature": "b", "target": t},
                f"all-{t}": {"base": "all"}}
        empty = {"exports": {}, "unresolved_exports": {}, "references": {}}
        ok = {"profiles": prof, **empty, "declarations": {
            "x": [["1", [f"default-{t}", f"default+a-{t}", f"default+b-{t}", f"all-{t}"]]],
            "y": [["2", [f"default+a-{t}", f"all-{t}"]]]}}
        self.assertTrue(rust.additivity(ok)[f"default-{t}"]["verified"])
        # cfg(all(a, not(b))): present with a alone, absent under all.
        bad = {"profiles": prof, **empty, "declarations": {
            "z": [["3", [f"default+a-{t}"]]]}}
        r = rust.additivity(bad)[f"default-{t}"]
        self.assertFalse(r["verified"])
        self.assertEqual(r["violations"], 1)


class Augmentation(unittest.TestCase):
    def test_module_chain(self):
        self.assertEqual(ts.Binder._module_chain('http.d.ts::"node:http".Agent'),
                         ("node:http", "Agent"))
        self.assertEqual(ts.Binder._module_chain('http.d.ts::"http"'), ("http", ""))
        self.assertIsNone(ts.Binder._module_chain("index.d.ts::Agent"))

    def test_aug_decls(self):
        facts = {"declarations": {'index.d.ts::"http".IncomingMessage|interface': {},
                                  'index.d.ts::"http".IncomingMessage.log|property': {},
                                  "index.d.ts::Other|interface": {}}}
        self.assertEqual(ts._aug_decls(facts, [["http", "index.d.ts"]]),
                         {"http": [["index.d.ts", ""], ["index.d.ts", "IncomingMessage"],
                                   ["index.d.ts", "IncomingMessage.log"]]})


if __name__ == "__main__":
    unittest.main()
