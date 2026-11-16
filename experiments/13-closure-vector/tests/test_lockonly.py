"""Hand-computed expectations for lock-only establishment (no 00/12 inputs needed)."""

import json
import unittest

from rote13 import cargo, jvm, npm

LINUX = ["unix", 'target_os="linux"', 'target_arch="x86_64"', 'target_family="unix"']
MAC = ["unix", 'target_os="macos"', 'target_arch="aarch64"', 'target_family="unix"']


def dep(name, kind="normal", optional=False, features=(), default=True, target=None, package=None, req="^1"):
    return {"name": name, "package": package, "req": req, "features": list(features),
            "optional": optional, "default_features": default, "target": target, "kind": kind}


def rel(deps=(), features=None, lib=None, pm=False, bs=False):
    return {"deps": list(deps), "features": features or {}, "lib_name": lib, "proc_macro": pm,
            "build_script": bs}


class Cfg(unittest.TestCase):
    def test_parse_and_eval(self):
        s = cargo.cfg_set(LINUX)
        self.assertTrue(cargo.platform_matches('cfg(all(unix, target_os = "linux"))', "x", s))
        self.assertFalse(cargo.platform_matches('cfg(any(windows, target_os = "macos"))', "x", s))
        self.assertTrue(cargo.platform_matches('cfg(not(windows))', "x", s))
        self.assertTrue(cargo.platform_matches("x86_64-unknown-linux-gnu", "x86_64-unknown-linux-gnu", s))
        self.assertFalse(cargo.platform_matches("x86_64-pc-windows-msvc", "x86_64-unknown-linux-gnu", s))
        self.assertTrue(cargo.platform_matches(None, "anything", s))

    def test_requirements(self):
        self.assertTrue(cargo.req_matches("^1.2", "1.9.0"))
        self.assertFalse(cargo.req_matches("^1.2", "2.0.0"))
        self.assertTrue(cargo.req_matches("^0.3.1", "0.3.9"))
        self.assertFalse(cargo.req_matches("^0.3.1", "0.4.0"))
        self.assertFalse(cargo.req_matches("^0.0.3", "0.0.4"))
        self.assertTrue(cargo.req_matches(">=1, <3", "2.5.0"))
        self.assertTrue(cargo.req_matches("~1.2.3", "1.2.9"))
        self.assertFalse(cargo.req_matches("~1.2.3", "1.3.0"))
        self.assertTrue(cargo.req_matches("=1.0.5", "1.0.5"))
        self.assertTrue(cargo.req_matches("1.*", "1.7.2"))
        self.assertTrue(cargo.req_matches("*", "9.9.9"))


LOCK = """version = 4
[[package]]
name = "root"
version = "0.1.0"
dependencies = ["a", "c", "d", "p"]
[[package]]
name = "a"
version = "1.0.0"
source = "registry+https://github.com/rust-lang/crates.io-index"
checksum = "aa"
dependencies = ["e"]
[[package]]
name = "c"
version = "1.0.0"
source = "registry+https://github.com/rust-lang/crates.io-index"
checksum = "cc"
[[package]]
name = "d"
version = "1.0.0"
source = "registry+https://github.com/rust-lang/crates.io-index"
checksum = "dd"
dependencies = ["c"]
[[package]]
name = "e"
version = "1.0.0"
source = "registry+https://github.com/rust-lang/crates.io-index"
checksum = "ee"
[[package]]
name = "p"
version = "1.0.0"
source = "registry+https://github.com/rust-lang/crates.io-index"
checksum = "pp"
dependencies = ["c"]
"""

MANIFEST = """[package]
name = "root"
version = "0.1.0"
edition = "{edition}"
build = "build.rs"
[features]
default = []
extra = ["a/e", "a/wf"]
[dependencies]
a = "1"
c = {{ version = "1", features = ["x"] }}
p = "1"
[build-dependencies]
d = "1"
[dev-dependencies]
c = {{ version = "1", features = ["z"] }}
"""

RELEASES = {
    "a@1.0.0": rel([dep("e", optional=True)],
                   {"default": ["std"], "std": [], "e": ["dep:e"], "wf": ["e?/fast"]}, "a"),
    "c@1.0.0": rel([], {"x": [], "y": [], "z": []}, "c"),
    "d@1.0.0": rel([dep("c", features=["y"], default=False)], {}, "d"),
    "e@1.0.0": rel([], {"fast": []}, "e"),
    "p@1.0.0": rel([dep("c", default=False)], {}, "p", pm=True),
}


class Resolver(unittest.TestCase):
    def run_case(self, edition, features=()):
        client = {"lock": LOCK, "manifest": MANIFEST.format(edition=edition),
                  "target": "x86_64-unknown-linux-gnu", "features": list(features),
                  "no_default_features": False}
        tables = {"releases": RELEASES, "build_outputs": {},
                  "cfgs": {"x86_64-unknown-linux-gnu": LINUX, cargo.HOST: MAC}}
        cfg = cargo.establish(client, tables)
        return {(u["release"], u["for_host"]): u for u in cfg["units"]}, cfg

    def test_resolver2_decouples_host(self):
        u, cfg = self.run_case("2021")
        self.assertEqual(cfg["resolver"], "2")
        self.assertEqual(u[("a@1.0.0", False)]["features"], ["default", "std"])
        self.assertEqual(u[("c@1.0.0", False)]["features"], ["x"])           # dev-dep z not applied
        self.assertEqual(u[("c@1.0.0", True)]["features"], ["y"])            # via build-dep d
        self.assertIn(("p@1.0.0", True), u)                                  # proc macro on the host
        self.assertNotIn(("e@1.0.0", False), u)                              # optional, not enabled
        self.assertEqual(u[("d@1.0.0", True)]["externs"], [("c", "c@1.0.0")])
        self.assertEqual(sorted(cfg["root_externs"])[0][0], "a")

    def test_weak_and_dep_syntax(self):
        u, _ = self.run_case("2021", ["extra"])
        self.assertEqual(u[("e@1.0.0", False)]["features"], ["fast"])         # e?/fast after dep:e
        self.assertEqual(u[("a@1.0.0", False)]["features"], ["default", "e", "std", "wf"])

    def test_resolver1_unifies(self):
        u, cfg = self.run_case("2018")
        self.assertEqual(cfg["resolver"], "1")
        # v1: one feature set per package, root dev-dependency features included.
        self.assertEqual(u[("c@1.0.0", False)]["features"], ["x", "y", "z"])
        self.assertEqual(u[("c@1.0.0", True)]["features"], ["x", "y", "z"])

    def test_platform_specific_optional_feature(self):
        # `w/feat` on a windows-only optional dependency must not enable the implicit feature `w`.
        lock = LOCK.replace('dependencies = ["e"]', 'dependencies = ["e"]')
        rels = dict(RELEASES)
        rels["a@1.0.0"] = rel([dep("e", optional=True, target="cfg(windows)")],
                              {"default": ["e/fast"]}, "a")
        client = {"lock": lock, "manifest": MANIFEST.format(edition="2021"),
                  "target": "x86_64-unknown-linux-gnu", "features": [], "no_default_features": False}
        cfg = cargo.establish(client, {"releases": rels, "build_outputs": {},
                                       "cfgs": {"x86_64-unknown-linux-gnu": LINUX, cargo.HOST: MAC}})
        a = [x for x in cfg["units"] if x["release"] == "a@1.0.0" and not x["for_host"]][0]
        self.assertEqual(a["features"], ["default"])


class Jvm(unittest.TestCase):
    def test_maven_and_elide_locks(self):
        lock = json.dumps({"components": {
            "g:lib:1.0": {"lib-1.0.jar": "j1", "lib-1.0-sources.jar": "s1"},
            "g:bom:1.0": {},
            "g:dep:2.0": {"dep-2.0.jar": "j2"}}})
        for name in ("maven-lock.json", "elide-lock.json"):
            comps = jvm.lock_components({name: lock})
            self.assertEqual(comps["g:lib:1.0"], ("j1", "s1"))
            self.assertEqual(comps["g:bom:1.0"], (None, None))      # BOM / POM only: no classes
            self.assertEqual(comps["g:dep:2.0"], ("j2", None))

    def test_mr_select_and_closure(self):
        rec = {"multi_release": True, "mr_versions": [9, 11]}
        self.assertEqual(jvm.mr_select(rec, 8), 0)
        self.assertEqual(jvm.mr_select(rec, 10), 9)
        self.assertEqual(jvm.mr_select(rec, 21), 11)
        self.assertIsNone(jvm.mr_select({"multi_release": False}, 21))
        table = {"g:a:1": {"direct_modules": ["g:b"]}, "g:b:2": {"direct_modules": ["g:c", "g:x"]},
                 "g:c:3": {"direct_modules": []}}
        comps = {"g:a:1": ("1", None), "g:b:2": ("2", None), "g:c:3": ("3", None)}
        by_module = {c.rsplit(":", 1)[0]: c for c in comps}
        self.assertEqual(jvm.closure_of("g:a:1", table, by_module, comps), (["g:b:2", "g:c:3"], 0))

    def test_linkage_follows_code_free_roots(self):
        # g:kmp:1 is a code-free Kotlin Multiplatform root; the producer's linkage fact leads to
        # g:kmp-jvm:1, whose closure needs g:std (the lock already has g:std at 3: kept).
        def rec(rid, sha, direct=(), **kw):
            return {"release": rid, "jar_sha256": sha, "sources_sha256": None, "direct_modules": list(direct),
                    "multi_release": False, "mr_versions": [], **kw}
        table = {"g:kmp:1": rec("g:kmp:1", "k", linkage_target="g:kmp-jvm:1",
                                linkage_closure=["g:kmp-jvm:1", "g:std:2"]),
                 "g:kmp-jvm:1": rec("g:kmp-jvm:1", "j", ["g:std"]),
                 "g:std:2": rec("g:std:2", "s2"), "g:std:3": rec("g:std:3", "s3"),
                 "g:app:1": rec("g:app:1", "a", ["g:kmp"])}
        lock = json.dumps({"components": {"g:app:1": {"app-1.jar": "a"}, "g:kmp:1": {"kmp-1.jar": "k"},
                                          "g:std:3": {"std-3.jar": "s3"}}})
        cfg = jvm.establish({"files": {"maven-lock.json": lock},
                             "request": {"jvm": 21, "private": ["g:app"]}}, table)
        got = {u["coords"]: u for u in cfg["units"]}
        self.assertEqual(sorted(got), ["g:app:1", "g:kmp-jvm:1", "g:kmp:1", "g:std:3"])
        self.assertEqual(cfg["counts"]["linkage_added"], 1)
        self.assertEqual(got["g:kmp-jvm:1"]["closure"], ["g:std:3"])
        self.assertEqual(got["g:app:1"]["closure"], ["g:kmp-jvm:1", "g:kmp:1", "g:std:3"])


class FakeLock:
    @staticmethod
    def resolve(packages, name, from_path):
        base = from_path
        while True:
            cand = f"{base}/node_modules/{name}" if base else f"node_modules/{name}"
            if cand in packages:
                return cand
            if not base:
                return None
            idx = base.rfind("node_modules/")
            base = base[:idx].rstrip("/") if idx > 0 else ""


class Ts(unittest.TestCase):
    def test_resolution_defaults(self):
        self.assertEqual(npm.resolution_of("5.9", {"module": "commonjs"}), "Node10")
        self.assertEqual(npm.resolution_of("6.0", {"module": "commonjs"}), "Bundler")
        self.assertEqual(npm.resolution_of("5.9", {"module": "NodeNext"}), "NodeNext")
        self.assertEqual(npm.resolution_of("6.0", {"moduleResolution": "node"}), "Node10")
        self.assertEqual(npm.resolution_of("5.9", {"module": "ESNext", "moduleResolution": "Bundler"}),
                         "Bundler")
        self.assertEqual(npm.modes_of("Node16"), ["import", "require"])
        self.assertEqual(npm.modes_of("Bundler"), ["import"])

    def test_libs(self):
        refs = {"lib.es2015.d.ts": ["es5", "es2015.core"], "lib.es5.d.ts": ["decorators"],
                "lib.es2015.core.d.ts": [], "lib.decorators.d.ts": [],
                "lib.es2025.float16.d.ts": []}
        self.assertEqual(npm.lib_file("es6"), "lib.es2015.d.ts")
        self.assertEqual(npm.lib_file("esnext.float16", {"esnext.float16": "lib.es2025.float16.d.ts"}),
                         "lib.es2025.float16.d.ts")
        self.assertEqual(sorted(npm.lib_closure({"lib.es2015.d.ts"}, refs)),
                         ["lib.decorators.d.ts", "lib.es2015.core.d.ts", "lib.es2015.d.ts", "lib.es5.d.ts"])

    def test_labels(self):
        packages = {"": {}, "node_modules/ws": {}, "node_modules/@types/ws": {},
                    "node_modules/typed": {}, "node_modules/@types/node": {},
                    "node_modules/x/node_modules/ws": {}, "node_modules/@types/scope__pkg": {}}
        typed = lambda p: p.endswith("typed") or "@types/" in p  # noqa: E731
        r = lambda lab, frm="": npm.resolve_label(lab, frm, packages, FakeLock, typed)  # noqa: E731
        self.assertEqual(r("module:typed/sub"), "node_modules/typed")
        self.assertEqual(r("module:ws"), "node_modules/@types/ws")          # untyped -> @types fallback
        self.assertEqual(r("module:ws", "node_modules/x"), "node_modules/@types/ws")
        self.assertEqual(r("types:node"), "node_modules/@types/node")
        self.assertEqual(r("module:@scope/pkg"), "node_modules/@types/scope__pkg")
        self.assertIsNone(r("module:missing"))


if __name__ == "__main__":
    unittest.main()
