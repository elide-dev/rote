"""Invariance and cause attribution against hand-computed expectations."""

import unittest

from rote10 import core
from rote10.core import Dim

R = "r"  # raw/slot placeholders: equal strings are equal bytes


def ctx(**kw):
    return kw


class Classify(unittest.TestCase):
    def test_invariant(self):
        self.assertEqual(core.classify([("a", "A"), ("a", "A")]), core.INVARIANT)

    def test_slot_invariant(self):
        # raw differs only in the dependency release; slot form equal
        self.assertEqual(core.classify([("dep@1", "dep@*"), ("dep@2", "dep@*")]),
                         core.SLOT_INVARIANT)

    def test_absent_somewhere_is_varying(self):
        self.assertIsNone(core.classify([("a", "A"), None]))

    def test_slot_differs_is_varying(self):
        self.assertIsNone(core.classify([("a", "A"), ("b", "B")]))


class Attribute(unittest.TestCase):
    DIMS = [Dim("features", "condition"), Dim("target", "condition"),
            Dim("dep", "dependency")]

    def test_single_dimension(self):
        # Present exactly on x86. Two x86 contexts differ in features, so the
        # target test is informative; features and dep are inconsistent.
        ctxs = [ctx(features="a", target="x86", dep="1"), ctx(features="b", target="x86", dep="2"),
                ctx(features="a", target="arm", dep="1")]
        values = ["P", "P", None]
        self.assertEqual(core.attribute(values, self.DIMS, ctxs),
                         ("condition", "target", False))

    def test_coarsest_wins_and_ambiguity(self):
        # target and dep both split {c0,c1} from {c2,c3} and are informative
        # (each class mixes other inputs). Same class count (2): priority picks
        # target; dep is another category with equal coarseness -> ambiguous.
        ctxs = [ctx(features="a", target="x86", dep="1"), ctx(features="b", target="x86", dep="1"),
                ctx(features="a", target="arm", dep="2"), ctx(features="b", target="arm", dep="2")]
        values = ["P", "P", None, None]
        self.assertEqual(core.attribute(values, self.DIMS, ctxs),
                         ("condition", "target", True))

    def test_identical_inputs_different_facts_unexplained(self):
        ctxs = [ctx(features="a", target="x86", dep="1"), ctx(features="a", target="x86", dep="1")]
        self.assertEqual(core.attribute(["P", None], self.DIMS, ctxs)[0], core.UNEXPLAINED)

    def test_vacuous_dimension_is_not_evidence(self):
        # Two contexts differing in everything: every dimension is consistent
        # but no class mixes different inputs; condition and dependency both
        # remain consistent -> confounded.
        ctxs = [ctx(features="a", target="x86", dep="1"), ctx(features="b", target="arm", dep="2")]
        cat, label, _ = core.attribute(["P", None], self.DIMS, ctxs)
        self.assertEqual(cat, core.CONFOUNDED)
        self.assertEqual(label, "consistent with condition | dependency")

    def test_elimination(self):
        # c0/c1 equal dep, different values -> dependency is inconsistent; the
        # condition dims together are consistent but never informative.
        ctxs = [ctx(features="a", target="x86", dep="1"), ctx(features="b", target="arm", dep="1")]
        self.assertEqual(core.attribute(["P", None], self.DIMS, ctxs),
                         ("condition", "by elimination", False))

    def test_pair(self):
        # Present only on (features=b, target=x86); neither alone is
        # consistent. The pair is informative: class (a, x86) holds two
        # contexts with different dep.
        ctxs = [ctx(features="a", target="x86", dep="1"), ctx(features="a", target="x86", dep="2"),
                ctx(features="b", target="x86", dep="1"), ctx(features="b", target="arm", dep="1")]
        values = [None, None, "P", None]
        self.assertEqual(core.attribute(values, self.DIMS, ctxs, pairs=[("features", "target")]),
                         ("condition", "features x target", False))

    def test_fallback_side(self):
        # Only the consumer/producer side separates the values; the consumer
        # class mixes two feature sets, so the test is informative.
        ctxs = [ctx(features="a", target="x86", dep="1", side="c"),
                ctx(features="a", target="x86", dep="1", side="p"),
                ctx(features="a", target="x86", dep="1", side="p"),
                ctx(features="b", target="x86", dep="1", side="c")]
        values = ["P", None, None, "P"]
        self.assertEqual(core.attribute(values, self.DIMS, ctxs, fallback=["side"]),
                         ("other", "side", False))


class FactorRelease(unittest.TestCase):
    def test_counts(self):
        dims = [Dim("target", "condition")]
        contexts = [ctx(target="x86", other="1"), ctx(target="x86", other="2"),
                    ctx(target="arm", other="1")]
        per = [
            {"declarations": {"a": ("1", "1"), "b": ("d@1", "d@*"), "c": ("x", "x")}},
            {"declarations": {"a": ("1", "1"), "b": ("d@2", "d@*"), "c": ("x", "x")}},
            {"declarations": {"a": ("1", "1"), "b": ("d@3", "d@*"), "e": ("y", "y")}},
        ]
        seen = []
        stats = core.factor_release(per, dims, contexts, fallback=["other"],
                                    on_fact=lambda *a: seen.append(a[:5]))
        s = stats["declarations"]
        # a invariant; b slot-invariant; c present on x86 only; e on arm only
        self.assertEqual((s.identities, s.invariant, s.slot_invariant), (4, 1, 1, ))
        self.assertEqual(s.categories["condition"], 2)
        self.assertEqual(s.presence_only, 2)
        self.assertEqual(len(seen), 4)

    def test_part_missing_in_one_context_is_skipped(self):
        per = [{"references": {"s>t": ("t", "t")}}, {"references": None}]
        stats = core.factor_release([{k: v for k, v in p.items() if v is not None} for p in per],
                                    [Dim("target", "condition")],
                                    [ctx(target="a"), ctx(target="b")])
        self.assertNotIn("references", stats)


class Gate(unittest.TestCase):
    def test_gate(self):
        s = core.PartStats()
        s.identities, s.invariant, s.slot_invariant = 100, 85, 6
        s.categories.update({"condition": 8, "generated": 1})
        g = core.gate(s, {"condition"}, 0.90, 0.95)
        self.assertAlmostEqual(g["invariant_share"], 0.91)
        self.assertAlmostEqual(g["explained_share"], 8 / 9)
        self.assertFalse(g["pass"])
        s.categories = core.Counter({"condition": 9})
        self.assertTrue(core.gate(s, {"condition"}, 0.90, 0.95)["pass"])

    def test_empty_part(self):
        self.assertIsNone(core.gate(core.PartStats(), set(), 0.9, 0.95)["pass"])


if __name__ == "__main__":
    unittest.main()
