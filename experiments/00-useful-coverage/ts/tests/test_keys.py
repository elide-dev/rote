"""npm-context-v1 keys: what splits and what merges (hand-computed expectations)."""

import unittest

from rotets import keys

PKGS = {p: {"name": p.rsplit("/", 1)[-1], "version": "1.0.0", "integrity": "sha512-" + p,
            "kind": "registry"} for p in ("node_modules/a", "node_modules/b", "node_modules/c",
                                          "node_modules/x/node_modules/b", "node_modules/env")}
PKGS["node_modules/x/node_modules/b"] = dict(PKGS["node_modules/b"])  # same identity, other path


def units(**over):
    u = {"node_modules/a": {"externs": [("module:b", ["node_modules/b"])], "ambient": []},
         "node_modules/b": {"externs": [], "ambient": []}}
    u.update(over)
    return u


class KeysTest(unittest.TestCase):
    def compute(self, u, compiler="5.9.3", options=None, lib=("lib.es5.d.ts",), pkgs=PKGS):
        return keys.compute(u, pkgs, compiler, options or {"strict": True}, list(lib))[0]

    def test_install_path_never_enters_key(self):
        a = self.compute(units())
        b = self.compute({"node_modules/a": {"externs": [("module:b",
                                                         ["node_modules/x/node_modules/b"])],
                                             "ambient": []},
                          "node_modules/x/node_modules/b": {"externs": [], "ambient": []}})
        self.assertEqual(a["node_modules/a"]["key"], b["node_modules/a"]["key"])

    def test_extern_change_splits_dependent(self):
        a = self.compute(units())
        pk = dict(PKGS, **{"node_modules/b": dict(PKGS["node_modules/b"], version="1.0.1")})
        b = self.compute(units(), pkgs=pk)
        self.assertNotEqual(a["node_modules/a"]["key"], b["node_modules/a"]["key"])
        self.assertNotEqual(a["node_modules/b"]["key"], b["node_modules/b"]["key"])

    def test_global_environment_splits_every_unit(self):
        a = self.compute(units())
        env = units(**{"node_modules/env": {"externs": [], "ambient": ["declare global"]}})
        b = self.compute(env)
        for p in ("node_modules/a", "node_modules/b"):
            self.assertEqual(a[p]["skey"], b[p]["skey"])
            self.assertNotEqual(a[p]["key"], b[p]["key"])
        # A non-ambient extra unit nobody imports changes nothing.
        c = self.compute(units(**{"node_modules/c": {"externs": [], "ambient": []}}))
        self.assertEqual(a["node_modules/a"]["key"], c["node_modules/a"]["key"])

    def test_compiler_options_and_lib_split(self):
        base = self.compute(units())["node_modules/b"]["key"]
        self.assertNotEqual(base, self.compute(units(), compiler="6.0.3")["node_modules/b"]["key"])
        self.assertNotEqual(base, self.compute(units(), options={"strict": False})
                            ["node_modules/b"]["key"])
        self.assertNotEqual(base, self.compute(units(), lib=("lib.es2022.d.ts",))
                            ["node_modules/b"]["key"])

    def test_non_semantic_options_dropped_unknown_kept(self):
        o = keys.semantic_options({"outDir": "/r/lib", "skipLibCheck": True, "strict": True,
                                   "someFutureOption": 1, "typeRoots": ["/r/node_modules/@types"]},
                                  "/r")
        self.assertEqual(o, {"someFutureOption": 1, "strict": True,
                             "typeRoots": ["$ROOT/node_modules/@types"]})

    def test_cycle_is_one_component(self):
        cyc = {"node_modules/a": {"externs": [("module:b", ["node_modules/b"])], "ambient": []},
               "node_modules/b": {"externs": [("module:a", ["node_modules/a"])], "ambient": []}}
        k = self.compute(cyc)
        self.assertEqual(k["node_modules/a"]["component_size"], 2)
        self.assertNotEqual(k["node_modules/a"]["key"], k["node_modules/b"]["key"])
        again = self.compute(dict(reversed(list(cyc.items()))))
        self.assertEqual(k["node_modules/a"]["key"], again["node_modules/a"]["key"])

    def test_sccs_reverse_topological(self):
        order = keys.sccs(["a", "b", "c"], {"a": ["b"], "b": ["c"], "c": ["b"]})
        self.assertEqual(order, [["b", "c"], ["a"]])


if __name__ == "__main__":
    unittest.main()
