"""Hand-computed expectations for the binder's building blocks. No experiment 00 inputs."""

import os
import tempfile
import unittest
from collections import Counter

from rote11 import common, jvm, rust, ts


class Slots(unittest.TestCase):
    def test_compat(self):
        self.assertEqual(rust.compat("1.0.228"), "1")
        self.assertEqual(rust.compat("0.2.191"), "0.2")
        self.assertEqual(rust.compat("0.0.7"), "0.0.7")
        self.assertEqual(rust.compat("1.0.0-alpha.1"), "1.0.0-alpha.1")

    def test_slotify_and_substitute_round_trip(self):
        text = '{"id":"serde@1.0.228|serde::Serialize|trait","x":"libc@0.2.191|libc/fn.f.html"}'
        slotted = rust.slotify(text)
        self.assertEqual(slotted, '{"id":"serde@~1|serde::Serialize|trait",'
                                  '"x":"libc@~0.2|libc/fn.f.html"}')
        out, missing = rust.substitute(slotted, {"serde@~1": "1.0.230", "libc@~0.2": "0.2.191"})
        self.assertEqual(out, '{"id":"serde@1.0.230|serde::Serialize|trait",'
                              '"x":"libc@0.2.191|libc/fn.f.html"}')
        self.assertEqual(missing, ())

    def test_substitute_refuses_unbound_slot(self):
        out, missing = rust.substitute("a@~1|a/struct.X.html", {})
        self.assertIsNone(out)
        self.assertEqual(missing, ["a@~1"])


class RustWitnesses(unittest.TestCase):
    def test_edge_class(self):
        line = "    let n = v.len(); Foo::new(); Bar"
        # `.len` after a dot: method call, type-dependent.
        self.assertEqual(rust.edge_class(line, 14, 3, "toolchain|alloc/vec/struct.Vec.html#method.len"), "t")
        # `Foo::new` to an associated item: type-relative.
        self.assertEqual(rust.edge_class(line, 26, 3, "x@1.0.0|x/struct.Foo.html#method.new"), "t")
        # `Bar` names its target: path.
        self.assertEqual(rust.edge_class(line, 33, 3, "x@1.0.0|x/struct.Bar.html"), "p")
        # The site text is `Bar` but the target is a variant named otherwise.
        self.assertEqual(rust.edge_class(line, 33, 3, "x@1.0.0|x/enum.E.html#variant.Baz"), "a")
        # Primitive pages move between core and std with the crate graph.
        self.assertEqual(rust.edge_class("x: usize", 3, 5, "toolchain|core/primitive.usize.html"), "m")
        self.assertEqual(rust.edge_class(None, 0, 1, "toolchain|core/x.html"), "t")

    def test_url_item_and_target_name(self):
        self.assertEqual(rust.url_item("memchr/memmem/struct.Finder.html"),
                         ("memchr::memmem::Finder", "struct"))
        self.assertEqual(rust.url_item("log/macro.debug.html"), ("log::debug", "macro"))
        self.assertEqual(rust.url_item("a/b/index.html"), ("a::b", "module"))
        self.assertIsNone(rust.url_item("src:lib.rs#1-2"))
        self.assertEqual(rust.target_name("a/struct.X.html#method.f"), "f")
        self.assertEqual(rust.target_name("a/b/index.html"), "b")
        self.assertIsNone(rust.target_name("src:lib.rs#1-2"))

    def test_negated_feature(self):
        self.assertFalse(rust.negated_feature('#[cfg(feature = "std")] fn f() {}'))
        self.assertFalse(rust.negated_feature('#[cfg(not(unix))] #[cfg(feature = "a")] fn f() {}'))
        self.assertTrue(rust.negated_feature('#[cfg(not(feature = "std"))] fn f() {}'))
        self.assertTrue(rust.negated_feature('#[cfg_attr(all(unix, not(feature = "x")), a)]'))
        self.assertTrue(rust.negated_feature('cfg_if! { if #[cfg(feature = "a")] { } else { } }'))

    def test_class_key_projects_features_and_normalizes_out_dir_path(self):
        m = {"cfgs": ['feature="a"', 'feature="unused"', "has_x"], "target": "t",
             "env_deps": ["OUT_DIR=$TARGET/debug/build/x/0123abcd/out", "HOME"],
             "env": {"CARGO_PKG_NAME": "x", "OUT_DIR": "$OUT_DIR"}}
        k1, rec = rust.class_key(m, ("a",), "rustc 1")
        self.assertEqual(rec["features"], ['feature="a"'])
        self.assertEqual(rec["build_cfgs"], ["has_x"])
        self.assertEqual(rec["env_reads"], ["HOME", "OUT_DIR=$OUT_DIR"])
        m2 = dict(m, cfgs=['feature="a"', "has_x"],
                  env_deps=["OUT_DIR=$TARGET/debug/build/x/ffff/out", "HOME"])
        self.assertEqual(rust.class_key(m2, ("a",), "rustc 1")[0], k1)
        self.assertNotEqual(rust.class_key(m2, ("a",), "rustc 2")[0], k1)


class Compare(unittest.TestCase):
    def test_keyed(self):
        bound = {"a": "1", "b": "2", "x": "9"}
        local = {"a": "1", "b": "3", "c": "4"}
        r = common.compare_keyed(bound, {"c": "cause"}, local, False, "absent")
        self.assertEqual((r.local, r.equal, r.different), (3, 1, 2))  # b differs, x extra
        self.assertEqual(dict(r.unbound), {"cause": 1})                # c; b counted as different
        r = common.compare_keyed({"a": "1"}, {}, {"a": "1", "c": "4"}, True, "absent")
        self.assertTrue(r.complete_violated)
        self.assertEqual(dict(r.unbound), {"absent": 1})

    def test_multiset(self):
        bound = {"s1": Counter({"t": 2}), "s2": Counter({"u": 1})}
        local = {"s1": Counter({"t": 1}), "s2": Counter({"v": 1}), "s3": Counter({"w": 1})}
        r = common.compare_multiset(bound, {"s3": "c3"}, local, False, "absent")
        self.assertEqual((r.local, r.equal, r.different), (3, 1, 2))
        self.assertEqual(dict(r.unbound), {"absent": 1, "c3": 1})

    def test_audit_flags_reads_outside_published_tables(self):
        with tempfile.TemporaryDirectory() as d:
            allowed = os.path.join(d, "shards")
            os.mkdir(allowed)
            open(os.path.join(allowed, "a"), "w").close()
            open(os.path.join(d, "dep.rs"), "w").close()
            audit = common.Audit([allowed])
            with audit:
                open(os.path.join(allowed, "a")).close()
                open(os.path.join(d, "dep.rs")).close()
            self.assertEqual(audit.opens, 2)
            self.assertEqual(sum(audit.violations.values()), 1)


class Jvm(unittest.TestCase):
    def test_member_name(self):
        self.assertEqual(jvm.member_name("a.B#f(int,java.lang.String)"), "f")
        self.assertEqual(jvm.member_name("a.B#FIELD"), "FIELD")
        self.assertIsNone(jvm.member_name("a.B"))

    def test_symbolic_names_the_defining_jar_only_in_the_witness(self):
        rec = {"jar_sha256": "a" * 64}
        by_sha = {"b" * 64: "g:dep:1.0"}
        self.assertEqual(jvm.symbolic(f"rel:{'a' * 64}|p.C#m()|method", rec, by_sha),
                         "self|p.C#m()|method")
        self.assertEqual(jvm.symbolic(f"rel:{'b' * 64}|q.D|class", rec, by_sha),
                         "x|g:dep:1.0|q.D|class")
        self.assertEqual(jvm.symbolic("toolchain|java.lang.String|class", rec, by_sha),
                         "toolchain|java.lang.String|class")

    def test_interface_table(self):
        decls = {"p.C|class": {"kind": "class", "signature": {"superclass": "p.B",
                                                              "interfaces": ["p.I"]}},
                 "p.C#m(int)|method": {"kind": "method", "signature": {"descriptor": "(I)V"}}}
        t = jvm.interface_table(decls)
        self.assertEqual(t["classes"], {"p.C": ["p.B", ["p.I"]]})
        self.assertEqual([m[:2] for m in t["members"]["m"]], [["p.C", "p.C#m(int)|method"]])

    def test_declaration_condition_includes_release_for_java_sources(self):
        # Java-sourced: declarations joined with javadoc at --release N carry `mr@N`.
        sh = {"declarations": {"p.A|class": [["v8", ["None@8"]], ["v11", ["None@11", "None@21"]]]},
              "exports": {}}
        self.assertEqual(jvm.decl_cond(sh, "None", 21), "None@21")
        self.assertIsNone(jvm.decl_cond(sh, "None", 17))     # not produced at 17: unbound, not empty
        # Class-file only: the multi-release selection alone.
        sh = {"declarations": {"p.A|class": [["v", ["None", "9"]]]}, "exports": {}}
        self.assertEqual(jvm.decl_cond(sh, "9", 17), "9")
        self.assertEqual(jvm.file_of("a/B.java:3:4:5"), "a/B.java")

    def test_variant_pairings_group_by_sources(self):
        rec = {"sources_sha256": "s" * 64, "variants": [
            {"release": 8}, {"release": 11, "sources_sha256": "s" * 64},
            {"release": 8, "sources_sha256": "t" * 64, "paired_by": {"release": "g:a:1-jre"}}]}
        g = jvm.variant_groups(rec)
        self.assertEqual(sorted(g), ["s" * 64, "t" * 64])
        self.assertEqual([v["release"] for v in g["s" * 64]], [8, 11])
        self.assertEqual(len(g["t" * 64]), 1)
        self.assertEqual(jvm.paired_name("a" * 64, "t" * 64), "a" * 64 + "~" + "t" * 64)


class TypeScript(unittest.TestCase):
    def test_merge_order(self):
        self.assertEqual(ts.merge_order("b|x & a|y"), "a|y & b|x")

    def test_symbolic_global_and_slots(self):
        lib = "toolchain|lib.es5.d.ts::Promise & toolchain|lib.es2015.promise.d.ts::Promise"
        self.assertEqual(ts.symbolic(lib, "r", {}),
                         "@global:Promise|toolchain|lib.es2015.promise.d.ts::Promise & "
                         "toolchain|lib.es5.d.ts::Promise")
        node = "@types/node@20.1.0|globals.d.ts::global.NodeJS.Timeout"
        owners = {"@types/node@20.1.0": set()}
        self.assertEqual(ts.symbolic(node, "r", owners),
                         "@global:NodeJS.Timeout|@types/node@*|globals.d.ts::global.NodeJS.Timeout")
        self.assertEqual(ts.symbolic("dep@1.2.3|index.d.ts::X", "r", {}), "dep@*|index.d.ts::X")
        self.assertTrue(ts.symbolic("toolchain|lib.es5.d.ts::A & r@1.0.0|a.d.ts::B", "r", {})
                        .startswith("@mixed:"))

    def test_walk_targets_only_touches_targets_and_links(self):
        fact = {"signature": ["a | b & c"], "links": [["X", "d@1.0.0|f::X"]],
                "target": "d@1.0.0|f::Y"}
        out = ts._walk_targets(fact, lambda t: "T")
        self.assertEqual(out, {"signature": ["a | b & c"], "links": [["X", "T"]], "target": "T"})


if __name__ == "__main__":
    unittest.main()
