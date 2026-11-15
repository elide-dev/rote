import random
import unittest

from rote03 import fixtures, query
from rote03.select import (EXCLUDED_POLICY, EXCLUDED_UNSUPPORTED, EXCLUDED_UNTRUSTED,
                           instance_inputs)
from rote03.tree import Reader

from .common import PROFILE, LoggingStore, hand, normalizer, sel


class SelectionTest(unittest.TestCase):
    def setUp(self):
        self.src, self.cat, self.status = hand()
        self.find = self.cat.find

    def test_exclusions_and_reasons(self):
        s = sel(self.cat.records, status=self.status)
        got = {(e["instance"], e["reason"]) for e in s.excluded}
        self.assertEqual(got, {("inst-a2", "withdrawn"), ("inst-d", EXCLUDED_UNSUPPORTED),
                               ("inst-e", EXCLUDED_UNTRUSTED)})
        self.assertEqual(
            {(r["producer"], r["instance"]) for r in s.admitted},
            {("P1", "inst-a1"), ("P2", "inst-a1"), ("P3", "inst-a1"), ("P1", "inst-a2"),
             ("P1", "inst-b"), ("P2", "inst-b"), ("P1", "inst-c")})
        # P1 and P3 publish equal a1 facts: one source root, read once.
        self.assertEqual(len(instance_inputs(s)["inst-a1"]), 2)

    def test_descriptor_is_canonical(self):
        base = sel(self.cat.records, status=self.status)
        rng = random.Random(3)
        for _ in range(10):
            recs = list(self.cat.records) + rng.sample(self.cat.records, 3)  # duplicates
            rng.shuffle(recs)
            self.assertEqual(sel(recs, status=self.status).root, base.root)

    def test_selection_root_binds_policy_and_layers(self):
        base = sel(self.cat.records, status=self.status)
        first = sel(self.cat.records, status=self.status, policy="first")
        other_trust = sel(self.cat.records, status=self.status,
                          trust={"producers": ["P1", "P2", "P3", "P4"]})
        self.assertEqual(len({base.root, first.root, other_trust.root}), 3)
        self.assertIn(EXCLUDED_POLICY, {e["reason"] for e in first.excluded})

    def test_excluded_layers_are_never_read(self):
        s = sel(self.cat.records, status=self.status)
        logged = LoggingStore(self.src)
        n = normalizer(logged).clean(s)
        lazy = query.LazyView(s)
        for op, args in [("prefix", ("f",)), ("refs", ("T:a::f",)), ("decl", ("inst-d", "d::x|fn")),
                         ("decl", ("inst-e", "e::fx|fn"))]:
            query.run(lazy, Reader(logged, PROFILE), op, args)
        excluded_roots = {self.find("P1", "inst-d")["source_root"],
                          self.find("mallory", "inst-e")["source_root"]}
        self.assertFalse(excluded_roots & set(logged.reads))
        self.assertTrue(n.root)


if __name__ == "__main__":
    unittest.main()
