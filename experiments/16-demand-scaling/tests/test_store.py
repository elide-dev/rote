"""Demand store and session, hand-computed expectations (no 11 inputs needed)."""

import json
import tempfile
import unittest
from pathlib import Path

from rote16 import client, common, store


class JK:
    @staticmethod
    def simple_name(sym):
        if "#" in sym:
            return sym.split("#", 1)[1].split("(", 1)[0].rsplit(";", 1)[-1]
        s = sym[len("kotlin:"):] if sym.startswith("kotlin:") else sym
        return s.rsplit(".", 1)[-1].rsplit("$", 1)[-1]


def tiny_shard(n_members=300):
    members = {f"m{i:04d}": [["p.C", f"p.C#m{i:04d}()|method", f"d{i}"]] for i in range(n_members)}
    members["f"] = [["kotlin:p", "kotlin:p#f()|kotlin_function", "df"]]
    return {"release": "g:a:1", "sha": "a" * 64, "sources": "s" * 64,
            "variants": {"21": {"mr": "None", "refs": True, "classpath": ["g:b:1"]}},
            "iface": {"None": {"classes": {"p.C": ["p.B", ["p.I"]], "p.D": ["p.C", []]}, "members": members}},
            "declarations": {"p.C|class": [[common.canonical({"path": "p.C", "kind": "class"}), ["None"]]]},
            "exports": {"p::C|class": [[common.canonical({"path": "p::C", "kind": "class"}), ["None"]]],
                        "p::C::m0001|method": [[common.canonical({"path": "p::C::m0001", "kind": "method"}),
                                                ["None"]]]},
            "unresolved_exports": {"*": [[[], ["None"]]]},
            "references": {"A.java:1:1:1": [[["x|g:b:1|q.X|class", "self|p.C|class"], ["21"]]],
                           "A.java:2:1:3": [[["toolchain|java.lang.String|class"], ["21"]]]}}


class Store(unittest.TestCase):
    def test_entries(self):
        e = store.entries_of(tiny_shard(3), JK)
        keys = {s: [k.decode() for k, _ in v] for s, v in e.items()}
        self.assertIn("None\0p.C", keys["c"])
        self.assertIn("None\0kotlin:p", keys["c"])                 # member-only owner
        self.assertEqual(json.loads(dict(e["c"])[b"None\0kotlin:p"]), None)
        self.assertIn("None\0p.B\0p.C", keys["s"])
        self.assertIn("None\0p.C\0p.D", keys["s"])
        self.assertEqual(json.loads(dict(e["k"])[b"None\0kotlin:p#f()|kotlin_function"]),
                         ["kotlin:p", "df", True])
        self.assertIn("None\0m0001\0p.C#m0001()|method", keys["w"])
        self.assertIn("None\0D\0p.D", keys["w"])
        self.assertIn("m0001\0p::C::m0001|method", keys["n"])
        self.assertIn("21\0x|q.X|class\0A.java:1:1:1", keys["o"])
        self.assertIn("21\0self|p.C|class\0A.java:1:1:1", keys["o"])
        self.assertEqual(store.slot_target("x|g:b:1|q.X|class"), "x|q.X|class")

    def test_session_lookups_fetch_few_pages(self):
        L = common.layout12()
        sh = tiny_shard(3000)
        manifest, pages, levels, _ = store.build_release(sh, JK, L, 2048, 3)
        self.assertGreater(len(pages), 20)

        class Srv:
            def has(self, sha):
                return True

            def manifest(self, sha):
                return manifest

            def page(self, sha, i):
                return pages[i], L.proof(levels, i)
        s = client.Session(Srv(), {sh["sha"]: common.sha(manifest)})
        it = client.LazyIface(s, sh["sha"], "None")
        self.assertEqual(it["members"].get("m2999"), [["p.C", "p.C#m2999()|method", "d2999"]])
        self.assertIsNone(it["members"].get("nope"))
        self.assertIn("p.C", it["classes"])
        self.assertNotIn("kotlin:p", it["classes"])
        self.assertEqual(it["classes"].entry("kotlin:p"), ("owner",))
        self.assertEqual(it.subtypes("p.C"), ["p.D"])
        self.assertEqual(it.key("kotlin:p#f()|kotlin_function"), ["kotlin:p", "df", True])
        self.assertLessEqual(s.stats["pages"], 12)                    # directory + leaf per lookup
        self.assertEqual([k for k, _ in s.prefix(sh["sha"], "n", "m00")][:2],
                         ["m0001\0p::C::m0001|method"])

    def test_tampered_page_is_rejected(self):
        L = common.layout12()
        sh = tiny_shard(50)
        manifest, pages, levels, _ = store.build_release(sh, JK, L, 2048, 3)

        class Srv:
            def has(self, sha):
                return True

            def manifest(self, sha):
                return manifest

            def page(self, sha, i):
                p = bytearray(pages[i])
                p[-1] ^= 1
                return bytes(p), L.proof(levels, i)
        s = client.Session(Srv(), {})
        with self.assertRaises(Exception):
            s.get(sh["sha"], "d", "p.C|class")


if __name__ == "__main__":
    unittest.main()
