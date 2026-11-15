"""The evolution sequence on fixtures: hand-computed answers, the full table, controls,
and clean/incremental agreement of the discovery index."""

import unittest

from rote08 import fixtures as fx, queries
from rote08.client import Answer, Query
from rote08.deploy import Discovery
from rote08.matrix import Run
from rote08.oracle import load_matrix
from rote08.sources import SCHEME
from rote08.support import Policy

KA, KB, KC, SA, SB = fx.KA, fx.KB, fx.KC, fx.SA, fx.SB
QCFG = {"declaration": 40, "prefix": 12, "references": 12, "refs_to_decl": 12}


def make_run(qs=None):
    us = fx.units()
    bs = fx.by_self(us)
    if qs is None:
        qs, _ = queries.make(us, fx.VIEWS, QCFG, 7, bs)
    return Run(us, bs, load_matrix(), Policy.load(), qs, SCHEME, fx.TC), us


def q(op, labels, *args):
    us = fx.units()
    return Query(op, queries.scope(us, labels), args)


def rec(label, key):
    return dict(fx.FACTS[label]["declarations"][key])


# (snapshot, client, query, expected Answer), all written out by hand. Scope answers
# are compared in their canonical (sorted) order.
HAND = [
    ("S1", "C1", q("declaration", [KA], "alpha::f|function"),
     Answer("complete", rec(KA, "alpha::f|function"), {})),
    ("S1", "C1", q("declaration", [KA], "alpha::nope|function"), Answer("complete", None, {})),
    ("S1", "C1", q("refs-to-decl", [KA], SB, "beta::Thing|struct"),
     Answer("refused", None, {"*": ("operation",)})),
    ("S1", "C1", q("prefix", [KA, KB], "Th"),
     Answer("incomplete", [(KB, "beta::Thing|struct")], {KB: ("unresolved-exports",)})),
    ("S1", "C2", q("refs-to-decl", [KA, KB], SB, "beta::Thing|struct"),
     Answer("refused", None, {KA: ("capability",), KB: ("capability",)})),
    ("S1", "C3", q("declaration", [KA], "alpha::g|function"),
     Answer("refused", None, {KA: ("schema",)})),
    ("S1", "C3", q("prefix", [KA], "g"), Answer("complete", [(KA, "alpha::g|function")], {})),
    # beta: v2 without annotation. C2 falls back to v1; C3 cannot.
    ("S2", "C2", q("declaration", [KB], "beta::make|function"),
     Answer("complete", rec(KB, "beta::make|function"), {})),
    ("S2", "C3", q("declaration", [KB], "beta::make|function"),
     Answer("refused", None, {KB: ("annotation", "schema")})),
    # alpha: v2 with the annotation; the moved field comes back from the layer.
    ("S2", "C3", q("declaration", [KA], "alpha::f|function"),
     Answer("complete", rec(KA, "alpha::f|function"), {})),
    ("S3", "C2", q("refs-to-decl", [KA, KB, KC], SB, "beta::Thing|struct"),
     Answer("complete", [(KA, "src/lib.rs", 5, 4, 5), (KB, "src/lib.rs", 2, 1, 5),
                         (KC, "src/main.rs", 2, 0, 5)], {})),
    ("S3", "C3", q("refs-to-decl", [KA, KB, KC], SA, "alpha::f|function"),
     Answer("complete", [(KA, "src/lib.rs", 7, 2, 1)], {})),
    ("S3", "C3", q("refs-to-decl", [KA, KB, KC], SA, "alpha::g|function"),
     Answer("complete", [(KC, "src/main.rs", 1, 0, 5)], {})),
    ("S4", "C1", q("references", [KA, KB, KC], SB),
     Answer("incomplete", [(KA, "src/lib.rs", 5, 4, 5), (KA, "src/lib.rs", 6, 8, 4),
                           (KB, "src/lib.rs", 2, 1, 5)], {KC: ("withdrawn",)})),
    ("S4", "C2", q("refs-to-decl", [KB], SB, "beta::Thing|struct"),
     Answer("refused", None, {KB: ("capability", "withdrawn")})),
    ("S4", "C3", q("declaration", [KB], "beta::Thing|struct"),
     Answer("refused", None, {KB: ("schema", "withdrawn")})),
    ("S5", "C2", q("declaration", [KA], "alpha::f|function"),
     Answer("complete", rec(KA, "alpha::f|function"), {})),
    ("S5", "C3", q("declaration", [KA], "alpha::f|function"),
     Answer("refused", None, {KA: ("schema", "withdrawn")})),
    ("S6", "C1", q("declaration", [KA], "alpha::g|function"),
     Answer("refused", None, {KA: ("retired", "schema", "withdrawn")})),
    ("S6", "C1", q("prefix", [KA], "g"), Answer("complete", [(KA, "alpha::g|function")], {})),
    ("S6", "C3", q("declaration", [KC], "gamma::h|function"),
     Answer("refused", None, {KC: ("withdrawn",)})),
    ("S7", "C1", q("prefix", [KA], "g"),
     Answer("refused", None, {KA: ("algorithm", "retired", "withdrawn")})),
    ("S7", "C2", q("declaration", [KA], "alpha::f|function"),
     Answer("complete", rec(KA, "alpha::f|function"), {})),
    ("S7", "C3", q("prefix", [KA, KB], "ma"),
     Answer("incomplete", [(KB, "beta::make|function")], {KB: ("unresolved-exports",)})),
]


class HandComputed(unittest.TestCase):
    def test_hand_computed_answers(self):
        run, _ = make_run(qs=[])
        seen = []

        def check(name, _):
            for snap, client, query, want in HAND:
                if snap != name:
                    continue
                c = run.clients[client]
                got = run.evaluator.evaluate(c, query, run.disc)
                with self.subTest(snap=snap, client=client, op=query.op, args=query.args):
                    value = sorted(want.value) if isinstance(want.value, list) else want.value
                    self.assertEqual((got.status, got.value, got.reasons),
                                     (want.status, value, want.reasons))
                seen.append(snap)
        run.drive(fx.SETS, batch=2, on_snapshot=check)
        self.assertEqual(len(seen), len(HAND))
        self.assertEqual(run.integrity, [])

    def test_naive_control_renders_moved_field_as_absent(self):
        run, _ = make_run(qs=[])
        got = {}

        def check(name, _):
            if name == "S2":
                got["naive"] = run.evaluator.evaluate(
                    run.controls["naive"], q("declaration", [KB], "beta::make|function"), run.disc)
            if name == "S4":
                got["withdrawn"] = run.evaluator.evaluate(
                    run.controls["naive"], q("declaration", [KC], "gamma::h|function"), run.disc)
        run.drive(fx.SETS, batch=2, on_snapshot=check)
        self.assertEqual(got["naive"].status, "complete")
        self.assertIsNone(got["naive"].value["deprecation"])   # truth: DEP_MAKE
        self.assertEqual((got["withdrawn"].status, got["withdrawn"].value), ("complete", None))


class FullTable(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r, _ = make_run()
        cls.r.drive(fx.SETS, batch=2)

    def test_no_integrity_failures(self):
        self.assertEqual(self.r.integrity, [])
        self.assertEqual(sum(t["index_mismatches"] for t in self.r.transitions), 0)

    def test_every_cell_matches_the_table(self):
        for snap, res in self.r.snapshots.items():
            for client, r in res["clients"].items():
                with self.subTest(snap=snap, client=client):
                    self.assertEqual(r["failures"], 0, r["examples"])

    def test_every_table_cell_is_exercised(self):
        cats = {s: set(res["categories"]) for s, res in self.r.snapshots.items()}
        for client, snap, cat, _ in self.r.expect.cells():
            if cat != "*":
                with self.subTest(client=client, snap=snap, cat=cat):
                    self.assertIn(cat, cats[snap])

    def test_naive_control_is_caught(self):
        caught = {s: r["controls"]["naive"]["caught"] for s, r in self.r.snapshots.items()}
        self.assertTrue(all(n > 0 for n in caught.values()), caught)
        s2 = self.r.snapshots["S2"]["controls"]["naive"]["silent_wrong"]
        self.assertGreater(s2.get("declaration", 0), 0)

    def test_expected_policy_refusals_happened(self):
        refused = [r for t in self.r.transitions for r in t["refused"]]
        self.assertIn("retire:support-window", refused)
        self.assertEqual(refused.count("publish:withdrawn"), 1)     # gamma's late replay
        self.assertIn("duplicate", [t["status"] for t in self.r.transitions])


class IncrementalPower(unittest.TestCase):
    def test_broken_incremental_index_is_caught(self):
        def forgetful(disc, delta):
            # Known-unsound: ignores lifecycle changes that are not publications.
            delta.changed = {v for v in delta.changed if disc.inv.state[v] == "active"}
            return Discovery.update(disc, delta)
        run, _ = make_run(qs=[])
        run.drive(fx.SETS, batch=2, mutate_update=forgetful)
        self.assertTrue(any("incremental index differs" in m for m in run.integrity))


if __name__ == "__main__":
    unittest.main()
