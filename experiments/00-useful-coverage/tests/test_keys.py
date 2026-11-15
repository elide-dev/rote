import unittest

from rote00 import keys

NORM = keys.normalizer([("/a/target", "$TARGET"), ("/a/home/registry/src", "$REGISTRY"),
                        ("/a/proj", "$PROJECT")])
NORM_B = keys.normalizer([("/b/t", "$TARGET"), ("/b/h/registry/src", "$REGISTRY"),
                          ("/b/p", "$PROJECT")])
CHECKSUMS = {("foo", "1.0.0"): "c" * 64, ("bar", "2.0.0"): "d" * 64}
BASE = {"PATH": "/usr/bin", "HOME": "/home/x"}


def record(rid, tool, crate, pkg, root="/a", extra="-h1", cfgs=(), externs=(), env=None,
           args=()):
    registry = f"{root}/home/registry/src" if root == "/a" else f"{root}/h/registry/src"
    target = f"{root}/target" if root == "/a" else f"{root}/t"
    argv = ["--crate-name", crate, "--edition=2021", f"{registry}/idx/{pkg}/src/lib.rs",
            "--crate-type", "lib", "--error-format=json", "-C", f"metadata={extra[1:]}",
            "-C", f"extra-filename={extra}", "--out-dir", f"{target}/deps",
            "-L", f"dependency={target}/deps", "--cap-lints", "allow", *args]
    for cfg in cfgs:
        argv += ["--cfg", cfg]
    for name, path in externs:
        argv += ["--extern", f"{name}={path}"]
    full_env = dict(BASE)
    full_env["CARGO_MANIFEST_DIR"] = f"{registry}/idx/{pkg}"
    full_env["CARGO_PKG_NAME"] = pkg.split("-")[0]
    full_env.update(env or {})
    return {"id": rid, "tool": tool, "args": argv, "env": full_env, "out_dir_digest": None}


def units_for(records, norm):
    units = [keys.parse(r, norm, CHECKSUMS, "proj", "aarch64-apple-darwin", BASE)
             for r in records]
    keys.compute(units, "rustc test")
    return {u.id: u for u in units}


class KeyTests(unittest.TestCase):
    def test_registry_package_identity(self):
        u = units_for([record("1", "rustc", "foo", "foo-1.0.0")], NORM)["1"]
        self.assertEqual(u.package, {"kind": "registry", "name": "foo", "version": "1.0.0",
                                     "checksum": "c" * 64})

    def test_machine_paths_and_cargo_hashes_do_not_affect_key(self):
        a = units_for([record("1", "rustc", "foo", "foo-1.0.0", extra="-aaaa")], NORM)["1"]
        b = units_for([record("1", "rustc", "foo", "foo-1.0.0", root="/b", extra="-bbbb")],
                      NORM_B)["1"]
        self.assertEqual(a.key, b.key)

    def test_cfg_changes_key(self):
        a = units_for([record("1", "rustc", "foo", "foo-1.0.0", cfgs=['feature="x"'])], NORM)
        b = units_for([record("1", "rustc", "foo", "foo-1.0.0", cfgs=['feature="y"'])], NORM)
        self.assertNotEqual(a["1"].key, b["1"].key)

    def test_unknown_flags_are_kept(self):
        a = units_for([record("1", "rustc", "foo", "foo-1.0.0")], NORM)
        b = units_for([record("1", "rustc", "foo", "foo-1.0.0", args=["--some-new-flag"])],
                      NORM)
        self.assertNotEqual(a["1"].key, b["1"].key)

    def test_cargo_set_env_is_keyed_but_ambient_env_is_not(self):
        a = units_for([record("1", "rustc", "foo", "foo-1.0.0", env={"BUILD_INFO": "1"})], NORM)
        b = units_for([record("1", "rustc", "foo", "foo-1.0.0", env={"BUILD_INFO": "2"})], NORM)
        self.assertNotEqual(a["1"].key, b["1"].key)
        c = units_for([record("1", "rustc", "foo", "foo-1.0.0")], NORM)
        d = units_for([record("1", "rustc", "foo", "foo-1.0.0")], NORM)
        self.assertNotIn("PATH", c["1"].material["env"])
        self.assertEqual(c["1"].key, d["1"].key)

    def test_shell_and_os_bookkeeping_env_does_not_affect_key(self):
        plain = units_for([record("1", "rustc", "foo", "foo-1.0.0")], NORM)
        noisy = units_for([record("1", "rustc", "foo", "foo-1.0.0",
                                  env={"SHLVL": "2", "__CF_USER_TEXT_ENCODING": "0x1F5:0x0:0x0",
                                       "_": "/bin/sh", "PWD": "/a/proj"})], NORM)
        self.assertEqual(plain["1"].key, noisy["1"].key)

    def test_dependency_context_propagates_through_externs(self):
        def closure(dep_cfg):
            dep = record("d", "rustc", "bar", "bar-2.0.0", extra="-dd", cfgs=[dep_cfg])
            top = record("t", "rustdoc", "foo", "foo-1.0.0",
                         externs=[("bar", "/a/target/deps/libbar-dd.rmeta")])
            return units_for([dep, top], NORM)["t"].key
        self.assertNotEqual(closure('feature="std"'), closure('feature="alloc"'))
        self.assertEqual(closure('feature="std"'), closure('feature="std"'))

    def test_unproduced_extern_is_explicit(self):
        top = record("t", "rustdoc", "foo", "foo-1.0.0",
                     externs=[("bar", "/a/target/deps/libbar-zz.rmeta")])
        u = units_for([top], NORM)["t"]
        other = record("t", "rustdoc", "foo", "foo-1.0.0",
                       externs=[("bar", "/a/target/deps/libbar-yy.rmeta")])
        self.assertNotEqual(u.key, units_for([other], NORM)["t"].key)

    def test_output_encoding_and_lint_levels_do_not_affect_key(self):
        a = units_for([record("1", "rustc", "foo", "foo-1.0.0")], NORM)
        b = units_for([record("1", "rustc", "foo", "foo-1.0.0",
                              args=["-Z", "embed-metadata=no", "--allow=clippy::x",
                                    "--warn=unused"])], NORM)
        self.assertEqual(a["1"].key, b["1"].key)

    def test_env_deps_from_dep_info_are_keyed_and_inherited_by_rustdoc(self):
        def build(value):
            rc = record("c", "rustc", "foo", "foo-1.0.0", extra="-h1")
            rd = record("d", "rustdoc", "foo", "foo-1.0.0")
            units = [keys.parse(r, NORM, CHECKSUMS, "proj", "aarch64-apple-darwin", BASE)
                     for r in (rc, rd)]
            unmatched = keys.attach_env_deps(
                units, {"/a/target/deps/foo-h1.d": [f"SDK_TARGET={value}"],
                        "/a/target/probe.d": ["RUSTC_BOOTSTRAP"]}, NORM)
            keys.compute(units, "rustc test")
            return {u.id: u for u in units}, unmatched
        one, unmatched = build("10.0")
        two, _ = build("11.0")
        self.assertEqual(one["d"].material["env_deps"], ["SDK_TARGET=10.0"])
        self.assertNotEqual(one["d"].key, two["d"].key)
        self.assertEqual(list(unmatched), ["/a/target/probe.d"])

    def test_unknown_registry_source_is_refused(self):
        u = units_for([record("1", "rustc", "baz", "baz-9.9.9")], NORM)["1"]
        self.assertEqual(u.package["kind"], "refused")


if __name__ == "__main__":
    unittest.main()
