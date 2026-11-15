"""Workload conversion and resolver URL mapping, against hand-written 00-shaped input."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from rote04 import paths, workload
from rote04.derive import resolve
from rote04.model import RESOLVER_DECL, RESOLVER_UNIT, Unit, decl_urls, digest, segment


class Urls(unittest.TestCase):
    def test_page_kinds(self):
        # rustdoc's cross-crate links use page kinds; 00's local links use JSON kinds
        self.assertEqual(decl_urls("a::b::f", "function"), ["a/b/fn.f.html", "a/b/function.f.html"])
        self.assertEqual(decl_urls("a::T", "type_alias"), ["a/type.T.html", "a/type_alias.T.html"])
        self.assertEqual(decl_urls("a::S", "struct"), ["a/struct.S.html"])
        self.assertEqual(decl_urls("a::m", "module"), ["a/m/index.html", "a/module.m.html"])

    def test_segment(self):
        self.assertEqual(segment("grep_cli::CommandError|struct"), "CommandError")
        self.assertEqual(segment("lone|module"), "lone")


class Convert(unittest.TestCase):
    ROW = {"key": "k" * 64, "self_key": "s" * 64, "crate": "demo",
           "package": {"name": "demo", "version": "1.0.0", "checksum": "c" * 64, "kind": "registry"},
           "facts_digest": "f" * 64, "facts_bytes": 10, "cpu_s": 1.5, "refs_cpu_s": 0.5}
    FACTS = {
        "declarations": {"demo::f|function": {"path": "demo::f", "kind": "function", "docs": "x"}},
        "exports": {"demo::f|function": {"path": "demo::f", "kind": "function", "target": "self|demo::f|function"}},
        "references": [
            {"file": "lib.rs", "line": 2, "col": 4, "len": 1, "target": "a" * 64 + "|demo/fn.f.html"},
            {"file": "lib.rs", "line": 1, "col": 4, "len": 1, "target": "a" * 64 + "|demo/fn.f.html"},
            {"file": "lib.rs", "line": 3, "col": 0, "len": 6, "target": "toolchain|std/x.html"}],
        "unresolved_exports": []}

    def test_convert_groups_references(self):
        rec = workload.convert(self.ROW, self.FACTS)
        self.assertEqual(rec["refs"]["a" * 64 + "|demo/fn.f.html"],
                         [2, digest([("lib.rs", 1, 4, 1), ("lib.rs", 2, 4, 1)])])
        self.assertEqual(rec["refs"]["toolchain|std/x.html"][0], 1)
        self.assertEqual(rec["decls"]["demo::f|function"][1], ["demo/fn.f.html", "demo/function.f.html"])
        self.assertEqual(rec["cpu"], {"declarations": 1.5, "references": 0.5})

    def test_unextracted_references_stay_unknown(self):
        rec = workload.convert(self.ROW, {**self.FACTS, "references": None})
        self.assertIsNone(rec["refs"])

    def test_resolution_of_converted_unit(self):
        rec = workload.convert(self.ROW, self.FACTS)
        target = Unit("a" * 64, "a" * 64, self.ROW["package"], "demo",
                      {dk: (v[0], tuple(v[1])) for dk, v in rec["decls"].items()}, {}, {})
        src = Unit("b" * 64, "b" * 64, self.ROW["package"], "user", {}, {},
                   {t: tuple(v) for t, v in rec["refs"].items()})
        g = next(g for g in src.groups if g[1] is not None)
        self.assertEqual(resolve(g, {"a" * 64: target}, RESOLVER_DECL), ("bound", "a" * 64, "decl:demo::f|function"))
        self.assertEqual(resolve(g, {"a" * 64: target}, RESOLVER_UNIT), ("bound", "a" * 64, "url:demo/fn.f.html"))
        self.assertEqual(resolve(g, {}, RESOLVER_DECL), ("unresolved", "a" * 64))
        ext = next(g for g in src.groups if g[1] is None)
        self.assertEqual(resolve(ext, {}, RESOLVER_DECL), ("external", "toolchain"))


class Requires00(unittest.TestCase):
    def test_missing_00_fails_clearly(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(paths, "EXP00_FACTS", Path(tmp) / "absent"):
                with self.assertRaises(SystemExit) as ctx:
                    workload.require_00()
        self.assertIn("Run 00 first", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
