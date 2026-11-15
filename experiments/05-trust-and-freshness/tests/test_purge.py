"""LIFE-7 purge scope on a deduplicating store, hand-checked."""

import unittest

from rote05.purge import ContentStore, PurgeRefused, pack_id


class PurgeTest(unittest.TestCase):
    def store(self, mode):
        s = ContentStore(mode)
        s.add("public", "pkg-a", "d-secret", 100)
        s.add("public", "pkg-a", "d-ok", 50)
        s.add("public", "pkg-b", "d-secret", 100)       # same bytes, other publication
        s.add("realm:acme", "acme-x", "d-secret", 100)  # same bytes, other authority
        s.add_pack("public", ["d-secret", "d-ok"])
        s.add_answer("q1", "public", ["root-a"], ["d-ok"])
        s.add_answer("q2", "public", ["root-b"], ["d-secret"])
        s.add_answer("q3", "realm:acme", ["root-x"], ["d-secret"])
        return s

    def test_issuer_needs_authority_over_scope(self):
        s = self.store("namespace")
        with self.assertRaises(PurgeRefused):
            s.purge({"realm:acme"}, "public", "pkg-a", "root-a", ["d-secret"])
        self.assertIn(("public", "pkg-a"), s.refs["d-secret"])

    def test_namespace_scope(self):
        s = self.store("namespace")
        o = s.purge({"public"}, "public", "pkg-a", "root-a", ["d-secret"])
        self.assertEqual(o["refs_removed"], 2)                 # pkg-a and pkg-b
        self.assertEqual(o["collateral_publications"], ["pkg-b"])
        self.assertEqual(o["objects_kept_other_scope"], 1)     # realm still references it
        self.assertEqual(o["bytes_deleted"], 0)
        self.assertEqual(s.refs["d-secret"], {("realm:acme", "acme-x")})
        self.assertEqual(o["packs_rebuilt"], 1)
        self.assertIn(pack_id(["d-ok"]), s.packs)
        self.assertEqual(sorted(s.answers), ["q3"])            # q1 by root, q2 by object
        with self.assertRaises(PurgeRefused):
            s.add("public", "pkg-c", "d-secret", 100)          # cannot return via another ref
        s.add("realm:acme", "acme-y", "d-secret", 100)         # other scope unaffected

    def test_publication_scope(self):
        s = self.store("publication")
        o = s.purge({"public"}, "public", "pkg-a", "root-a", ["d-secret"])
        self.assertEqual(o["refs_removed"], 1)
        self.assertEqual(o["collateral_publications"], [])
        self.assertIn(("public", "pkg-b"), s.refs["d-secret"])
        with self.assertRaises(PurgeRefused):
            s.add("public", "pkg-a", "d-secret", 100)
        s.add("public", "pkg-c", "d-secret", 100)               # allowed under this reading

    def test_bytes_deleted_when_last_scope_purged(self):
        s = ContentStore()
        s.add("public", "p", "d", 7)
        o = s.purge({"public"}, "public", "p", "r", ["d"])
        self.assertEqual((o["bytes_deleted"], o["objects_deleted"]), (7, 1))
        self.assertNotIn("d", s.bytes)


if __name__ == "__main__":
    unittest.main()
