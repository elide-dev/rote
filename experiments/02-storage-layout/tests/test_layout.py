import random
import unittest

from rote02 import config, edits, fixtures
from rote02.client import Client, Oracle, VerificationError, exact, owned, prefix_end
from rote02.layout import END, START, Layout, ResourceLimited

LIMITS = config.load()["limits"]
ENC, HASH = "placeholder-json-v0", "sha256-placeholder"
NEVER = (lambda k: False)


def small(alignment):
    p = {"id": f"test-{alignment}", "alignment": alignment,
         "leaf": {"rule": "fixed-count", "max": 2},
         "routing": {"rule": "fixed-count", "max": 4},
         "dictionary": "leaf-local", "outline_bytes": 0}
    if alignment == "aligned":
        p["partition"] = {"rule": "fixed-count", "max": 2}
    return Layout(p, LIMITS, ENC, HASH, hit=NEVER)


# Hand fixture: five declarations, a doc only on a, three occurrences owned by c.
KEYS = ["a|fn", "b|fn", "c|fn", "d|fn", "e|fn"]
UNIT = fixtures.build({k: fixtures.decl(k) for k in KEYS}, {"a|fn": "Doc of a."},
                      [("c|fn", "t1"), ("c|fn", "t2"), ("c|fn", "t3")], exports=KEYS)


def facet_root(lay, st, facet):
    _, root = lay.encoding.decode(st.objs[st.root])
    return lay.encoding.decode(st.objs[root["facets"][facet]["id"]])[1]


def summary(children):
    return [(c["kind"], c["lo"], c["hi"], c["count"]) for c in children]


class HandCheckedStructure(unittest.TestCase):
    def test_aligned_has_one_descriptor_per_range(self):
        lay = small("aligned")
        st = lay.encode(UNIT)
        self.assertEqual([(lo, hi) for lo, hi, _, _ in st.ranges],
                         [(START, "c|fn"), ("c|fn", "e|fn"), ("e|fn", END)])
        self.assertEqual(summary(facet_root(lay, st, "documentation")["children"]),
                         [("leaf", "", "c|fn", 1), ("empty", "c|fn", "e|fn", 0),
                          ("empty", "e|fn", None, 0)])
        occ = facet_root(lay, st, "occurrences")["children"]
        self.assertEqual([(c["kind"], c["count"]) for c in occ],
                         [("empty", 0), ("node", 3), ("empty", 0)])
        node = lay.encoding.decode(st.objs[occ[1]["id"]])[1]
        third = UNIT["facets"]["occurrences"][2][0]
        self.assertEqual(summary(node["children"]),
                         [("leaf", "c|fn", third, 2), ("leaf", third, "e|fn", 1)])

    def test_independent_cuts_each_facet_alone(self):
        lay = small("independent")
        st = lay.encode(UNIT)
        self.assertEqual(summary(facet_root(lay, st, "documentation")["children"]),
                         [("leaf", "", None, 1)])
        self.assertEqual(summary(facet_root(lay, st, "declarations")["children"]),
                         [("leaf", "", "c|fn", 2), ("leaf", "c|fn", "e|fn", 2),
                          ("leaf", "e|fn", None, 1)])

    def test_fixed_count_insert_at_front_rewrites_every_declaration_leaf(self):
        lay = small("independent")
        st = lay.encode(UNIT)
        new_unit, dirty, _ = edits.insert_before(UNIT, "a|fn")
        inc = lay.encode(new_unit, st, dirty)
        old = {c["id"] for c in facet_root(lay, st, "declarations")["children"]}
        new = {c["id"] for c in facet_root(lay, inc, "declarations")["children"]}
        self.assertEqual(len(new), 3)
        self.assertFalse(old & new)
        self.assertEqual(inc.root, lay.encode(new_unit).root)

    def test_profile_identity_changes_with_any_parameter(self):
        a = small("independent")
        p = dict(a.profile, leaf={"rule": "fixed-count", "max": 3})
        b = Layout(p, LIMITS, ENC, HASH)
        self.assertEqual(a.id, b.id)
        self.assertNotEqual(a.identity, b.identity)
        self.assertNotEqual(a.encode(UNIT).root, b.encode(UNIT).root)


class ConfiguredLayouts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = config.load()
        cls.lays = config.layouts(cls.cfg)
        cls.unit = fixtures.synthetic(1500, 0.3, 2)

    def queries(self, unit):
        keys = [k for k, _ in unit["facets"]["declarations"]]
        out = []
        for k in keys[::53] + ["demo::m0::item_000000_absent|fn", "!|fn", "~zzz|fn"]:
            out.append([(f,) + exact(k) for f in ("declarations", "types", "documentation")]
                       + [("occurrences",) + owned(k)])
        for p in ("demo::m1", "demo::m0::item_00004", "nope", "d"):
            out.append([("exports", p, prefix_end(p))])
        return out

    def test_lookups_match_oracle_including_negatives(self):
        oracle = Oracle(self.unit)
        for lay in self.lays:
            st = lay.encode(self.unit)
            for qs in self.queries(self.unit):
                with self.subTest(layout=lay.id, q=qs[0]):
                    got = Client(lay, st.root, st.objs.__getitem__).lookup(qs)
                    self.assertEqual(got, [oracle.answer(*q) for q in qs])

    def test_not_analyzed_is_unknown_not_empty(self):
        unit = fixtures.catalog()["occurrences-not-analyzed"]
        k = unit["facets"]["declarations"][3][0]
        for lay in self.lays:
            st = lay.encode(unit)
            (status, rows), = Client(lay, st.root, st.objs.__getitem__).lookup(
                [("occurrences",) + owned(k)])
            self.assertEqual((status, rows), ("unknown", []), lay.id)

    def test_deterministic_and_order_independent(self):
        rng = random.Random(3)
        shuffled = {"facets": {f: rng.sample(r, len(r)) for f, r in
                               self.unit["facets"].items()}}
        for lay in self.lays:
            a, b, c = lay.encode(self.unit), lay.encode(self.unit), lay.encode(shuffled)
            self.assertEqual(a.root, b.root, lay.id)
            self.assertEqual(a.root, c.root, lay.id)
            self.assertEqual(a.objs, c.objs, lay.id)

    def test_incremental_equals_clean_for_every_edit(self):
        for kind in self.cfg["edits"]["kinds"]:
            new_unit, dirty, logical = edits.apply(self.unit, kind, random.Random(kind))
            self.assertGreater(logical, 0)
            oracle = Oracle(new_unit)
            for lay in self.lays:
                with self.subTest(kind=kind, layout=lay.id):
                    old = lay.encode(self.unit)
                    inc = lay.encode(new_unit, old, dirty)
                    clean = lay.encode(new_unit)
                    self.assertEqual(inc.root, clean.root)
                    self.assertEqual(set(inc.objs), set(clean.objs))
                    for qs in self.queries(new_unit)[:5]:
                        got = Client(lay, inc.root, inc.objs.__getitem__).lookup(qs)
                        self.assertEqual(got, [oracle.answer(*q) for q in qs])

    def test_doc_edit_rewrites_one_leaf_and_its_ancestors(self):
        lay = next(l for l in self.lays if l.id == "indep-hash-v0")
        old = lay.encode(self.unit)
        new_unit, dirty, _ = edits.apply(self.unit, "doc_edit", random.Random(1))
        inc = lay.encode(new_unit, old, dirty)
        roles = sorted(inc.roles[o] for o in set(inc.objs) - set(old.objs))
        self.assertEqual(roles.count("leaf"), 1)
        self.assertEqual(roles.count("facet-root"), 1)
        self.assertEqual(roles.count("unit-root"), 1)
        self.assertLessEqual(roles.count("node"), inc.depth["documentation"])

    def test_over_limit_key_is_refused_never_dropped(self):
        unit = fixtures.catalog()["over-limit-key"]
        for lay in self.lays:
            with self.assertRaises(ResourceLimited) as cm:
                lay.encode(unit)
            self.assertEqual(cm.exception.reason, "max-key-bytes")

    def test_oversized_payload_is_outlined_or_refused(self):
        unit = fixtures.catalog()["oversized-payload"]
        big = next(k for k, v in unit["facets"]["documentation"] if len(v["docs"]) > 300_000)
        oracle = Oracle(unit)
        for lay in self.lays:
            if not lay.outline_bytes:
                with self.assertRaises(ResourceLimited, msg=lay.id):
                    lay.encode(unit)
                continue
            st = lay.encode(unit)
            q = [("documentation",) + exact(big)]
            c = Client(lay, st.root, st.objs.__getitem__)
            self.assertEqual(c.lookup(q), [oracle.answer(*q[0])])
            self.assertGreater(sum(1 for r in st.roles.values() if r == "outline"), 1)


class Verification(unittest.TestCase):
    def setUp(self):
        self.lay = small("aligned")
        self.st = self.lay.encode(UNIT)

    def test_tampered_leaf_is_rejected(self):
        leaf = next(o for o, r in self.st.roles.items() if r == "leaf")
        objs = dict(self.st.objs)
        objs[leaf] = objs[leaf].replace(b"fn", b"fm", 1)
        c = Client(self.lay, self.st.root, objs.__getitem__)
        with self.assertRaises(VerificationError):
            for k in KEYS:
                c.lookup([("declarations",) + exact(k)])

    def test_substituted_leaf_is_rejected(self):
        leaves = [o for o, r in self.st.roles.items() if r == "leaf"]
        objs = dict(self.st.objs)
        objs[leaves[0]] = self.st.objs[leaves[1]]
        c = Client(self.lay, self.st.root, objs.__getitem__)
        with self.assertRaises(VerificationError):
            for k in KEYS:
                c.lookup([(f,) + exact(k) for f in ("declarations", "types")])

    def test_gap_or_bad_count_in_children_is_malformed(self):
        c = Client(self.lay, self.st.root, self.st.objs.__getitem__)
        parent = {"lo": "", "hi": None, "count": 2, "cov": "complete"}
        ok = [{"lo": "", "hi": "m", "kind": "leaf", "id": "x", "len": 1, "count": 1,
               "cov": "complete"},
              {"lo": "m", "hi": None, "kind": "leaf", "id": "y", "len": 1, "count": 1,
               "cov": "complete"}]
        c._check_children({"facet": "f", "lo": "", "hi": None, "children": ok}, parent, "f")
        gap = [dict(ok[0], hi="l"), ok[1]]
        with self.assertRaises(VerificationError):
            c._check_children({"facet": "f", "lo": "", "hi": None, "children": gap}, parent, "f")
        with self.assertRaises(VerificationError):
            c._check_children({"facet": "f", "lo": "", "hi": None, "children": ok},
                              dict(parent, count=3), "f")
        partial = [ok[0], dict(ok[1], cov="not-analyzed")]
        with self.assertRaises(VerificationError):
            c._check_children({"facet": "f", "lo": "", "hi": None, "children": partial},
                              parent, "f")


class ConfigContract(unittest.TestCase):
    def test_draft_status_and_unique_identities(self):
        cfg = config.load()
        self.assertIn(cfg["status"], ("draft", "frozen"))
        lays = config.layouts(cfg)
        self.assertEqual(len({l.identity for l in lays}), len(lays))

    def test_duplicate_layout_id_is_rejected(self):
        cfg = config.load()
        cfg["layouts"] = cfg["layouts"] + [dict(cfg["layouts"][0], dictionary="none")]
        with self.assertRaises(SystemExit):
            config.layouts(cfg)


if __name__ == "__main__":
    unittest.main()
