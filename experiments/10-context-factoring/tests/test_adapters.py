"""Identity, slot form and syntax rules of the ecosystem adapters (no build inputs)."""

import unittest

from rote10 import jvm, rust, ts, witness


class Rust(unittest.TestCase):
    def test_slotify(self):
        self.assertEqual(rust.slotify("memchr@2.7.4|memchr/fn.memchr.html"),
                         "memchr@*|memchr/fn.memchr.html")
        self.assertEqual(rust.slotify("url|https://docs.rs/serde/1.0.125/serde/index.html"),
                         "url|https://docs.rs/serde/*/serde/index.html")
        # emails and paths with dashes are not releases
        self.assertEqual(rust.slotify("jamslam@gmail.com aho-corasick-1.1.3"),
                         "jamslam@gmail.com aho-corasick-1.1.3")
        self.assertEqual(rust.slotify("libgit2-sys@0.18.5+1.9.4|x"), "libgit2-sys@*|x")

    def test_release_of_target(self):
        self.assertEqual(rust.release_of_target("gimli@0.32.3|gimli/read/x.html"),
                         ("gimli", "0.32.3"))
        self.assertEqual(rust.release_of_target("url|https://docs.rs/serde/1.0.125/serde/x.html"),
                         ("serde", "docs.rs:1.0.125"))
        self.assertIsNone(rust.release_of_target("toolchain|core/fmt/macros/derive.Debug.html"))

    def test_url_item(self):
        self.assertEqual(rust.url_item("gimli/read/reader/trait.Reader.html#tymethod.to_string"),
                         "gimli::read::reader::Reader::to_string")
        self.assertEqual(rust.url_item("utf8parse/index.html"), "utf8parse")
        self.assertEqual(rust.url_item("https://docs.rs/serde/1.0.1/serde/de/trait.Visitor.html"),
                         "serde::de::Visitor")
        self.assertIsNone(rust.url_item("src:lib.rs#1-2"))

    def test_syntax(self):
        t = "x@1|x/struct.S.html#method.f"
        self.assertEqual(rust.syntax(t, "    let y = s.f();", 14), "method call (type-dependent)")
        self.assertEqual(rust.syntax(t, "    let y = S::f();", 11), "associated path (type-relative)")
        self.assertEqual(rust.syntax("x@1|x/struct.S.html", "use x::S;", 4), "path")
        self.assertEqual(rust.syntax("x@1|x/struct.S.html#structfield.a", "s.a", 2),
                         "field access (type-dependent)")
        # a range `..` is not a method-call dot
        self.assertEqual(rust.syntax(t, "0..f", 3), "associated path (type-relative)")
        self.assertEqual(rust.syntax(t, None, 0), "unknown (no source)")

    def test_declaration_identity_and_hygiene(self):
        attr = '#[attr = CfgAttrTrace([NameValue { name: "feature", span: $R/a.rs:1:2: 1:3 (#%d) }])]'
        def fact(n, impl_hash):
            return {"declarations": {"k": {
                "path": "c::S", "kind": "struct", "span": {"file": "$R/a.rs", "begin": [3, 0]},
                "docs": None, "deprecation": None, "attrs": [{"other": attr % n}],
                "signature": {"impls": [f"impl:dep@1.0.0|dep::T|trait:for:{impl_hash}"]},
                "links": {}}}}
        a, ta = rust.decompose(fact(879, "0" * 16))
        b, tb = rust.decompose(fact(939, "1" * 16))
        ident = "c::S|struct|$R/a.rs:3"
        self.assertEqual(list(a["declarations"]), [ident])
        ra, rb = a["declarations"][ident], b["declarations"][ident]
        self.assertNotEqual(ra[0], rb[0])      # raw differs (impl hash)
        self.assertEqual(ra[1], rb[1])         # slot form masks the hash
        self.assertNotEqual(ra[2], rb[2])      # strict slot form keeps it
        self.assertEqual(ta, tb)               # interface digest equal
        c, _ = rust.decompose(fact(879, "0" * 16))
        d, _ = rust.decompose(fact(1, "0" * 16))
        self.assertEqual(c["declarations"][ident][0], d["declarations"][ident][0])

    def test_reference_identity(self):
        refs = {"references": [
            {"file": "a.rs", "line": 1, "col": 4, "len": 3, "target": "dep@1.0.0|dep/fn.f.html"},
            {"file": "a.rs", "line": 1, "col": 4, "len": 3, "target": "dep@1.0.0|dep/fn.f.html"}]}
        parts, _ = rust.decompose(refs)
        self.assertEqual(sorted(parts["references"]),
                         ["a.rs:1:4:3>dep@*|dep/fn.f.html", "a.rs:1:4:3>dep@*|dep/fn.f.html~2"])


class Jvm(unittest.TestCase):
    def test_slotify(self):
        self.assertEqual(jvm.slotify("org.apache.httpcomponents:httpcore@4.4.15|org.X|class"),
                         "org.apache.httpcomponents:httpcore@*|org.X|class")
        self.assertEqual(jvm.slotify("toolchain|java.lang.Object|class"),
                         "toolchain|java.lang.Object|class")

    def test_edge_info(self):
        e = jvm.edge_info("f:1:2:3>g:a@*|p.C#m()V|method", ["g:a@1|p.C#m()V|method", None],
                          None, "g:b:2")
        self.assertEqual(e, {"slot": "g:a", "item": "p.C#m()V",
                             "syntax": "member (owner/name/descriptor)", "versions": ["1"]})
        self.assertIsNone(jvm.edge_info("x", ["g:b@2|p.D|class"], None, "g:b:2"))


class Ts(unittest.TestCase):
    def test_slotify(self):
        self.assertEqual(ts.slotify("@types/node@22.9.0|globals.d.ts::X & logform@2.7.0|i::Y"),
                         "@types/node@*|globals.d.ts::X & logform@*|i::Y")

    def test_merge_order(self):
        counter = {}
        out = ts.merge_order({"t": "b@1|x & a@1|y", "u": ["a@1|y & b@1|x"]}, counter)
        self.assertEqual(out, {"t": "a@1|y & b@1|x", "u": ["a@1|y & b@1|x"]})
        self.assertEqual(counter, {"merged targets reordered": 1})

    def test_edge_info_merged(self):
        e = ts.edge_info("s>t", ["toolchain|lib.es5.d.ts::E & @types/node@22.9.0|g.d.ts::E"],
                         None, "logform@2.7.0")
        self.assertEqual(e["slot"], "@types/node")
        self.assertEqual(e["item"], "g.d.ts::E")
        self.assertEqual(e["versions"], ["22.9.0"])


class Witness(unittest.TestCase):
    def test_caret(self):
        self.assertEqual(witness.caret("1.2.3"), "1")
        self.assertEqual(witness.caret("0.2.191"), "0.2")
        self.assertEqual(witness.caret("0.0.7"), "0.0.7")

    def test_compare(self):
        ifaces = {"d": {"1": {"x86": {"d::f": frozenset({"aa"})}, "arm": {"d::f": frozenset({"bb"})}},
                        "2": {"x86": {"d::f": frozenset({"aa"})}},
                        "3": {"x86": {"d::f": frozenset({"cc"})}}}}
        # compared within the shared group (x86): equal for 1 and 2
        self.assertEqual(witness.compare(ifaces, "d", ["1", "2"], "d::f"), (witness.EQUAL, 1))
        self.assertEqual(witness.compare(ifaces, "d", ["1", "3"], "d::f"), (witness.DIFFERS, 2))
        self.assertEqual(witness.compare(ifaces, "d", ["1", "9"], "d::f")[0], witness.NO_FACTS)
        # a version without facts is left out of the comparison
        self.assertEqual(witness.compare(ifaces, "d", ["1", "2", "9"], "d::f"), (witness.EQUAL, 1))
        self.assertEqual(witness.compare(ifaces, "d", ["1", "2"], "d::g")[0], witness.NOT_FOUND)

    def test_pairwise_classes(self):
        # R references d::f and d::g; versions 1.0.0 and 1.1.0 agree on both,
        # 1.2.0 changes g: two witness classes over three compatible versions.
        def row(rid, table, edges=()):
            return {"release": rid, "table": {"": table}, "edges": list(edges)}
        rows = [row("d@1.0.0", {"d::f": ["a"], "d::g": ["b"]}),
                row("d@1.1.0", {"d::f": ["a"], "d::g": ["b"], "d::h": ["z"]}),
                row("d@1.2.0", {"d::f": ["a"], "d::g": ["c"]}),
                row("r@1.0.0", {}, [
                    {"slot": "d", "item": "d::f", "syntax": "path", "class": "invariant",
                     "n": 1, "versions": ["1.0.0"]},
                    {"slot": "d", "item": "d::g", "syntax": "path", "class": "slot-invariant",
                     "n": 2, "versions": ["1.0.0", "1.2.0"]}])]
        out = witness.sizing(rows, rust.release_id)
        pw = out["pairwise"]
        self.assertEqual(pw["pairs (release, dependency) with >= 2 compatible versions"], 1)
        self.assertEqual(pw["compatible dependency versions (sum)"], 3)
        self.assertEqual(pw["witness classes (sum)"], 2)
        # whole interfaces: 3 versions, 3 distinct digests (1.1.0 adds h)
        self.assertEqual(out["interface classes"]["whole-interface classes (sum)"], 3)
        w = out["witness"]["path"]
        self.assertEqual(w["edges"], 2)
        self.assertEqual(w[witness.DIFFERS], 2)


if __name__ == "__main__":
    unittest.main()
