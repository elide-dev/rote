"""Unit tests on hand fixtures (no 00 facts, no sibling build outputs needed).

Expected values are written by hand. The real-data end-to-end subset runs in
`python -m rote09 check` after these.
"""

import unittest
from collections import Counter
from types import SimpleNamespace

from rote09 import ext, lifecycle, report, serve, store

ext.install()
from rote02.cut import Rule  # noqa: E402
from rote06 import leaf  # noqa: E402
import rote03.model as model  # noqa: E402


def unit(key, kind="registry", facts=True):
    return {"key": key, "package": {"kind": kind}, "facts": "x" if facts else None}


class Gate(unittest.TestCase):
    """serve.Pilot.reason: the per-unit serve/refuse rule."""

    def setUp(self):
        p = object.__new__(serve.Pilot)
        p.model = model
        p.st = {"units": {
            "a": {"ref_cov": "complete", "export": [0], "export_cov": "complete"},
            "b": {"ref_cov": "not-analyzed", "export": [1], "export_cov": "complete"},
            "c": {"ref_cov": "refused-over-cap", "export": None,
                  "export_cov": "refused-over-cap"},
        }}
        self.p = p
        self.v = {"stored": {"a", "b", "c", "w"}, "usable": {"a", "b", "c"},
                  "excluded": {"w": "trust:withdrawn"}}

    def r(self, u, op):
        return self.p.reason(self.v, u, op)

    def test_served(self):
        for op in serve.OPS:
            self.assertIsNone(self.r(unit("a"), op))

    def test_refused_artifact_and_missing_variant(self):
        self.assertEqual(self.r(unit("a", kind="path"), "declaration"), "refused-artifact")
        self.assertEqual(self.r(unit("a", facts=False), "declaration"), "refused-artifact")
        self.assertEqual(self.r(unit("zz"), "declaration"), "missing-variant")

    def test_trust_exclusion_is_the_reason(self):
        self.assertEqual(self.r(unit("w"), "prefix"), "trust:withdrawn")

    def test_not_analyzed_references_are_unsupported_not_empty(self):
        self.assertEqual(self.r(unit("b"), "references"), "unsupported:references-not-analyzed")
        self.assertIsNone(self.r(unit("b"), "prefix"))
        self.assertIsNone(self.r(unit("b"), "declaration"))

    def test_over_cap_facets_are_refused(self):
        self.assertEqual(self.r(unit("c"), "references"), "refused:refused-over-cap")
        self.assertEqual(self.r(unit("c"), "prefix"), "refused:refused-over-cap")


class Leaves(unittest.TestCase):
    RULE = {"rule": "byte-aware", "bits": 5, "min_bytes": 4096, "max_bytes": 32768,
            "max_records": 1024}

    def rows(self, n):
        return leaf.ref_rows_sorted([(f"src/f{i % 7}.rs", i + 1, i % 80, 1 + i % 9,
                                      f"t{i % 13}") for i in range(n)])

    def test_cut_is_deterministic_and_covers_every_row(self):
        rows = self.rows(5000)
        a = store.cut_leaves(rows, "RefLeaf", Rule(self.RULE), 262144, leaf)
        b = store.cut_leaves(list(rows), "RefLeaf", Rule(self.RULE), 262144, leaf)
        self.assertEqual([x[0] for x in a], [x[0] for x in b])
        self.assertEqual(sum(n for _, n in a), 5000)
        self.assertGreater(len(a), 1)
        self.assertTrue(all(n <= 1024 for _, n in a))

    def test_empty_facet_is_one_present_empty_leaf(self):
        out = store.cut_leaves([], "RefLeaf", Rule(self.RULE), 262144, leaf)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0][1], 0)

    def test_over_cap_is_refused_not_truncated(self):
        rows = [("src/a.rs", 1, 1, 1, "x" * 5000)]
        with self.assertRaises(ValueError):
            store.cut_leaves(rows, "RefLeaf", Rule(self.RULE), 1024, leaf)


class Counts(unittest.TestCase):
    def test_rows_without_roots_are_not_counted_as_served(self):
        rows = [{"status": "served", "scope": 0, "reason": None},
                {"status": "served-stale", "scope": 2, "reason": None},
                {"status": "fallback", "scope": 1, "reason": "trust:stale-deadline"}]
        c = lifecycle._counts(rows)
        self.assertEqual((c["served"], c["served_stale"], c["fallback"],
                          c["served_without_roots"]), (0, 1, 1, 1))


class Criteria(unittest.TestCase):
    def crit(self, **over):
        base = {"pass": True, "value": 0, "op": "<=", "threshold": 0, "source": "", "note": ""}
        names = report.CORRECTNESS + report.USEFULNESS + ("max_cold_query_p95_ms",
                                                          "min_fresh_share_connected")
        out = {k: dict(base) for k in names}
        for k, v in over.items():
            out[k]["pass"] = v
        return out

    def test_correctness_failure_is_redesign(self):
        d = report.decide(self.crit(required_withdrawn_served=False, min_unit_coverage=False), {})
        self.assertEqual(d["decision"], "redesign")

    def test_usefulness_failure_is_narrow_redesign_not_accept(self):
        d = report.decide(self.crit(min_unit_coverage=False), {})
        self.assertEqual(d["decision"], "narrow/redesign")

    def test_unmeasured_cannot_pass(self):
        d = report.decide(self.crit(min_fresh_share_connected=None), {})
        self.assertEqual(d["decision"], "not accepted (unmeasured criteria)")

    def test_failed_lifecycle_check_is_redesign(self):
        d = report.decide(self.crit(), {"restart_keeps_withdrawal": False})
        self.assertEqual(d["decision"], "redesign")

    def test_all_pass_proceeds(self):
        self.assertEqual(report.decide(self.crit(), {"x": True})["decision"], "proceed")

    def test_percentiles(self):
        self.assertEqual(report.pct([5, 1, 3, 2, 4], 0.5), 3)
        self.assertEqual(report.pct([1, 2, 3, 4, 100], 0.95), 100)
        self.assertIsNone(report.pct([], 0.5))


class Coverage(unittest.TestCase):
    def test_refusals_stay_in_the_denominator(self):
        rows = [{"run": "p/c", "op": "declaration", "status": s, "reason": r, "gate_ns": 0,
                 "cold_ns": 0} for s, r in (("served", None), ("fallback", "missing-variant"),
                                             ("fallback", "trust:withdrawn"),
                                             ("served-stale", None))]
        run = {"run": "p/c", "unit_coverage": 0.5, "trust": {"cpu_s": 0, "bytes": 0},
               "trust_refused": {}, "select_s": 0, "selection_root": "r",
               "selection_bytes": 1, "excluded": Counter(), "decisions": Counter(),
               "fetched": {"tree_bytes": 0, "leaf_zst_bytes": 0},
               "work": {"declaration": {"base_cpu_s": 10.0, "reuse_cpu_s": 8.0,
                                        "avoided_share": 0.2},
                        "context_establishment_share": 0.5}}
        s = report.summarize_mode({"rows": rows, "runs": [run],
                                   "engine": {"answer_mismatches": 0, "failures": 0}})
        self.assertEqual(s["runs"][0]["query_coverage"]["declaration"], 0.5)
        self.assertAlmostEqual(s["runs"][0]["avoided_share"], 0.2)
        self.assertEqual(s["fallback_reasons"], {"missing-variant": 1, "trust:withdrawn": 1})


if __name__ == "__main__":
    unittest.main()
