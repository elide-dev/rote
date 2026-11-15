import unittest

from rote02.cut import Rule, recut

KEYS = list("abcdefghij")


class CutRules(unittest.TestCase):
    def test_fixed_count(self):
        self.assertEqual(Rule({"rule": "fixed-count", "max": 4}).cut(KEYS),
                         [(0, 4), (4, 8), (8, 10)])

    def test_key_hash_with_clamps(self):
        # Hits on c and g. min 2, max 4: a b c|  d e f g (forced at 4)|  h i j (end)
        rule = Rule({"rule": "key-hash", "bits": 0, "min": 2, "max": 4},
                    hit=lambda k: k in ("c", "g"))
        self.assertEqual(rule.cut(KEYS), [(0, 3), (3, 7), (7, 10)])

    def test_key_hash_ignores_hit_below_min(self):
        rule = Rule({"rule": "key-hash", "bits": 0, "min": 2, "max": 9},
                    hit=lambda k: k in ("a", "d"))
        self.assertEqual(rule.cut(KEYS), [(0, 4), (4, 10)])

    def test_byte_aware_forced_and_oversized(self):
        sizes = [3000, 3000, 40000, 10, 10]
        rule = Rule({"rule": "byte-aware", "bits": 0, "min_bytes": 4096, "max_bytes": 32768,
                     "max_records": 1024}, hit=lambda k: False)
        # 3000, 6000, 46000 >= max_bytes -> cut after the oversized row.
        self.assertEqual(rule.cut(list("abcde"), sizes.__getitem__), [(0, 3), (3, 5)])

    def test_byte_aware_hash_cut_after_min_bytes(self):
        sizes = [3000, 3000, 40000, 10, 10]
        rule = Rule({"rule": "byte-aware", "bits": 0, "min_bytes": 4096, "max_bytes": 32768,
                     "max_records": 1024}, hit=lambda k: k in ("a", "b"))
        # a hits at 3000 < min_bytes; b hits at 6000 -> cut.
        self.assertEqual(rule.cut(list("abcde"), sizes.__getitem__), [(0, 2), (2, 3), (3, 5)])


class Recut(unittest.TestCase):
    def test_fixed_count_insert_rewrites_everything_after(self):
        rule = Rule({"rule": "fixed-count", "max": 4})
        new = ["a", "aa"] + KEYS[1:]
        groups, fresh = recut(rule, new, None, ["a", "e", "i"], [4, 4, 2], ["aa"])
        self.assertEqual(groups, [(0, 4, None), (4, 8, None), (8, 11, None)])
        self.assertEqual(fresh, 11)

    def test_key_hash_insert_resynchronizes(self):
        rule = Rule({"rule": "key-hash", "bits": 0, "min": 2, "max": 4},
                    hit=lambda k: k in ("c", "g"))
        old = rule.cut(KEYS)
        self.assertEqual(old, [(0, 3), (3, 7), (7, 10)])
        new = ["a", "aa"] + KEYS[1:]
        groups, fresh = recut(rule, new, None, ["a", "d", "h"], [3, 4, 3], ["aa"])
        # a aa b c (forced at 4), then d.. and h.. are unchanged old groups.
        self.assertEqual(groups, [(0, 4, None), (4, 8, 1), (8, 11, 2)])
        self.assertEqual(fresh, 4)
        self.assertEqual([(s, e) for s, e, _ in groups], rule.cut(new))

    def test_delete_of_first_key_dirties_its_group(self):
        rule = Rule({"rule": "key-hash", "bits": 0, "min": 2, "max": 4},
                    hit=lambda k: k in ("c", "g"))
        new = [k for k in KEYS if k != "d"]
        groups, _ = recut(rule, new, None, ["a", "d", "h"], [3, 4, 3], ["d"])
        self.assertEqual([(s, e) for s, e, _ in groups], rule.cut(new))
        self.assertEqual(groups[0][2], 0)   # a b c reused
        self.assertIsNone(groups[1][2])     # e f g re-cut


if __name__ == "__main__":
    unittest.main()
