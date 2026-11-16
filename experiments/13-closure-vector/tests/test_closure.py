"""Hand-computed expectations for subtree node keys, sharing, routing and the network model."""

import unittest

from rote13 import closure, evaluate, manifest, query


def g(nodes, root=()):
    return {"nodes": {k: {"release": v[0], "condition": v[1], "label": k,
                          "slots": [list(s) for s in v[2]]} for k, v in nodes.items()},
            "root": [list(r) for r in root]}


class NodeKeys(unittest.TestCase):
    def test_shared_subtree(self):
        a = g({"x": ("x@1", {}, [("y", "y")]), "y": ("y@1", {}, [("z", "z")]), "z": ("z@1", {}, [])})
        b = g({"w": ("w@1", {}, [("y", "y")]), "y": ("y@1", {}, [("z", "z")]), "z": ("z@1", {}, [])})
        c = g({"x": ("x@1", {}, [("y", "y")]), "y": ("y@1", {}, [("z", "z")]), "z": ("z@2", {}, [])})
        ka, _ = closure.node_keys(a)
        kb, _ = closure.node_keys(b)
        kc, _ = closure.node_keys(c)
        self.assertEqual(ka["y"], kb["y"])           # same release, condition and subtree
        self.assertEqual(ka["z"], kb["z"])
        self.assertNotEqual(ka["y"], kc["y"])        # a bumped leaf changes every ancestor
        self.assertNotEqual(ka["x"], kc["x"])
        self.assertEqual(len({ka["x"], ka["y"], ka["z"]}), 3)

    def test_condition_and_slot_name_matter(self):
        a = g({"x": ("x@1", {"f": ["a"]}, [])})
        b = g({"x": ("x@1", {"f": ["b"]}, [])})
        self.assertNotEqual(closure.node_keys(a)[0]["x"], closure.node_keys(b)[0]["x"])
        c = g({"p": ("p@1", {}, [("s1", "x")]), "x": ("x@1", {}, [])})
        d = g({"p": ("p@1", {}, [("s2", "x")]), "x": ("x@1", {}, [])})
        self.assertNotEqual(closure.node_keys(c)[0]["p"], closure.node_keys(d)[0]["p"])

    def test_cycles_are_condensed_deterministically(self):
        a = g({"p": ("p@1", {}, [("q", "q")]), "q": ("q@1", {}, [("p", "p"), ("r", "r")]),
               "r": ("r@1", {}, [])})
        # Same graph, other instance ids (install paths): keys depend on identities only.
        b = g({"Q": ("q@1", {}, [("p", "P"), ("r", "R")]), "P": ("p@1", {}, [("q", "Q")]),
               "R": ("r@1", {}, [])})
        ka, ca = closure.node_keys(a)
        kb, cb = closure.node_keys(b)
        self.assertEqual((ca, cb), (1, 1))
        self.assertEqual(ka["p"], kb["P"])
        self.assertEqual(ka["q"], kb["Q"])
        self.assertNotEqual(ka["p"], ka["q"])


class Sharing(unittest.TestCase):
    def test_tiers_and_shares(self):
        locks = [
            {"id": "a", "project": "A", "lock_key": "1", "keys": {"n1", "n2", "n3", "n4"},
             "releases": {"r1", "r2", "r3", "r4"}},
            {"id": "b", "project": "B", "lock_key": "2", "keys": {"n1", "n2", "n3", "n9"},
             "releases": {"r1", "r2", "r3", "r9"}},
            {"id": "c", "project": "C", "lock_key": "3", "keys": {"m1"}, "releases": {"r1"}},
        ]
        s = evaluate.sharing(locks)
        self.assertEqual(s["unique_nodes"], 6)
        self.assertEqual(s["tiers_in_order"], {"tier3": 2, "tier2": 1})   # b: 3 of 4 cached
        self.assertEqual(s["node_shared_other_project"]["median"], 0.75)
        self.assertEqual(s["release_shared_other_project"]["median"], 0.75)


class Routing(unittest.TestCase):
    def test_route(self):
        firsts = [b"a", b"c", b"ca", b"cb", b"e"]
        self.assertEqual(query.route(firsts, b"b", False), [0])
        self.assertEqual(query.route(firsts, b"c", False), [1])
        self.assertEqual(query.route(firsts, b"0", False), [])
        self.assertEqual(query.route(firsts, b"c", True), [1, 2, 3])
        self.assertEqual(query.route(firsts, b"bz", True), [0])
        self.assertEqual(query.route(firsts, b"cb", True), [3])

    def test_network_model(self):
        prof = {"rtt_ms": 20.0, "mbit_s": 100.0}
        # 1 ms local + 2 round trips + 125,000 bytes at 100 Mbit/s (10 ms).
        self.assertAlmostEqual(query.modeled_ms(0.001, 2, 125000, prof), 51.0)

    def test_reader(self):
        r = manifest.Reader(b"\x03\x00\x00\x00abc\x07")
        self.assertEqual(r.u32(), 3)
        self.assertEqual(r.take(3), b"abc")
        self.assertEqual(r.u8(), 7)
        with self.assertRaises(ValueError):
            r.take(1)


if __name__ == "__main__":
    unittest.main()
