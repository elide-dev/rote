"""Convergence with the clean rebuild on hand-checked fixtures.

Expected values are written out from rote04/fixtures.py by hand. Each test
also requires every candidate strategy to equal the clean oracle in every
layer after every transition, with no stale content and no false completeness.
"""

import random
import unittest

from rote04.derive import CANDIDATES, Query, StaleCursor, page
from rote04.fixtures import K, S, catalog, coords, ref
from rote04.harness import drive, seq
from rote04.model import REFS, REFS_RECIPE, RESOLVER_DECL, RESOLVER_UNIT, ChangeSet, Unit

U = catalog()
ALLF = ("declarations", "exports", REFS)
BASE = ("declarations", "exports")
THING = "alpha::Thing|struct"
MAKE = "alpha::make|function"


def admit(*names, facets=ALLF):
    return [("admit", U[n], facets) for n in names]


def setup(resolver=RESOLVER_DECL, refs=True, views=None):
    ops = [("capability", "resolver", resolver)]
    if refs:
        ops.append(("capability", "references", REFS_RECIPE))
    for v, names in (views or {"app": ("a1", "b1", "c1")}).items():
        ops.append(("view", v, tuple(K(n) for n in names)))
    return ops


def Q(view="app", target="a1"):
    return [Query(f"{view}:decl", view, "decl", ("alpha", THING)),
            Query(f"{view}:prefix", view, "prefix", ("Th",)),
            Query(f"{view}:ru", view, "refs-unit", (K(target),)),
            Query(f"{view}:rd", view, "refs-decl", (K(target), THING)),
            Query(f"{view}:rmake", view, "refs-decl", (K(target), MAKE))]


class Base(unittest.TestCase):
    def converge(self, records, policies=CANDIDATES):
        for rec in records:
            for p in policies:
                if rec["current"].get(p):
                    self.assertEqual(sum(rec["mismatch"][p].values()), 0,
                                     f"{p} diverged at {rec['id']}: {rec['mismatch'][p]}")
            for p, a in rec["audit"].items():
                if p in policies or p == "clean":
                    self.assertEqual(a, {"stale": 0, "false_complete": 0}, f"{p} at {rec['id']}")


class LateTarget(Base):
    """A reference resolves after its target appears: no old edge to traverse."""

    def test_late_target(self):
        queries = Q()
        trans = seq(setup(), admit("b1", "c1"), admit("a1"))
        inv, st, recs = drive(trans, queries)
        self.converge(recs)
        d = st["clean"].d
        self.assertEqual(d.bindings[K("b1")][ref("a1", "alpha/struct.Thing.html")],
                         ("bound", K("a1"), "decl:" + THING))
        self.assertEqual(d.bindings[K("b1")][ref("a1", "alpha/fn.make.html")],
                         ("bound", K("a1"), "decl:" + MAKE))
        self.assertEqual(d.bindings[K("c1")][ref("d1", "delta/struct.D.html")],
                         ("unresolved", S("d1")))
        self.assertEqual(d.answers["app:rd"], (tuple(sorted([
            (K("a1"), "decl:" + THING, 1, coords(("lib.rs", 3, 5, 5))),
            (K("b1"), "decl:" + THING, 2, coords(("lib.rs", 1, 12, 5), ("lib.rs", 7, 9, 5)))])), True, ()))
        # Before a1 arrived, the same answer was empty and said why.
        self.assertEqual(recs[1]["mismatch"]["selective"]["answers"], 0)
        # The unsound control misses the new edge, and the oracle catches it.
        self.assertGreater(recs[2]["mismatch"]["old-edges"]["bindings"], 0)
        self.assertGreater(recs[2]["mismatch"]["old-edges"]["answers"], 0)

    def test_before_target_answer(self):
        inv, st, _ = drive(seq(setup(), admit("b1", "c1")), Q())
        d = st["clean"].d
        self.assertEqual(d.bindings[K("b1")][ref("a1", "alpha/struct.Thing.html")], ("unresolved", S("a1")))
        self.assertEqual(d.unresolved[S("a1")], {K("b1")})
        self.assertEqual(d.answers["app:ru"], ((), False, ("missing-units:1", "target-not-served")))


class Withdrawal(Base):
    def test_withdraw_then_late_completion_and_purge(self):
        queries = Q()
        trans = seq(setup(), admit("a1", "b1", "c1"),
                    [("withdraw", U["a1"].pkg)],
                    [("facet", K("a1"), REFS)] + admit("a1"),      # stale completions
                    [("purge", U["a1"].pkg)],
                    admit("a1"))                                    # late replay
        inv, st, recs = drive(trans, queries)
        self.converge(recs, policies=CANDIDATES + ("old-edges",))
        self.assertEqual(recs[3]["refused"], [["facet", K("a1"), "withdrawn"], ["admit", K("a1"), "withdrawn"]])
        self.assertEqual(recs[5]["refused"], [["admit", K("a1"), "purged"]])
        d = st["selective"].d
        self.assertEqual(d.bindings[K("b1")][ref("a1", "alpha/struct.Thing.html")], ("unresolved", S("a1")))
        self.assertEqual(d.answers["app:prefix"], (((K("b1"), "beta::Thing|struct"),), False, ("missing-units:1",)))
        self.assertEqual(d.answers["app:ru"], ((), False, ("missing-units:1", "target-not-served")))
        self.assertNotIn(K("a1"), inv.units)


class Replacement(Base):
    def test_version_bump(self):
        queries = Q() + [
            Query("app:ru2", "app", "refs-unit", (K("a2"),)),
            Query("app:mt", "app", "refs-decl", (K("a2"), "alpha::make_thing|function"))]
        bump = [("remove", K(n)) for n in ("a1", "b1", "c1")] + admit("a2", "b2", "c2") + \
            [("view", "app", (K("a2"), K("b2"), K("c2")))]
        inv, st, recs = drive(seq(setup(), admit("a1", "b1", "c1"), bump), queries)
        self.converge(recs, policies=CANDIDATES + ("old-edges",))
        d = st["unit"].d
        for name in ("refs_to", "bindings", "facts"):
            self.assertNotIn(K("a1"), d.layers()[name])
            self.assertNotIn(K("b1"), d.layers()[name])
        self.assertEqual(d.answers["app:mt"], (((K("b2"), "decl:alpha::make_thing|function", 1,
                                                 coords(("lib.rs", 8, 5, 10))),), True, ()))
        self.assertEqual(d.answers["app:ru"], ((), False, ("target-not-served",)))

    def test_feature_change(self):
        views = {"app": ("a1", "b1", "c1")}
        queries = Q() + [Query("app:ex", "app", "prefix", ("ex",))]
        switch = [("view", "app", (K("a1"), K("b1f"), K("c1f")))]
        inv, st, recs = drive(seq(setup(views=views), admit("a1", "b1", "c1", "b1f", "c1f"), switch), queries)
        self.converge(recs)
        self.assertEqual(st["selective"].d.answers["app:ex"],
                         (((K("b1f"), "beta::extra|function"),), True, ()))
        last = recs[-1]["work"]
        self.assertLessEqual(last["selective"]["answers_recomputed"], last["unit"]["answers_recomputed"])
        # the decl answer for alpha did not depend on beta/gamma: only re-checked
        self.assertEqual(last["selective"]["answers_recomputed"] + last["selective"]["answers_rechecked"],
                         len(queries))

    def test_documentation_only_edit(self):
        views = {"solo": ("a1",)}
        queries = Q("solo")
        edit = [("remove", K("a1"))] + admit("a1d") + [("view", "solo", (K("a1d"),))]
        queries += [Query("solo:rd2", "solo", "refs-decl", (K("a1d"), THING))]
        inv, st, recs = drive(seq(setup(views=views), admit("a1"), edit), queries)
        self.converge(recs)
        d = st["selective"].d
        self.assertEqual(d.answers["solo:decl"],
                         (((K("a1d"), U["a1d"].decls[THING][0]),), True, ()))
        self.assertNotEqual(U["a1d"].decls[THING][0], U["a1"].decls[THING][0])
        self.assertEqual(d.answers["solo:rd2"][0],
                         ((K("a1d"), "decl:" + THING, 1, coords(("lib.rs", 4, 5, 5))),))


class Capability(Base):
    def test_references_backfill(self):
        views = {"app": ("a1", "b1", "c1"), "z": ("z1",)}
        queries = Q() + [Query("z:ru", "z", "refs-unit", (K("z1"),))]
        trans = seq(setup(refs=False, views=views),
                    admit("a1", "b1", "c1", "z1", facets=BASE) + admit("b1"),  # refs refused: no recipe
                    [("capability", "references", REFS_RECIPE)],
                    [("facet", K("a1"), REFS)],
                    [("facet", K("b1"), REFS), ("facet", K("c1"), REFS), ("facet", K("z1"), REFS)])
        inv, st, recs = drive(trans, queries)
        self.converge(recs)
        self.assertEqual(recs[1]["refused"], [["admit", K("b1"), "no-references-recipe"]])
        self.assertEqual(recs[4]["refused"], [["facet", K("z1"), "references-not-producible"]])
        _, st1, _ = drive(trans[:2], queries)
        self.assertEqual(st1["clean"].d.answers["app:ru"], ((), False, ("references-capability-absent",)))
        _, st2, _ = drive(trans[:3], queries)
        self.assertEqual(st2["clean"].d.answers["app:ru"], ((), False, ("references-not-produced:3",)))
        _, st3, _ = drive(trans[:4], queries)
        self.assertEqual(st3["clean"].d.answers["app:ru"],
                         (((K("a1"), "decl:" + THING, 1, coords(("lib.rs", 3, 5, 5))),), False,
                          ("references-not-produced:2",)))
        d = st["clean"].d
        self.assertTrue(d.answers["app:ru"][1])
        self.assertEqual(d.answers["z:ru"], ((), False, ("references-not-produced:1",)))

    def test_resolver_upgrade(self):
        queries = Q()
        trans = seq(setup(resolver=RESOLVER_UNIT), admit("a1", "b1", "c1"),
                    [("capability", "resolver", RESOLVER_DECL)])
        inv, st, recs = drive(trans, queries)
        self.converge(recs)
        _, st1, _ = drive(trans[:2], queries)
        d1 = st1["clean"].d
        self.assertEqual(d1.answers["app:rd"], ((), False, ("unsupported:" + RESOLVER_UNIT,)))
        self.assertIn((K("b1"), "url:alpha/fn.make.html", 1, coords(("lib.rs", 8, 5, 4))),
                      d1.answers["app:ru"][0])
        self.assertEqual(st["selective"].d.answers["app:rmake"],
                         (((K("b1"), "decl:" + MAKE, 1, coords(("lib.rs", 8, 5, 4))),), True, ()))


class Protocol(Base):
    def test_duplicate_gap_stale_conflict(self):
        trans = seq(setup(), admit("a1", "b1"))
        dup = trans[1]
        gap = ChangeSet("g", 9, admit("c1"))
        stale = ChangeSet("s", 0, admit("c1"))
        bad = Unit(K("a1"), S("a1"), U["a1"].package, "alpha", {}, {}, {})
        conflict = ChangeSet("x", 2, [("admit", bad, ALLF)])
        inv, st, recs = drive(trans + [dup, gap, stale, conflict], Q())
        self.converge(recs)
        self.assertEqual([r["status"] for r in recs], ["applied", "applied", "duplicate", "gap", "stale", "applied"])
        self.assertEqual(recs[-1]["refused"], [["admit", K("a1"), "identity-conflict"]])
        self.assertEqual(inv.units[K("a1")].facts_digest, U["a1"].facts_digest)

    def test_interrupted_consumer_reconciles(self):
        trans = seq(setup(), admit("b1", "c1"), admit("a1"), [("withdraw", U["c1"].pkg)])
        inv, st, recs = drive(trans, Q(), interrupt={"t2"})
        self.assertFalse(recs[2]["current"]["selective"])
        self.assertFalse(recs[2]["current"]["unit"])
        self.assertEqual(recs[3]["work"]["selective"]["reconciled"], 1)
        self.assertTrue(recs[3]["current"]["selective"])
        self.converge(recs)

    def test_pagination_cursor_rejected_after_withdrawal(self):
        q = Query("app:ru", "app", "refs-unit", (K("a1"),))
        inv, st, _ = drive(seq(setup(), admit("a1", "b1", "c1")), [q])
        d = st["selective"].d
        rows, complete, _, cursor = page(d, q, None, 1)
        self.assertEqual(len(rows), 1)
        self.assertIsNotNone(cursor)
        _, st2, _ = drive(seq(setup(), admit("a1", "b1", "c1"), [("withdraw", U["b1"].pkg)]), [q])
        with self.assertRaises(StaleCursor):
            page(st2["selective"].d, q, cursor, 1)

    def test_shared_content_independent_derivations(self):
        views = {"v1": ("o1",), "v2": ("o2",)}
        queries = [Query("v1:decl", "v1", "decl", ("alpha", THING)),
                   Query("v2:decl", "v2", "decl", ("alpha", THING))]
        inv, st, recs = drive(seq(setup(views=views), admit("o1", "o2"), [("withdraw", U["o1"].pkg)]), queries)
        self.converge(recs)
        d = st["selective"].d
        self.assertEqual(d.answers["v1:decl"], ((), False, ("missing-units:1",)))
        self.assertEqual(d.answers["v2:decl"], (((K("o2"), U["o2"].decls[THING][0]),), True, ()))
        self.assertNotIn(K("o1"), d.members)


class RandomSequences(Base):
    """Seeded random change sets over the fixture catalog."""

    def test_random(self):
        names = sorted(U)
        control_caught = 0
        for seed in range(40):
            rng = random.Random(seed)
            views = {f"v{i}": tuple(rng.sample(names, rng.randint(1, 5))) for i in range(3)}
            queries = []
            for v, ns in views.items():
                for n in ns:
                    queries += [Query(f"{v}:{n}:ru", v, "refs-unit", (K(n),)),
                                Query(f"{v}:{n}:rd", v, "refs-decl", (K(n), THING)),
                                Query(f"{v}:{n}:decl", v, "decl", (U[n].crate, THING))]
                queries.append(Query(f"{v}:p", v, "prefix", ("m",)))
            ops_lists = [setup(resolver=rng.choice([RESOLVER_UNIT, RESOLVER_DECL]),
                               refs=rng.random() < 0.5, views=views)]
            for _ in range(60):
                ops = []
                for _ in range(rng.randint(1, 3)):
                    n = rng.choice(names)
                    r = rng.random()
                    if r < 0.4:
                        ops.append(("admit", U[n], ALLF if rng.random() < 0.6 else BASE))
                    elif r < 0.55:
                        ops.append(("remove", K(n)))
                    elif r < 0.65:
                        ops.append(("facet", K(n), REFS))
                    elif r < 0.72:
                        ops.append(("withdraw", U[n].pkg))
                    elif r < 0.74:
                        ops.append(("purge", U[n].pkg))
                    elif r < 0.8:
                        ops.append(("capability", "resolver", rng.choice([RESOLVER_UNIT, RESOLVER_DECL])))
                    elif r < 0.85:
                        ops.append(("capability", "references", REFS_RECIPE))
                    else:
                        v = rng.choice(sorted(views))
                        ops.append(("view", v, tuple(K(x) for x in rng.sample(names, rng.randint(1, 5)))))
                ops_lists.append(ops)
            interrupt = {f"t{rng.randint(1, 60)}"}
            with self.subTest(seed=seed):
                _, _, recs = drive(seq(*ops_lists), queries, interrupt=interrupt)
                self.converge(recs)
                control_caught += any(sum(r["mismatch"].get("old-edges", {}).values()) for r in recs)
        # Power check: the same comparison must catch the known-unsound control.
        self.assertGreater(control_caught, 0)


if __name__ == "__main__":
    unittest.main()
