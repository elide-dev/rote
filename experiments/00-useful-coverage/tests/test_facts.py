import os
import tempfile
import unittest

from rote00 import facts

NORM = lambda s: s.replace("/abs/registry", "$REGISTRY")

# A minimal rustdoc JSON document: crate `demo` with a public module, a struct,
# a re-export of an external item, a glob re-export of a local module, and a
# private function that must not appear.
DOC = {
    "root": 0,
    "external_crates": {"1": {"name": "dep", "path": "/abs/target/deps/libdep-x.rmeta"}},
    "paths": {
        "2": {"crate_id": 0, "path": ["demo", "inner", "Thing"], "kind": "struct"},
        "9": {"crate_id": 1, "path": ["dep", "Remote"], "kind": "trait"},
        "6": {"crate_id": 0, "path": ["demo", "globbed", "Glob"], "kind": "enum"},
    },
    "index": {
        "0": {"id": 0, "name": "demo", "visibility": "public",
              "inner": {"module": {"items": [1, 3, 4, 5, 7], "is_crate": True}}},
        "1": {"id": 1, "name": "inner", "visibility": "public",
              "inner": {"module": {"items": [2], "is_crate": False}}},
        "2": {"id": 2, "name": "Thing", "visibility": "public", "docs": "A thing.",
              "span": {"filename": "/abs/registry/idx/demo-1.0.0/src/inner.rs",
                       "begin": [3, 1], "end": [5, 2]},
              "links": {"Remote": 9},
              "inner": {"struct": {"kind": {"plain": {"fields": []}}, "impls": [],
                                   "generics": {"params": []}}}},
        "3": {"id": 3, "name": None, "visibility": "public",
              "inner": {"use": {"source": "dep::Remote", "name": "Remote", "id": 9,
                                "is_glob": False}}},
        "4": {"id": 4, "name": None, "visibility": "public",
              "inner": {"use": {"source": "self::globbed", "name": "globbed", "id": 5,
                                "is_glob": True}}},
        "5": {"id": 5, "name": "globbed", "visibility": "public",
              "inner": {"module": {"items": [6], "is_crate": False}}},
        "6": {"id": 6, "name": "Glob", "visibility": "public",
              "inner": {"enum": {"variants": []}}},
        "7": {"id": 7, "name": "hidden", "visibility": "crate",
              "inner": {"function": {}}},
    },
}
EXTERN_KEYS = {"/abs/target/deps/libdep-x.rmeta": "KEYDEP"}


class DocTests(unittest.TestCase):
    def setUp(self):
        self.doc = facts.Doc(DOC, NORM, EXTERN_KEYS)

    def test_declarations_are_public_local_pathed_items(self):
        decl = facts.declarations(self.doc)
        self.assertEqual(sorted(decl), ["demo::globbed::Glob|enum", "demo::inner::Thing|struct"])
        thing = decl["demo::inner::Thing|struct"]
        self.assertEqual(thing["docs"], "A thing.")
        self.assertEqual(thing["span"]["file"], "$REGISTRY/idx/demo-1.0.0/src/inner.rs")
        # Intra-doc links name the exact external artifact key, not an id.
        self.assertEqual(thing["links"], {"Remote": "KEYDEP|dep::Remote|trait"})

    def test_exports_follow_reexports_and_local_globs(self):
        names, unresolved = facts.exports(self.doc)
        self.assertEqual(sorted(names), sorted([
            "demo::Glob|enum", "demo::Remote|trait", "demo::globbed|module",
            "demo::globbed::Glob|enum", "demo::inner|module", "demo::inner::Thing|struct"]))
        self.assertEqual(names["demo::Remote|trait"]["target"], "KEYDEP|dep::Remote|trait")
        self.assertEqual(unresolved, [])

    def test_ids_do_not_leak_into_signatures(self):
        renumbered = {**DOC, "index": dict(DOC["index"])}
        a = facts.declarations(self.doc)
        b = facts.declarations(facts.Doc(renumbered, NORM, EXTERN_KEYS))
        self.assertEqual(facts.digest(a), facts.digest(b))


PAGE = ('<html><pre><code><a href=#1 id=1 data-nosnippet>1</a><span class="kw">use </span>'
        '<a href="rote-extern://libdep-x.rmeta/dep/trait.Remote.html">dep::Remote</a>;\n'
        '<a href=#2 id=2 data-nosnippet>2</a>    x &amp;&amp; '
        '<a href="inner.rs.html#3-5">Thing</a> + '
        '<a href="https://doc.rust-lang.org/nightly/core/option/enum.Option.html">Option</a>'
        '\n<a href=#3 id=3 data-nosnippet>3</a><a href="#2">x</a> '
        '<a href="../../demo/inner/struct.Thing.html">T</a> '
        '<a href="../../other/fn.f.html">f</a> '
        '<a href="https://docs.rs/serde_core/1.0.0/serde_core/trait.S.html">S</a>'
        '\n</code></pre></html>')


class ReferenceTests(unittest.TestCase):
    def test_links_become_occurrences_with_columns_and_targets(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "src", "demo")
            os.makedirs(src)
            with open(os.path.join(src, "lib.rs.html"), "w") as handle:
                handle.write(PAGE)
            local = {("$PKG/src/inner.rs", 3, 5): "demo/inner/struct.Thing.html",
                     ("$OUT_DIR/gen.rs", 1, 1): "demo/struct.Gen.html"}
            gen_dir = os.path.join(src, "abs", "out")
            os.makedirs(gen_dir)
            with open(os.path.join(gen_dir, "gen.rs.html"), "w") as handle:
                handle.write('<code><a href=#1 id=1 data-nosnippet>1</a>'
                             '<a href="../../lib.rs.html#2">L</a> '
                             '<a href="gen.rs.html#1">G</a>\n</code>')
            norm = lambda t: t.replace("/abs/out", "$OUT_DIR")
            occ, stats = facts.references(tmp, "demo", "SELF", {"libdep-x.rmeta": "KEYDEP"},
                                          local, norm, "$PKG/src")
        self.assertEqual(stats["pages"], 2)
        # Generated files are named by OUT_DIR, never by their absolute path.
        self.assertEqual(occ[:2], [
            {"file": "$OUT_DIR/gen.rs", "line": 1, "col": 0, "len": 1,
             "target": "SELF|src:lib.rs#2-2"},
            {"file": "$OUT_DIR/gen.rs", "line": 1, "col": 2, "len": 1,
             "target": "SELF|demo/struct.Gen.html"},
        ])
        self.assertEqual(occ[2:], [
            {"file": "lib.rs", "line": 1, "col": 4, "len": 11,
             "target": "KEYDEP|dep/trait.Remote.html"},
            {"file": "lib.rs", "line": 2, "col": 9, "len": 5,
             "target": "SELF|demo/inner/struct.Thing.html"},
            {"file": "lib.rs", "line": 2, "col": 17, "len": 6,
             "target": "toolchain|core/option/enum.Option.html"},
            {"file": "lib.rs", "line": 3, "col": 0, "len": 1, "target": "SELF|src:lib.rs#2-2"},
            {"file": "lib.rs", "line": 3, "col": 2, "len": 1,
             "target": "SELF|demo/inner/struct.Thing.html"},
            {"file": "lib.rs", "line": 3, "col": 4, "len": 1, "target": "crate:other|other/fn.f.html"},
            {"file": "lib.rs", "line": 3, "col": 6, "len": 1,
             "target": "url|https://docs.rs/serde_core/1.0.0/serde_core/trait.S.html"},
        ])


if __name__ == "__main__":
    unittest.main()
