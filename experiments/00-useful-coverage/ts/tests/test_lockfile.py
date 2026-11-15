"""Lockfile closure, platform filter and SRI admission, against hand-computed expectations."""

import base64
import hashlib
import unittest

from rotets import lockfile

LOCK = {"lockfileVersion": 3, "packages": {
    "": {"dependencies": {"a": "1"}, "devDependencies": {"@types/a": "1", "jest": "1"},
         "optionalDependencies": {"missing-opt": "1"}},
    "node_modules/a": {"version": "1.0.0", "dependencies": {"b": "1", "c": "1"},
                       "peerDependencies": {"p": "1"},
                       "peerDependenciesMeta": {"p": {"optional": True}},
                       "resolved": "https://registry.npmjs.org/a/-/a-1.0.0.tgz",
                       "integrity": "sha512-x"},
    "node_modules/a/node_modules/b": {"version": "2.0.0", "dependencies": {"c": "1"}},
    "node_modules/b": {"version": "1.0.0"},
    "node_modules/c": {"version": "1.0.0", "optionalDependencies": {"win": "1"}},
    "node_modules/win": {"version": "1.0.0", "os": ["win32"]},
    "node_modules/@types/a": {"version": "1.0.0", "resolved": "git+https://x/y.git"},
    "node_modules/jest": {"version": "1.0.0"},
}}
POLICY = ["dependencies", "optionalDependencies", "peerDependencies", "devDependencies:@types/*"]


class LockfileTest(unittest.TestCase):
    def test_resolve_walks_ancestors(self):
        p = LOCK["packages"]
        self.assertEqual(lockfile.resolve(p, "b", "node_modules/a"), "node_modules/a/node_modules/b")
        self.assertEqual(lockfile.resolve(p, "c", "node_modules/a/node_modules/b"), "node_modules/c")
        self.assertIsNone(lockfile.resolve(p, "zzz", "node_modules/a/node_modules/b"))

    def test_closure(self):
        selected, roots, findings = lockfile.closure(LOCK, POLICY)
        # jest is a non-@types devDependency: not a root. b@1.0.0 is shadowed for a.
        self.assertEqual(sorted(selected), ["node_modules/@types/a", "node_modules/a",
                                            "node_modules/a/node_modules/b", "node_modules/c"])
        self.assertEqual(roots, {"@types/a": "node_modules/@types/a", "a": "node_modules/a"})
        self.assertEqual(findings["platform_skipped"], ["node_modules/win"])
        self.assertEqual(findings["unresolved"], [])
        self.assertEqual(sorted(m["name"] for m in findings["missing_optional"]), ["missing-opt", "p"])

    def test_classify(self):
        p = LOCK["packages"]
        self.assertEqual(lockfile.classify("node_modules/a", p["node_modules/a"]), ("registry", None))
        self.assertEqual(lockfile.classify("node_modules/@types/a", p["node_modules/@types/a"])[0],
                         "refused")
        self.assertEqual(lockfile.classify("x", {"inBundle": True})[0], "bundled")

    def test_integrity_strongest_hash(self):
        data = b"tarball bytes"
        sri = ("sha1-" + base64.b64encode(hashlib.sha1(b"other").digest()).decode() + " sha512-"
               + base64.b64encode(hashlib.sha512(data).digest()).decode())
        self.assertEqual(lockfile.verify(data, sri), (True, "sha512"))
        self.assertEqual(lockfile.verify(b"tampered", sri), (False, "sha512"))


if __name__ == "__main__":
    unittest.main()
