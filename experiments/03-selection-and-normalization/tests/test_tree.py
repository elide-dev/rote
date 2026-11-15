import random
import unittest

from rote03.tree import END, MemStore, Reader, encode_regions, encode_rows, succ

from .common import PROFILE


def rows_for(keys):
    return [[k, {"v": k[::-1] + "x" * (len(k) * 7 % 300)}] for k in sorted(set(keys))]


def rand_keys(rng, n):
    return {f"{rng.choice('abcdefgh')}{rng.randrange(10**6):06d}\x1f{rng.random():.6f}"
            for _ in range(n)}


class TreeTest(unittest.TestCase):
    def test_succ(self):
        self.assertEqual(succ("ab"), "ac")
        self.assertEqual(succ("a\x1f"), "a ")
        self.assertIs(succ(""), END)

    def test_range_matches_brute_force_over_many_leaves_and_levels(self):
        rng = random.Random(1)
        rows = rows_for(rand_keys(rng, 20000))
        store = MemStore()
        tree = encode_rows(PROFILE, store, "t", rows, "complete")
        self.assertGreater(len(tree.groups), PROFILE.root_max)   # routing levels exist
        keys = [r[0] for r in rows]
        for _ in range(200):
            p = rng.choice(keys)[: rng.randint(0, 5)]
            want = [r for r in rows if r[0].startswith(p)]
            got = Reader(store, PROFILE).range(tree.desc["id"], p, succ(p))
            self.assertEqual(got, want)
        k = rng.choice(keys)
        self.assertEqual(Reader(store, PROFILE).range(tree.desc["id"], k, k + "\0"),
                         [r for r in rows if r[0] == k])
        self.assertEqual(Reader(store, PROFILE).range(tree.desc["id"], "zz", END), [])

    def test_incremental_recut_equals_clean(self):
        rng = random.Random(2)
        keys = rand_keys(rng, 6000)
        store = MemStore()
        old = encode_rows(PROFILE, store, "t", rows_for(keys), "complete")
        for step in range(6):
            removed = set(rng.sample(sorted(keys), rng.randint(0, 50)))
            added = rand_keys(rng, rng.randint(0, 50))
            new = (keys - removed) | added
            inc = encode_rows(PROFILE, store, "t", rows_for(new), "complete", old=old,
                              dirty=sorted(removed | added))
            clean = encode_rows(PROFILE, MemStore(), "t", rows_for(new), "complete")
            self.assertEqual(inc.desc, clean.desc, f"step {step}")
            keys, old = new, inc

    def test_region_lookup(self):
        store = MemStore()
        regions = []
        for i in range(300):     # > root_max regions: routing nodes above regions
            t = encode_rows(PROFILE, store, "decl", rows_for({f"k{i}"}), "complete")
            regions.append((f"inst-{i:04d}", t.desc))
        root = encode_regions(PROFILE, store, "decl", regions, "complete")
        r = Reader(store, PROFILE)
        self.assertEqual(r.region(root["id"], "inst-0123")["id"], regions[123][1]["id"])
        self.assertIsNone(r.region(root["id"], "inst-0123x"))
        self.assertIsNone(r.region(root["id"], "a"))

    def test_reader_rejects_tampered_object(self):
        store = MemStore()
        t = encode_rows(PROFILE, store, "t", rows_for({"a", "b"}), "complete")
        store.objs[t.desc["id"]] = store.objs[t.desc["id"]].replace(b'"t"', b'"u"')
        with self.assertRaises(ValueError):
            Reader(store, PROFILE).range(t.desc["id"], "", END)


if __name__ == "__main__":
    unittest.main()
