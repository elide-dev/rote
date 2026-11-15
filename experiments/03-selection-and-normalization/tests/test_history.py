"""History independence (PROOF-5, REUSE-5): order, increments and withdrawals."""

import random
import unittest

from rote03 import fixtures, query
from rote03.fixtures import Catalog
from rote03.model import MISSING
from rote03.oracle import Oracle
from rote03.tree import MemStore, Reader

from .common import PROFILE, hand, normalizer, sel


def replay(src, records, closure, order, trust, extra=(), seed=0, final_status=None):
    """Admit `order` one layer at a time, interleaving add+withdraw of `extra` layers."""
    rng = random.Random(seed)
    norm = normalizer(src)
    out = norm.out
    shown, status = [], {}
    n = norm.clean(sel([], closure=closure, trust=trust))
    pending = list(extra)
    for rec in order:
        shown.append(rec)
        n = norm.update(n, sel(shown, closure=closure, trust=trust, status=status))
        if pending and rng.random() < 0.5:
            e = pending.pop()
            shown.append(e)
            n = norm.update(n, sel(shown, closure=closure, trust=trust, status=status))
            status[e["layer"]] = "withdrawn"
            n = norm.update(n, sel(shown, closure=closure, trust=trust, status=status))
    for e in pending:
        shown.append(e)
        status[e["layer"]] = "withdrawn"
    status.update(final_status or {})
    final = sel(shown, closure=closure, trust=trust, status=status)
    n = norm.update(n, final)
    assert n.store is out
    return n, final


class HandHistoryTest(unittest.TestCase):
    def setUp(self):
        self.src, self.cat, self.status = hand()
        self.final = sel(self.cat.records, status=self.status)
        self.clean = normalizer(self.src).clean(self.final)

    def test_permuted_incremental_histories_reach_the_clean_root(self):
        withdrawn = [r for r in self.cat.records if r["layer"] in self.status]
        rest = [r for r in self.cat.records if r["layer"] not in self.status]
        for seed in range(25):
            order = list(rest)
            random.Random(seed).shuffle(order)
            n, final = replay(self.src, self.cat.records, fixtures.CLOSURE, order,
                              fixtures.TRUST, extra=withdrawn, seed=seed)
            self.assertEqual(final.root, self.final.root)
            self.assertEqual(n.root, self.clean.root, f"seed {seed}")

    def test_clean_in_any_catalog_order(self):
        for seed in range(10):
            recs = list(self.cat.records)
            random.Random(seed).shuffle(recs)
            self.assertEqual(normalizer(self.src).clean(sel(recs, status=self.status)).root,
                             self.clean.root)

    def test_withdrawing_a_duplicate_layer_changes_nothing(self):
        p3 = self.cat.find("P3", "inst-a1")["layer"]
        s = sel(self.cat.records, status={**self.status, p3: "withdrawn"})
        self.assertNotEqual(s.root, self.final.root)
        n = normalizer(self.src, out=self.clean.store).update(self.clean, s)
        self.assertEqual(n.root, self.clean.root)
        self.assertEqual(n.stats["instances_changed"], 0)
        self.assertEqual(n.stats["encoded_leaf"], 0)

    def test_withdrawing_a_sole_layer_reports_missing(self):
        c = self.cat.find("P1", "inst-c")["layer"]
        s = sel(self.cat.records, status={**self.status, c: "withdrawn"})
        n = normalizer(self.src, out=self.clean.store).update(self.clean, s)
        self.assertEqual(n.root, normalizer(self.src).clean(s).root)
        self.assertNotEqual(n.root, self.clean.root)
        a = query.run(query.NormalizedView(n), Reader(n.store, PROFILE), "decl",
                      ("inst-c", "c::fold|fn"))
        self.assertEqual((a["coverage"], a["proven_empty"], a["interpretable"]),
                         (MISSING, False, False))


class SyntheticTest(unittest.TestCase):
    """Seeded extremes: many leaves, routing levels, overlap, duplicates, conflicts."""

    def test_answers_and_histories(self):
        for seed in (11, 12):
            closure, entries = fixtures.synthetic(seed)
            src = MemStore()
            cat = Catalog(PROFILE, src)
            for producer, inst, facts in entries:
                cat.add(producer, inst, facts)
            trust = {"producers": "*"}
            final = sel(cat.records, closure=closure, trust=trust)
            clean = normalizer(src).clean(final)
            self.assertGreater(clean.flat["ref"].desc["count"], 5000)
            self.assertGreater(len(clean.flat["ref"].groups), 2)
            self.assertGreater(sum(clean.conflicts.values()), 0)
            # History: random order, the last few layers added then withdrawn.
            order = list(cat.records)
            random.Random(seed).shuffle(order)
            extra = order[-3:]
            n, fin = replay(src, cat.records, closure, order[:-3], trust, extra=extra, seed=seed)
            self.assertEqual(n.root, normalizer(src).clean(fin).root)
            # Answers: lazy == normalized == oracle.
            oracle = Oracle(closure, cat.admitted_facts(final))
            lazy, norm = query.LazyView(final), query.NormalizedView(clean)
            rng = random.Random(seed)
            some = [f for _, _, f in entries]
            qs = []
            for _ in range(40):
                inst = rng.choice(closure)
                f = rng.choice(some)
                key = rng.choice(sorted(f["declarations"]))
                qs.append(("decl", (inst, key)))
                qs.append(("prefix", (key.split("|")[0].rsplit("::", 1)[-1][:rng.randint(1, 3)],)))
                refs = f["references"] or [{"target": "T:none"}]
                qs.append(("refs", (rng.choice(refs)["target"],)))
            for op, args in qs:
                o = query.comparable(oracle.run(op, args))
                self.assertEqual(query.comparable(query.run(lazy, Reader(src, PROFILE), op, args)),
                                 o, f"lazy {op}{args}")
                self.assertEqual(query.comparable(query.run(norm, Reader(clean.store, PROFILE),
                                                            op, args)), o,
                                 f"normalized {op}{args}")


if __name__ == "__main__":
    unittest.main()
