"""Hand-computed expectations for the Rust interface proof (no 00 inputs needed)."""

import json
import unittest
from pathlib import Path

from rote11i import rust, rust_scip, rust_stubs, rust_truth

FIXTURE = Path(__file__).resolve().parents[1] / "rust" / "fixture"


def _varint(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def _field(no, wt, payload):
    if wt == 0:
        return _varint(no << 3) + _varint(payload)
    return _varint(no << 3 | 2) + _varint(len(payload)) + payload


class Stubs(unittest.TestCase):
    def setUp(self):
        doc = json.loads((FIXTURE / "dep.rustdoc.json").read_text())
        self.text, self.table, self.stats, self.pm = rust_stubs.generate(doc, "dep", rust_stubs.StdPaths(None))

    def test_items_at_definition_paths_with_reexport(self):
        t = self.text
        self.assertIn("#[doc(hidden)] pub mod walk {", t)        # private module, made nameable
        self.assertIn("pub struct WalkBuilder { __rote_private: () }", t)
        self.assertIn("pub use crate::walk::WalkBuilder;", t)
        self.assertIn("pub fn threads(&mut self, n: usize) -> &mut crate::walk::WalkBuilder { loop {} }", t)
        self.assertIn("fn req(&self);", t)                        # required trait method
        self.assertIn("fn ext(&self) -> u8 { loop {} }", t)       # provided trait method
        self.assertIn("impl crate::Ext for str {", t)
        self.assertEqual(self.stats["impls"], 2)
        self.assertFalse(self.pm)

    def test_interface_table(self):
        items = self.table["items"]
        self.assertEqual(items["dep::walk::WalkBuilder"]["url"], "dep/walk/struct.WalkBuilder.html")
        self.assertEqual(items["dep::walk::WalkBuilder::threads()"]["url"],
                         "dep/walk/struct.WalkBuilder.html#method.threads")
        self.assertEqual(items["dep::Ext::req()"]["url"], "dep/trait.Ext.html#method.req")
        self.assertEqual(items["dep::Point::x"]["url"], "dep/struct.Point.html#structfield.x")
        self.assertEqual(items["dep::Mode::Fast"]["url"], "dep/enum.Mode.html#variant.Fast")
        impl = next(r for r in self.table["impls"] if r.get("trait"))
        self.assertEqual((impl["self"], impl["trait"], impl["trait_crate"]), ("str", "Ext", "dep"))

    def test_type_rendering(self):
        s = rust_stubs.Stub({"index": {}, "paths": {}, "external_crates": {}}, "x", None)
        ty = {"borrowed_ref": {"lifetime": "'a", "is_mutable": True,
                               "type": {"slice": {"tuple": [{"primitive": "u8"}]}}}}
        self.assertEqual(s.ty(ty), "&'a mut [(u8,)]")
        fp = {"function_pointer": {"sig": {"inputs": [["_", {"generic": "T"}]], "output": None,
                                           "is_c_variadic": False},
                                   "generic_params": [], "header": {"is_unsafe": True, "abi": {"C": {"unwind": False}}}}}
        self.assertEqual(s.ty(fp), 'unsafe extern "C" fn(T)')
        qp = {"qualified_path": {"name": "Item", "args": None, "self_type": {"generic": "I"},
                                 "trait": {"path": "Iterator", "id": None, "args": None}}}
        self.assertEqual(s.ty(qp), "<I as Iterator>::Item")


class Scip(unittest.TestCase):
    def test_decode_and_parse(self):
        occ = _field(1, 2, b"".join(_varint(x) for x in (3, 4, 9))) + \
            _field(2, 2, b"rust-analyzer cargo dep 1.0.0 walk/impl#[`WalkBuilder<'a>`][Ext]req().") + \
            _field(3, 0, 0)
        sym = _field(1, 2, b"x") + _field(4, 2, _field(1, 2, b"y") + _field(3, 0, 1))
        doc = _field(1, 2, b"own/src/main.rs") + _field(2, 2, occ) + _field(3, 2, sym) + _field(6, 0, 1)
        docs = rust_scip.read_index(_field(2, 2, doc))
        self.assertEqual(docs[0]["path"], "own/src/main.rs")
        o = docs[0]["occurrences"][0]
        self.assertEqual(o["range"], [3, 4, 3, 9])
        self.assertEqual(docs[0]["symbols"][0]["implements"], ["y"])
        pkg, ver, descs = rust_scip.parse_symbol(o["symbol"])
        self.assertEqual((pkg, ver), ("dep", "1.0.0"))
        self.assertEqual(descs, [("walk", "/"), (("WalkBuilder<'a>", "Ext"), "impl"), ("req", "().")])
        self.assertIsNone(rust_scip.parse_symbol("local 7"))


class Mapping(unittest.TestCase):
    def setUp(self):
        doc = json.loads((FIXTURE / "dep.rustdoc.json").read_text())
        _t, self.table, _s, _p = rust_stubs.generate(doc, "dep", rust_stubs.StdPaths(None))
        self.info = {"own_names": {("app", ".")}, "names": {("dep", "1.0.0"): "dep@1.0.0"},
                     "tables": {"dep@1.0.0": self.table}, "dep_release": {}}

    def target(self, sym):
        return rust.client_target("rust-analyzer cargo " + sym, self.info)

    def test_symbols_to_urls(self):
        S = "dep/walk/struct.WalkBuilder.html"
        self.assertEqual(self.target("dep 1.0.0 walk/WalkBuilder#"), ("dependency", "dep@1.0.0", S))
        self.assertEqual(self.target("dep 1.0.0 walk/impl#[WalkBuilder]threads()."),
                         ("dependency", "dep@1.0.0", S + "#method.threads"))
        # A call resolved to a trait impl's method is named by the trait method.
        self.assertEqual(self.target("dep 1.0.0 impl#[str][Ext]req()."),
                         ("dependency", "dep@1.0.0", "dep/trait.Ext.html#method.req"))
        self.assertEqual(self.target("dep 1.0.0 Point#x."),
                         ("dependency", "dep@1.0.0", "dep/struct.Point.html#structfield.x"))
        self.assertEqual(self.target("dep 1.0.0 crate/"), ("dependency", "dep@1.0.0", "dep/index.html"))
        self.assertEqual(self.target("app . main().")[0], "own")
        self.assertEqual(self.target("std https://github.com/rust-lang/rust/library/std vec/Vec#")[0],
                         "toolchain")
        self.assertEqual(self.target("dep 1.0.0 nothing/Here#")[0], "dependency-unmapped")


class Truth(unittest.TestCase):
    def test_classify(self):
        arts = {"libbstr-c871": "bstr@1.13.0"}
        self.assertEqual(rust_truth.classify_target(
            "rote-extern://libbstr-c871.rmeta/bstr/ext_vec/trait.ByteVec.html#tymethod.x", arts),
            ("dependency", "bstr@1.13.0", "bstr/ext_vec/trait.ByteVec.html#method.x"))
        self.assertEqual(rust_truth.classify_target(
            "https://docs.rs/anyhow/1.0.103/anyhow/macro.bail.html", arts, {"anyhow": {"anyhow@1.0.103"}}),
            ("dependency", "anyhow@1.0.103", "anyhow/macro.bail.html"))
        self.assertEqual(rust_truth.classify_target(
            "https://doc.rust-lang.org/nightly/std/primitive.bool.html", arts)[0], "toolchain")
        self.assertEqual(rust_truth.classify_target("lowargs.rs.html#233-253", arts)[0], "own")

    def test_kinds(self):
        self.assertEqual(rust_truth.ref_kind("x/struct.A.html#method.f", "."), "method call (type-dependent)")
        self.assertEqual(rust_truth.ref_kind("x/struct.A.html#method.f", ":"), "associated fn via path")
        self.assertEqual(rust_truth.ref_kind("x/macro.m.html", ""), "macro_rules! macro")

    def test_link_and_use_helpers(self):
        self.assertTrue(rust._multi_namespace("serde_derive/derive.Serialize.html",
                                              "serde_core/ser/trait.Serialize.html"))
        self.assertFalse(rust._multi_namespace("a/struct.X.html", "a/trait.X.html"))
        self.assertTrue(rust._multi_namespace("a/fn.X.html", "a/type.X.html"))
        self.assertEqual(rust._strip_generics("std::path::Path"), "Path")
        self.assertEqual(rust._strip_generics("Options<'a>"), "Options")
        lines = ["pub(crate) use {", "  serde::{", "    Serialize,", "  },", "};", "fn f() {", "  x;"]
        self.assertTrue(rust._in_use(lines, 3))
        self.assertFalse(rust._in_use(lines, 7))
        self.assertTrue(rust._in_derive("#[derive(Debug, Serialize)]", 16))
        self.assertFalse(rust._in_derive("let x = derive(a);", 15))


if __name__ == "__main__":
    unittest.main()
