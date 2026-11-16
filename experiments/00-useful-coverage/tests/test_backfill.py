"""Producer-backfill store (evaluation-v2) against hand-computed expectations."""

import hashlib
import os
import tempfile
import unittest
from unittest import mock

from rote00 import backfill, facts, producer, projection
from tests.test_facts import DOC, NORM
from tests.test_v2 import CFGS

K1 = "1" * 64
K2 = "2" * 64
K3 = "3" * 64


class ProducerPlanTests(unittest.TestCase):
    def test_sparse_index_paths_follow_cargo_layout(self):
        self.assertEqual(producer.index_path("a"), "1/a")
        self.assertEqual(producer.index_path("ab"), "2/ab")
        self.assertEqual(producer.index_path("abc"), "3/a/abc")
        self.assertEqual(producer.index_path("Serde_JSON"), "se/rd/serde_json")

    def test_all_features_adds_implicit_optional_dependency_features(self):
        entry = {"features": {"default": ["std"], "std": [], "x": ["dep:foo"]},
                 "features2": {"y": ["bar/z"]},
                 "deps": [{"name": "foo", "optional": True}, {"name": "bar", "optional": True},
                          {"name": "baz", "optional": False}]}
        # foo is named as dep:foo, so it has no implicit feature; bar only as
        # bar/z, so it keeps one; baz is not optional.
        self.assertEqual(producer.all_features(entry), ["bar", "default", "std", "x", "y"])

    def test_root_manifest_pins_the_release(self):
        text = producer.root_manifest("aho-corasick", "1.1.4", "all", ["std", "perf"])
        self.assertIn('"aho-corasick" = { version = "=1.1.4", features = ["std", "perf"] }',
                      text)
        self.assertIn("[workspace]", text)
        self.assertIn('"x" = { version = "=1.0.0" }',
                      producer.root_manifest("x", "1.0.0", "default", []))

    def test_producer_key_digests_the_whole_producer_context(self):
        rows = [["memchr", "2.7.6", "ab"]]
        got = producer.producer_key("aho-corasick@1.1.4", "dd", "default-t", "default", "t",
                                    [], "2025-10-28T21:09:48Z", rows, "rustc X")
        text = ('{"checksum":"dd","lock":[["memchr","2.7.6","ab"]],'
                '"policy":"publish-time-max-v1",'
                '"profile":{"feature_list":[],"features":"default","id":"default-t",'
                '"target":"t"},"publish_time":"2025-10-28T21:09:48Z",'
                '"release":"aho-corasick@1.1.4","scheme":"cargo-producer-v1",'
                '"toolchain":"rustc X"}')
        self.assertEqual(got, hashlib.sha256(text.encode()).hexdigest())
        other = producer.producer_key("aho-corasick@1.1.4", "dd", "default-t", "default", "t",
                                      [], "2025-10-28T21:09:48Z", [["memchr", "2.7.5", "cd"]],
                                      "rustc X")
        self.assertNotEqual(got, other)  # a different resolution is a different producer run

    def test_profiles_cross_feature_modes_and_targets(self):
        spec = {"feature_modes": ["default", "all"], "targets": ["a", "b"]}
        self.assertEqual(producer.profiles(spec), [("default-a", "default", "a"),
                                                   ("default-b", "default", "b"),
                                                   ("all-a", "all", "a"),
                                                   ("all-b", "all", "b")])


class ReleaseIdentityFactsTests(unittest.TestCase):
    def test_identity_naming_merges_contexts_that_exact_naming_splits(self):
        a = {"/abs/target/deps/libdep-x.rmeta": K1}
        b = {"/abs/target/deps/libdep-x.rmeta": K2}
        ident = {"/abs/target/deps/libdep-x.rmeta": "dep@1.0.0"}
        exact_a = facts.declarations(facts.Doc(DOC, NORM, a))
        exact_b = facts.declarations(facts.Doc(DOC, NORM, b))
        self.assertNotEqual(facts.digest(exact_a), facts.digest(exact_b))
        occ = [{"file": "lib.rs", "line": 1, "col": 0, "len": 3, "target": f"{K1}|dep/x.html"},
               {"file": "lib.rs", "line": 2, "col": 0, "len": 3, "target": f"{K3}|src:lib.rs#1-1"}]
        rel = facts.release_parts(DOC, NORM, ident, occ, {K1: "dep@1.0.0", K3: "demo@1.0.0"})
        self.assertEqual(rel["declarations"]["demo::inner::Thing|struct"]["links"],
                         {"Remote": "dep@1.0.0|dep::Remote|trait"})
        self.assertEqual([o["target"] for o in rel["references"]],
                         ["dep@1.0.0|dep/x.html", "demo@1.0.0|src:lib.rs#1-1"])
        self.assertIsNone(facts.release_parts(DOC, NORM, ident, None, {})["references"])

    def test_release_identity_labels_non_registry_units(self):
        self.assertEqual(facts.release_identity({"kind": "registry", "name": "a",
                                                 "version": "1.0.0"}, "a"), "a@1.0.0")
        self.assertEqual(facts.release_identity({"kind": "private"}, "tool"), "private:tool")


def unit(key, pk, name, version="1.0.0", target="aarch64-apple-darwin", cfgs=(), env=None,
         externs=(), extern_names=(), env_deps=None, out_dir=None, tool="rustdoc"):
    material = {"scheme": "invocation-closure-v1", "tool": tool,
                "package": {"kind": "registry", "name": name, "version": version,
                            "checksum": "c-" + version},
                "crate_name": name, "crate_types": ["lib"], "edition": "2021",
                "target": target, "cfgs": list(cfgs), "codegen": [], "other_args": [],
                "sources": [f"$REGISTRY/i/{name}-{version}/src/lib.rs"],
                "env": dict(env or {"CARGO_PKG_VERSION": version}), "out_dir_digest": out_dir}
    if env_deps is not None:
        material["env_deps"] = env_deps
    return {"key": key, "projected_key": pk, "tool": tool, "crate": name, "target": target,
            "package": material["package"], "externs": list(externs),
            "extern_names": list(extern_names), "material": material}


class ApplicabilityTests(unittest.TestCase):
    """cargo-producer-apply-v1's decomposition, A1-A7, on hand-built units."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        sources = {"lib": "pub fn f() {}\n",
                   "ossy": "#[cfg(target_os = \"linux\")] pub fn h() {}\n",
                   "dep": "pub struct D;\n"}
        for name, text in sources.items():
            d = os.path.join(self.tmp.name, f"{name}-1.0.0", "src")
            os.makedirs(d)
            with open(os.path.join(d, "lib.rs"), "w") as handle:
                handle.write(text)
        projection.scan_package.cache_clear()
        root = self.tmp.name
        patch = mock.patch.object(
            backfill, "package_dir",
            lambda p: os.path.join(root, f"{p['name']}-{p['version']}")
            if os.path.isdir(os.path.join(root, f"{p['name']}-{p['version']}")) else None)
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(self.tmp.cleanup)

    def side(self, rows):
        return backfill.Side(rows, {"toolchain": {"rustc": "rustc X"}}, CFGS)

    def pair(self, u_kw=None, p_kw=None, u_dep=None, p_dep=None):
        u_dep = u_dep or unit("ud", "pd", "dep", tool="rustc")
        p_dep = p_dep or unit("ud", "pd", "dep", tool="rustc")
        u = unit("uk", "PK", "lib", externs=[u_dep["key"]], extern_names=["dep"],
                 **(u_kw or {}))
        p = unit("pk", "PK", "lib", externs=[p_dep["key"]], extern_names=["dep"],
                 **(p_kw or {}))
        cs, ps = self.side([u, u_dep]), self.side([p, p_dep])
        return backfill.failing_checks(u, cs, p, ps)

    def test_equal_contexts_fail_no_check(self):
        self.assertEqual(self.pair(), [])

    def test_feature_unification_is_a4(self):
        self.assertEqual(self.pair(u_kw={"cfgs": ['feature="std"']},
                                   p_kw={"cfgs": ['feature="default"', 'feature="std"']}),
                         ["A4 features"])

    def test_build_script_cfgs_and_out_dir_are_a5(self):
        self.assertEqual(self.pair(u_kw={"cfgs": ["has_atomics"]}), ["A5 build-script outputs"])
        # A non-empty OUT_DIR also keeps the full triple in the projection.
        self.assertEqual(self.pair(u_kw={"out_dir": "aa"}, p_kw={"out_dir": "bb"}),
                         ["A5 build-script outputs"])

    def test_env_reads_are_a3(self):
        self.assertEqual(self.pair(u_kw={"env_deps": ["MACOSX_DEPLOYMENT_TARGET=11.0"]},
                                   p_kw={"env_deps": ["MACOSX_DEPLOYMENT_TARGET"]}),
                         ["A3 env reads"])

    def test_target_counts_only_when_observed(self):
        linux = "x86_64-unknown-linux-gnu"
        # `lib` names no target cfg: darwin and linux project equally (64-bit LE).
        self.assertEqual(self.pair(p_kw={"target": linux}), [])
        u = unit("u", "x", "ossy")
        p = unit("p", "y", "ossy", target=linux)
        self.assertEqual(backfill.failing_checks(u, self.side([u]), p, self.side([p])),
                         ["A6 target"])

    def test_dependency_version_and_context_are_a7(self):
        newer = unit("pd2", "pd2", "dep", version="1.0.1", tool="rustc")
        self.assertEqual(self.pair(p_dep=newer), ["A7 dependency versions"])
        same_release_other_features = unit("pd3", "pd3", "dep", tool="rustc",
                                           cfgs=['feature="x"'])
        self.assertEqual(self.pair(p_dep=same_release_other_features),
                         ["A7 dependency contexts"])

    def test_rules(self):
        u = {"key": "a", "projected_key": "P"}
        self.assertEqual(backfill.rules(u, {"key": "a", "projected_key": "P"}, []),
                         {"exact": True, "apply": True, "shallow": True})
        self.assertEqual(backfill.rules(u, {"key": "b", "projected_key": "P"}, []),
                         {"exact": False, "apply": True, "shallow": True})
        self.assertEqual(backfill.rules(u, {"key": "b", "projected_key": "Q"},
                                        ["A7 dependency contexts"]),
                         {"exact": False, "apply": False, "shallow": True})
        self.assertEqual(backfill.rules(u, {"key": "b", "projected_key": "Q"},
                                        ["A4 features", "A7 dependency contexts"]),
                         {"exact": False, "apply": False, "shallow": False})
        self.assertEqual(backfill.first_cause(["A7 dependency versions", "A4 features"]),
                         "A4 features")


class SoundnessTests(unittest.TestCase):
    def entry(self, apply, fails, parts, profile="p1"):
        return {"run": "r", "release": "x@1", "profile": profile,
                "rules": {"exact": False, "apply": apply, "shallow": apply},
                "fails": fails, "parts": dict(zip(backfill.PARTS, parts)),
                "inconsistent": bool(apply) == bool(fails)}

    def test_table_failures_and_causes(self):
        sound = [
            self.entry(True, [], [True, True, True, True]),                     # applicable, equal
            self.entry(True, [], [True, False, True, True]),                    # FAILURE (exports)
            self.entry(False, ["A4 features"], [True, True, True, True]),        # loose
            self.entry(False, ["A4 features", "A7 dependency versions"],
                       [False, True, True, False], profile="p2"),
        ]
        s = backfill.summarize_soundness(sound, [("p1", "default", "t"), ("p2", "all", "t")])
        self.assertEqual(s["table"]["apply"]["declarations"],
                         {"applicable_equal": 2, "inapplicable_equal": 1,
                          "inapplicable_different": 1})
        self.assertEqual(s["table"]["apply"]["exports"],
                         {"applicable_equal": 1, "applicable_different": 1,
                          "inapplicable_equal": 2})
        self.assertEqual(s["failure_count"], 1)
        self.assertEqual(s["inconsistent"], 0)
        anyp = s["causes"]["any part"]
        self.assertEqual(anyp["differing"], 2)
        self.assertEqual(anyp["unexplained"], 1)  # the failure: no check explains it
        self.assertEqual(anyp["involved"], {"features (unification)": 1,
                                            "dependency versions": 1})
        self.assertEqual(anyp["sole"], {})
        self.assertEqual(s["checks_failing_on_equal_facts"], {"A4 features": 1})
        self.assertEqual(s["by_profile"]["p1"], {"comparisons": 3, "all_parts_equal": 2,
                                                 "applicable": 2, "exact_equal_keys": 0})


class ScaleTests(unittest.TestCase):
    def test_extrapolation_multiplies_versions_by_measured_mean(self):
        cost = {"_per_release": {"a@1.0.0": {"cpu_s": 10.0, "bytes": 100},
                                 "a@2.0.0": {"cpu_s": 20.0, "bytes": 300},
                                 "b@0.1.0": {"cpu_s": 4.0, "bytes": 50}}}
        index = {"a": [{"yanked": False}] * 5 + [{"yanked": True}],
                 "b": [{"yanked": False}] * 2}
        with mock.patch.object(producer, "index_entries", lambda n: index[n]):
            got = backfill.extrapolate(None, cost)
        # a: 6 versions x mean 15 s = 90 s, 6 x 200 B; b: 2 x 4 s = 8 s, 2 x 50 B.
        self.assertEqual(got["published_versions"], 8)
        self.assertEqual(got["non_yanked_versions"], 7)
        self.assertAlmostEqual(got["cpu_s"], 98.0)
        self.assertAlmostEqual(got["store_bytes"], 1300.0)
        self.assertEqual(got["largest"][0], {"crate": "a", "versions": 6, "cpu_s": 90.0})


if __name__ == "__main__":
    unittest.main()
