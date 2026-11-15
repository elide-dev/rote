"""evaluation-v2 candidates against hand-computed expectations."""

import os
import tempfile
import unittest

from rote00 import analyze, buildscripts, projection, v2

DARWIN = ["target_os=\"macos\"", "target_family=\"unix\"", "unix", "target_arch=\"aarch64\"",
          "target_pointer_width=\"64\"", "target_endian=\"little\""]
LINUX = ["target_os=\"linux\"", "target_family=\"unix\"", "unix", "target_arch=\"x86_64\"",
         "target_pointer_width=\"64\"", "target_endian=\"little\""]
CFGS = {"aarch64-apple-darwin": DARWIN, "x86_64-unknown-linux-gnu": LINUX}


def row(key, tool, name, target, externs=(), out_dir=None, kind="registry", cfgs=()):
    return {"key": key, "tool": tool, "crate": name, "target": target,
            "package": {"kind": kind, "name": name, "version": "1.0.0"},
            "externs": list(externs), "extern_names": [e[:3] for e in externs],
            "material": {"tool": tool, "target": target, "cfgs": list(cfgs), "env": {},
                         "out_dir_digest": out_dir, "package": {"name": name}}}


class ProjectionKeyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = self.tmp.name
        sources = {
            # `pure` never names a target cfg; `unixy` names only `unix`, which
            # both targets set; `ossy` names target_os, which differs.
            "pure": "pub fn f() {}\n",
            "unixy": "#[cfg(unix)] pub fn g() {}\n",
            "ossy": "#[cfg(target_os = \"linux\")] pub fn h() {}\n",
        }
        for name, text in sources.items():
            os.makedirs(os.path.join(root, name, "src"))
            with open(os.path.join(root, name, "src", "lib.rs"), "w") as handle:
                handle.write(text)
        # A build script and a test that name target_os must not count.
        with open(os.path.join(root, "pure", "build.rs"), "w") as handle:
            handle.write("fn main() { if cfg!(target_os = \"macos\") {} }\n")
        os.makedirs(os.path.join(root, "pure", "tests"))
        with open(os.path.join(root, "pure", "tests", "t.rs"), "w") as handle:
            handle.write("#[cfg(windows)] fn t() {}\n")
        projection.scan_package.cache_clear()
        self.projector = projection.Projector(
            CFGS, lambda p: os.path.join(root, p["name"]), "rustc test")

    def tearDown(self):
        self.tmp.cleanup()

    def keys(self, target, out_dir=None):
        rows = [row("pure-" + target, "rustc", "pure", target, out_dir=out_dir),
                row("unixy-" + target, "rustc", "unixy", target, externs=["pure-" + target]),
                row("ossy-" + target, "rustc", "ossy", target, externs=["pure-" + target]),
                row("doc-unixy-" + target, "rustdoc", "unixy", target,
                    externs=["pure-" + target])]
        return self.projector.keys(rows)

    def test_scan_ignores_build_script_and_tests(self):
        self.assertEqual(self.projector.referenced({"name": "pure"}), frozenset())
        self.assertEqual(self.projector.referenced({"name": "ossy"}), {"target_os"})

    def test_target_dropped_only_when_unobservable(self):
        mac, mac_doc = self.keys("aarch64-apple-darwin")
        lin, lin_doc = self.keys("x86_64-unknown-linux-gnu")
        self.assertEqual(mac["pure-aarch64-apple-darwin"], lin["pure-x86_64-unknown-linux-gnu"])
        # unix is set on both targets, and its extern projects equally.
        self.assertEqual(mac["unixy-aarch64-apple-darwin"],
                         lin["unixy-x86_64-unknown-linux-gnu"])
        self.assertEqual(mac_doc["doc-unixy-aarch64-apple-darwin"],
                         lin_doc["doc-unixy-x86_64-unknown-linux-gnu"])
        self.assertNotEqual(mac["ossy-aarch64-apple-darwin"],
                            lin["ossy-x86_64-unknown-linux-gnu"])

    def test_generated_code_keeps_triple_and_splits_dependents(self):
        mac, _ = self.keys("aarch64-apple-darwin", out_dir="d" * 64)
        lin, _ = self.keys("x86_64-unknown-linux-gnu", out_dir="d" * 64)
        self.assertNotEqual(mac["pure-aarch64-apple-darwin"], lin["pure-x86_64-unknown-linux-gnu"])
        self.assertNotEqual(mac["unixy-aarch64-apple-darwin"],
                            lin["unixy-x86_64-unknown-linux-gnu"])
        # An empty OUT_DIR is not generated code.
        mac, _ = self.keys("aarch64-apple-darwin", out_dir=projection.EMPTY_TREE)
        lin, _ = self.keys("x86_64-unknown-linux-gnu", out_dir=projection.EMPTY_TREE)
        self.assertEqual(mac["pure-aarch64-apple-darwin"], lin["pure-x86_64-unknown-linux-gnu"])

    def test_private_units_are_not_projected(self):
        rows = [row("p", "rustc", "app", "aarch64-apple-darwin", kind="private")]
        self.assertEqual(self.projector.keys(rows)[0], {"p": "p"})


class ProjectionFactsTests(unittest.TestCase):
    A, B = "a" * 64, "b" * 64
    PA, PB = "1" * 64, "2" * 64

    def test_rewrite_resorts_member_lists(self):
        part = {"x": {"impls": [f"impl:{self.A}|t::T|trait:for:h", f"impl:{self.B}|u::U|trait:for:h"],
                      "id": f"{self.A}|t::T|trait"}}
        out = projection.rewrite(part, {self.A: self.PB, self.B: self.PA})
        self.assertEqual(out["x"]["impls"], [f"impl:{self.PA}|u::U|trait:for:h",
                                             f"impl:{self.PB}|t::T|trait:for:h"])
        self.assertEqual(out["x"]["id"], f"{self.PB}|t::T|trait")

    def test_ambiguous_mapping_refuses_deprojection(self):
        back, ambiguous = projection.inverse({self.A: self.PA, self.B: self.PA})
        self.assertEqual(ambiguous, {self.PA})
        self.assertIsNone(projection.deproject({"id": f"{self.PA}|t::T|trait"}, back, ambiguous))
        back, ambiguous = projection.inverse({self.A: self.PA, self.B: self.PB})
        self.assertEqual(projection.deproject({"id": f"{self.PB}|t::T|trait"}, back, ambiguous),
                         {"id": f"{self.B}|t::T|trait"})

    def test_collision_detection(self):
        def unit(key, pk, decl):
            return {"key": key, "projected_key": pk,
                    "projected_part_digests": {"declarations": decl, "exports": "e"}}
        entries = [("p/host", unit("k1", "P", "d1")), ("q/linux", unit("k2", "P", "d1")),
                   ("p/host", unit("k3", "Q", "d2")), ("r/host", unit("k4", "Q", "d3"))]
        groups, conflicts = projection.soundness(entries)
        self.assertEqual(len(groups["P"]["exact"]), 2)
        self.assertEqual([(c["projected_key"], c["parts"], c["exact_keys"]) for c in conflicts],
                         [("Q", ["declarations"], 2)])


# Closure for partial answers: doc units dA, dB, dC with rmeta units A, B, C.
# dA depends on B; dC depends on B. CPU: rmeta A=1, B=2, C=4; docs 0.5 each.
def unit(key, tool, cpu, externs=(), crate=None, self_key=None, refs=0.25):
    return {"key": key, "tool": tool, "package": {"kind": "registry"}, "crate": crate or key,
            "cpu_s": cpu, "externs": list(externs), "self_key": self_key or key,
            "refs_cpu_s": refs}


UNITS = [unit("A", "rustc", 1.0, ["B"]), unit("B", "rustc", 2.0), unit("C", "rustc", 4.0, ["B"]),
         unit("dA", "rustdoc", 0.5, ["B"], crate="a", self_key="A"),
         unit("dB", "rustdoc", 0.5, crate="b", self_key="B"),
         unit("dC", "rustdoc", 0.5, ["B"], crate="c", self_key="C")]


class PartialAnswerTests(unittest.TestCase):
    LOCAL = {
        "dA": {"exports": {"a::Xa|fn": {"path": "a::Xa", "kind": "fn"}},
               "references": [{"file": "a.rs", "line": 1, "col": 0, "len": 1, "target": "T"}]},
        "dB": {"exports": {"b::Xb|fn": {"path": "b::Xb", "kind": "fn"}},
               "references": [{"file": "b.rs", "line": 2, "col": 0, "len": 1, "target": "T"}]},
        "dC": {"exports": {"c::Y|fn": {"path": "c::Y", "kind": "fn"}},
               "references": [{"file": "c.rs", "line": 3, "col": 0, "len": 1, "target": "T"}]},
    }

    def setUp(self):
        self.graph = analyze.RunGraph({"summary": {"units": UNITS}})
        self.closures = v2.Closures(self.graph)
        self.scope = [u for u in UNITS if u["tool"] == "rustdoc"]

    def test_merged_answer_equals_local_answer(self):
        store = {"dA": self.LOCAL["dA"], "dB": self.LOCAL["dB"]}  # dC uncovered
        merged = lambda k: store[k] if k in store else self.LOCAL[k]
        for op, q in (("prefix", "X"), ("references", "T")):
            self.assertEqual(analyze.answer(op, q, self.scope, merged),
                             analyze.answer(op, q, self.scope, self.LOCAL.get))
        self.assertEqual(analyze.answer("prefix", "X", self.scope, merged),
                         [("a", "a::Xa", "fn"), ("b", "b::Xb", "fn")])

    def test_wrong_reused_part_is_detected(self):
        store = {"dA": {"exports": {}, "references": []}}
        merged = lambda k: store[k] if k in store else self.LOCAL[k]
        self.assertNotEqual(analyze.answer("prefix", "X", self.scope, merged),
                            analyze.answer("prefix", "X", self.scope, self.LOCAL.get))

    def test_local_work_share(self):
        # Whole scope: docs 1.5 + closure {B} = 2 -> 3.5. Uncovered dC: 0.5 + B 2 = 2.5.
        self.assertAlmostEqual(self.closures.cost(self.scope, "prefix"), 3.5)
        dC = [u for u in self.scope if u["key"] == "dC"]
        self.assertAlmostEqual(self.closures.cost(dC, "prefix"), 2.5)
        # References use the link-to-definition replay cost (0.25 per doc unit).
        self.assertAlmostEqual(self.closures.cost(self.scope, "references"), 2.75)

    def test_missing_references_refuse_instead_of_empty(self):
        facts = dict(self.LOCAL, dC={"exports": {}, "references": None})
        got = analyze.answer("references", "T", self.scope, facts.get)
        self.assertTrue(analyze.is_refused(got))
        self.assertEqual(got["units"], ["c"])
        self.assertTrue(analyze.is_refused(analyze.answer("prefix", "X", self.scope,
                                                          {"dA": self.LOCAL["dA"]}.get)))


def graph_units():
    """Unit graph: lib `foo` with a build script, run for `platform`."""
    profile = {"name": "dev", "opt_level": "0"}
    reg = "registry+https://github.com/rust-lang/crates.io-index#"
    return lambda platform, features=("std",): {"units": [
        {"pkg_id": reg + "foo@1.0.0", "mode": "build", "platform": None,
         "target": {"kind": ["custom-build"], "name": "build-script-build"},
         "features": list(features), "profile": profile, "dependencies": []},
        {"pkg_id": reg + "foo@1.0.0", "mode": "run-custom-build", "platform": platform,
         "target": {"kind": ["custom-build"], "name": "build-script-build"},
         "features": list(features), "profile": profile, "dependencies": [{"index": 0}]},
        {"pkg_id": reg + "foo@1.0.0", "mode": "check", "platform": platform,
         "target": {"kind": ["lib"], "name": "foo"}, "features": list(features),
         "profile": profile, "dependencies": [{"index": 1}]},
    ]}


def bs_rows(target, compile_key="bsfoo", out_cfg="has_x", out_dir="o" * 64, size=100):
    pkg = {"kind": "registry", "name": "foo", "version": "1.0.0"}
    return [
        {"key": compile_key, "tool": "rustc", "crate": "build_script_build", "package": pkg,
         "target": buildscripts.HOST, "cpu_s": 2.0, "externs": ["bdep"],
         "material": {"cfgs": ['feature="std"'], "env": {}}},
        {"key": "bdep", "tool": "rustc", "crate": "bdep", "cpu_s": 1.0, "externs": [],
         "package": {"kind": "registry", "name": "bdep", "version": "1.0.0"},
         "target": buildscripts.HOST, "material": {"cfgs": [], "env": {}}},
        {"key": "foo-" + target, "tool": "rustc", "crate": "foo", "package": pkg,
         "target": target, "cpu_s": 4.0, "externs": [], "out_dir_bytes": size,
         "material": {"cfgs": ['feature="std"', out_cfg], "out_dir_digest": out_dir,
                      "env": {"CARGO_PKG_NAME": "foo", "OUT_DIR": "$OUT_DIR", "FOO_V": "1"}}},
    ]


class BuildScriptTests(unittest.TestCase):
    LINUX = "x86_64-unknown-linux-gnu"

    def records(self, target, **kw):
        timing = [{"i": 1, "mode": "run-custom-build", "name": "foo", "version": "1.0.0",
                   "duration": 0.5}]
        return buildscripts.runs(graph_units()(target), bs_rows(target, **kw), timing)

    def test_outputs_and_key(self):
        (rec,) = self.records(self.LINUX)
        self.assertEqual(rec["compile_key"], "bsfoo")
        self.assertEqual(rec["outputs"], {"cfgs": ["has_x"], "env": {"FOO_V": "1"},
                                          "out_dir_digest": "o" * 64})
        self.assertEqual(rec["out_dir_bytes"], 100)
        self.assertEqual(rec["wall_s"], 0.5)
        self.assertIsNotNone(rec["bk"])
        # Same script, same platform: same key in another project. Another
        # platform or another compiled script: another key.
        self.assertEqual(self.records(self.LINUX)[0]["bk"], rec["bk"])
        self.assertNotEqual(self.records(buildscripts.HOST)[0]["bk"], rec["bk"])
        self.assertNotEqual(self.records(self.LINUX, compile_key="bsfoo2")[0]["bk"], rec["bk"])

    def test_collision_with_different_outputs_is_a_conflict(self):
        good = buildscripts.soundness({"p/linux": self.records(self.LINUX),
                                       "q/linux": self.records(self.LINUX)})
        self.assertEqual(good, [])
        bad = buildscripts.soundness({"p/linux": self.records(self.LINUX),
                                      "q/linux": self.records(self.LINUX, out_cfg="has_y")})
        self.assertEqual([c["runs"] for c in bad], [["p/linux", "q/linux"]])

    def test_reused_outputs_skip_compile_and_run(self):
        rows = bs_rows(self.LINUX)
        graph = analyze.RunGraph({"summary": {"units": rows}})
        closures = v2.Closures(graph)
        recs = self.records(self.LINUX)
        # Local: compile script (2) + its build-dependency (1), run 0.5 + 0.25 unattributed.
        keys, cpu, wall = v2.build_script_context(graph, closures, 0.75, recs, set())
        self.assertEqual(keys, {"bsfoo", "bdep"})
        self.assertAlmostEqual(cpu, 3.0)
        self.assertAlmostEqual(wall, 0.75)
        # Fetched: nothing compiled, only the unattributed wall stays local.
        keys, cpu, wall = v2.build_script_context(graph, closures, 0.75, recs, {recs[0]["bk"]})
        self.assertEqual((keys, cpu), (set(), 0.0))
        self.assertAlmostEqual(wall, 0.25)
        # v1 charge: everything.
        keys, cpu, wall = v2.build_script_context(graph, closures, 0.75, recs, None)
        self.assertAlmostEqual(cpu + wall, 3.75)

    def test_private_scripts_are_never_keyed(self):
        g = graph_units()(self.LINUX)
        for u in g["units"]:
            u["pkg_id"] = "path+file:///x#foo@1.0.0"
        (rec,) = buildscripts.runs(g, bs_rows(self.LINUX), [])
        self.assertIsNone(rec["bk"])


if __name__ == "__main__":
    unittest.main()
