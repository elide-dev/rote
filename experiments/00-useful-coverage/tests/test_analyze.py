import unittest

from rote00 import analyze


def unit(key, tool, kind, cpu, externs=(), crate=None, refs=0.0, self_key=None):
    return {"key": key, "self_key": self_key or key, "tool": tool, "package": {"kind": kind},
            "crate": crate or key, "cpu_s": cpu, "externs": list(externs), "refs_cpu_s": refs}


# Closure: private root -> A (doc), A depends on B (rmeta). B has a build
# script whose build-dependency is C. Doc units: docA, docB.
UNITS = [
    unit("C", "rustc", "registry", 1.0),
    unit("bsB", "rustc", "registry", 2.0, externs=["C"], crate="build_script_build"),
    unit("B", "rustc", "registry", 4.0),
    unit("A", "rustc", "registry", 8.0, externs=["B"]),
    unit("docB", "rustdoc", "registry", 0.5, refs=0.25, self_key="B"),
    unit("docA", "rustdoc", "registry", 0.5, externs=["B"], refs=0.25, self_key="A"),
    unit("root", "rustc", "private", 100.0, externs=["A"]),
    unit("docroot", "rustdoc", "private", 100.0, externs=["A"]),
]


class WorkTests(unittest.TestCase):
    def setUp(self):
        self.run = {"summary": {"units": UNITS}, "build_script_wall_s": 0.5}
        self.graph = analyze.RunGraph(self.run)

    def test_baseline_excludes_private_units(self):
        w = analyze.work(self.run, self.graph, set())
        # rustc C+bsB+B+A = 15, build-script run 0.5, docs 1.0
        self.assertAlmostEqual(w["declaration"]["base_cpu_s"], 16.5)
        self.assertAlmostEqual(w["references"]["base_cpu_s"], 16.0)

    def test_full_coverage_still_pays_context_establishment(self):
        w = analyze.work(self.run, self.graph, {"docA", "docB"})
        # Build script compile (2) + its build-dependency C (1) + run (0.5).
        self.assertAlmostEqual(w["context_establishment_cpu_s"], 3.5)
        self.assertAlmostEqual(w["declaration"]["reuse_cpu_s"], 3.5)
        self.assertAlmostEqual(w["declaration"]["avoided_cpu_s"], 13.0)

    def test_uncovered_unit_pays_its_rmeta_closure(self):
        w = analyze.work(self.run, self.graph, {"docB"})
        # docA fallback: its rustdoc (0.5) + rmeta of B (4); context 3.5.
        self.assertAlmostEqual(w["declaration"]["reuse_cpu_s"], 8.0)
        self.assertEqual(w["fallback_units"], 1)

    def test_reference_scope_is_dependents_of_defining_unit(self):
        scope = {u["key"] for u in self.graph.dependents_scope("B")}
        self.assertEqual(scope, {"docA", "docB"})
        self.assertEqual({u["key"] for u in self.graph.dependents_scope("A")}, {"docA"})


class AnswerTests(unittest.TestCase):
    FACTS = {
        "k1": {"declarations": {"a::X|struct": {"path": "a::X"}},
               "exports": {"a::Xylo|fn": {"path": "a::Xylo", "kind": "fn"},
                           "a::Y|fn": {"path": "a::Y", "kind": "fn"}},
               "references": [{"file": "f.rs", "line": 1, "col": 0, "len": 1, "target": "T"}]},
        "k2": {"declarations": {}, "exports": {"b::Xen|fn": {"path": "b::Xen", "kind": "fn"}},
               "references": [{"file": "g.rs", "line": 2, "col": 3, "len": 1, "target": "T"},
                              {"file": "g.rs", "line": 3, "col": 3, "len": 1, "target": "U"}]},
    }

    def test_operations(self):
        scope = [{"key": "k1", "crate": "a"}, {"key": "k2", "crate": "b"}]
        get = self.FACTS.__getitem__
        self.assertEqual(analyze.answer("declaration", ("k1", "a::X|struct"), scope, get),
                         {"path": "a::X"})
        self.assertEqual(analyze.answer("prefix", "X", scope, get),
                         [("a", "a::Xylo", "fn"), ("b", "b::Xen", "fn")])
        self.assertEqual(analyze.answer("references", "T", scope, get),
                         [("a", "f.rs", 1, 0, 1), ("b", "g.rs", 2, 3, 1)])


if __name__ == "__main__":
    unittest.main()
