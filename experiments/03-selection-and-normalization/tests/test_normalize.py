import json
import unittest

from rote03 import fixtures, query
from rote03.model import facet_rows
from rote03.oracle import Oracle
from rote03.tree import MemStore, Reader, encode_rows

from .common import PROFILE, hand, normalizer, sel

# Hand-computed expected answers for the HAND fixture under the default policy.
EXPECTED = [
    (("decl", ("inst-a1", "a::foo|struct")),
     {"rows": [{"kind": "struct", "sig": "struct foo"}, {"kind": "struct", "sig": "struct foo<T>"}],
      "conflict": True, "complete": True, "proven_empty": False, "interpretable": True}),
    (("decl", ("inst-a1", "a::f|fn")),
     {"rows": [{"kind": "fn", "sig": "fn f()"}], "conflict": False, "complete": True}),
    (("decl", ("inst-a1", "a::g|fn")),            # only P2 has it: overlap is a union
     {"rows": [{"kind": "fn", "sig": "fn g()"}], "conflict": False}),
    (("decl", ("inst-a2", "a::f|fn")),            # distinct instance, same local key
     {"rows": [{"kind": "fn", "sig": "fn f(x: u8)"}], "conflict": False}),
    (("decl", ("inst-b", "b::Even|fn")),          # cyclic group, locals resolved
     {"rows": [{"kind": "fn", "calls": {"$ref": "b::Odd|fn"}}], "conflict": False}),
    (("decl", ("inst-b", "b::Odd|fn")),
     {"rows": [{"kind": "fn", "calls": {"$ref": "b::Even|fn"}}], "conflict": False}),
    (("decl", ("inst-a1", "a::zzz|fn")),          # complete and empty: proven empty
     {"rows": [], "presence": "absent", "complete": True, "proven_empty": True}),
    (("decl", ("inst-d", "d::x|fn")),             # unsupported schema: not empty, unknown
     {"rows": [], "complete": False, "proven_empty": False, "interpretable": False,
      "coverage": "missing"}),
    (("decl", ("inst-e", "e::fx|fn")),            # untrusted producer
     {"rows": [], "proven_empty": False, "interpretable": False}),
    (("prefix", ("f",)),
     {"rows": [["inst-a1", "a::fob|fn"], ["inst-a1", "a::foo|struct"], ["inst-a1", "a::f|fn"],
               ["inst-a2", "a::f|fn"], ["inst-c", "c::fold|fn"]],
      "complete": False, "coverage": "partial"}),
    (("prefix", ("Ev",)), {"rows": [["inst-b", "b::Even|fn"]], "complete": False}),
    (("prefix", ("q",)), {"rows": [], "proven_empty": False}),   # d, e missing
    (("refs", ("T:a::f",)),          # e's occurrence is untrusted; a1's duplicate collapses
     {"rows": [["inst-a1", "lib.rs", 1, 4, 1], ["inst-a2", "lib.rs", 1, 4, 1]],
      "complete": False, "coverage": "partial"}),
    (("refs", ("T:a::g",)), {"rows": [["inst-a1", "main.rs", 3, 1, 1]]}),
]


class NormalizeTest(unittest.TestCase):
    def setUp(self):
        self.src, self.cat, self.status = hand()
        self.s = sel(self.cat.records, status=self.status)
        self.n = normalizer(self.src).clean(self.s)

    def engines(self, s, n):
        return [query.LazyView(s), query.NormalizedView(n)]

    def test_hand_answers(self):
        oracle = Oracle(self.s.closure, self.cat.admitted_facts(self.s))
        lazy, norm = self.engines(self.s, self.n)
        for (op, args), want in EXPECTED:
            o = oracle.run(op, args)
            a = query.run(lazy, Reader(self.src, PROFILE), op, args)
            b = query.run(norm, Reader(self.n.store, PROFILE), op, args)
            for k, v in want.items():
                self.assertEqual(o[k], v, f"oracle {op}{args} {k}")
            self.assertEqual(query.comparable(a), query.comparable(o), f"lazy {op}{args}")
            self.assertEqual(query.comparable(b), query.comparable(o), f"normalized {op}{args}")
            self.assertEqual(a["view"], self.s.root)
            self.assertEqual(b["view"], self.n.root)

    def test_conflict_count(self):
        self.assertEqual(sum(self.n.conflicts.values()), 1)

    def test_cyclic_locals_numbered_differently_converge(self):
        only = lambda p: sel([r for r in self.cat.records  # noqa: E731
                              if r["instance"] != "inst-b" or r["producer"] == p],
                             status=self.status)
        s1, s2 = only("P1"), only("P2")
        self.assertNotEqual(s1.root, s2.root)
        self.assertNotEqual(self.cat.find("P1", "inst-b")["source_root"],
                            self.cat.find("P2", "inst-b")["source_root"])
        r1 = normalizer(self.src).clean(s1).root
        self.assertEqual(r1, normalizer(self.src).clean(s2).root)
        self.assertEqual(r1, self.n.root)     # both together: no conflict, same facts

    def test_different_selections_of_equal_facts_converge(self):
        trust = {"producers": ["P1", "P3"]}
        first = sel(self.cat.records, status=self.status, trust=trust, policy="first")
        last = sel(self.cat.records, status=self.status, trust=trust, policy="last")
        both = sel(self.cat.records, status=self.status, trust=trust, policy="all")
        self.assertEqual(len({first.root, last.root, both.root}), 3)
        roots = {normalizer(self.src).clean(s).root for s in (first, last, both)}
        self.assertEqual(len(roots), 1)
        self.assertNotEqual(roots, {self.n.root})     # P2's extra facts are gone

    def test_root_excludes_history_trust_and_layers(self):
        """SEL-4: renamed producers and a different trust policy id give the same root."""
        renamed = [{**r, "producer": "Q" + r["producer"]} for r in self.cat.records]
        s2 = sel(renamed, status={}, trust={"producers": ["QP1", "QP2", "QP3"]})
        self.assertNotEqual(s2.root, self.s.root)
        # Q-layers have new ids, so the status map must withdraw a2/QP2 again.
        wd = next(r["layer"] for r in renamed
                  if r["producer"] == "QP2" and r["instance"] == "inst-a2")
        s2 = sel(renamed, status={wd: "withdrawn"}, trust={"producers": ["QP1", "QP2", "QP3"]})
        self.assertEqual(normalizer(self.src).clean(s2).root, self.n.root)
        blob = b"".join(self.n.store.out.objs.values())
        for r in self.cat.records:
            self.assertNotIn(r["layer"].encode(), blob)
        self.assertNotIn(b'"P1"', blob)
        self.assertNotIn(b"trust", blob)

    def test_receipt_names_selection(self):
        rec = json.loads(normalizer(self.src).receipt(self.n, self.s))["normalization-receipt"]
        self.assertEqual(rec["selection_root"], self.s.root)
        self.assertEqual(rec["normalized_root"], self.n.root)
        self.assertEqual(len(rec["exclusions"]), 3)

    def test_region_reuse_equals_renormalization(self):
        """MERKLE-9: a reused source facet root is exactly what re-encoding would give."""
        forced = normalizer(self.src, reuse=False).clean(self.s)
        self.assertEqual(forced.root, self.n.root)
        self.assertGreater(self.n.stats["regions_reused"], 0)
        self.assertEqual(forced.stats["regions_reused"], 0)
        cov, rows = facet_rows(fixtures.A2)["decl"]
        self.assertEqual(encode_rows(PROFILE, MemStore(), "decl", rows, cov).desc,
                         self.n.regions["decl"]["inst-a2"])

    def test_context_is_committed(self):
        other = normalizer(self.src, context="other").clean(self.s)
        self.assertNotEqual(other.root, self.n.root)


if __name__ == "__main__":
    unittest.main()
