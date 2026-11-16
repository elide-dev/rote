"""Producer backfill: resolution policy, producer key, applicability checks and
the soundness tally, against hand-computed expectations."""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from rotets import backfill, paths, produce, toolenv

T0 = "2019-01-01T00:00:00.000Z"
T1 = "2019-06-01T00:00:00.000Z"
CUT = "2020-01-01T00:00:00.000Z"
LATE = "2021-01-01T00:00:00.000Z"


def pk(name, versions):
    """Stripped packument: versions {v: (time, deps, extra)}."""
    doc = {"name": name, "dist-tags": {}, "time": {}, "versions": {}}
    for v, (t, deps, extra) in versions.items():
        doc["time"][v] = t
        doc["versions"][v] = dict({"dependencies": deps,
                                   "dist": {"integrity": f"sha512-{name}-{v}",
                                            "tarball": f"https://registry.npmjs.org/{name}/-/{v}.tgz"}},
                                  **extra)
    return doc


PACKUMENTS = [
    pk("r", {"1.0.0": (CUT, {"a": "^1.0.0", "b": "^1.0.0", "f": "^1.0.0"},
                       {"peerDependencies": {"p": "^1.0.0", "q": "^1.0.0"},
                        "peerDependenciesMeta": {"q": {"optional": True}}})}),
    pk("a", {"1.0.0": (T0, {}, {}), "1.1.0": (T1, {"b": "^2.0.0"}, {}),
             "1.2.0": (LATE, {}, {})}),
    pk("b", {"1.0.0": (T0, {}, {}), "2.0.0": (T1, {}, {})}),
    pk("p", {"1.0.0": (T0, {}, {}), "1.5.0": (LATE, {}, {})}),
    pk("q", {"1.0.0": (T0, {}, {})}),
    # f@1 needs g@2 (nested: root has g@1 through r? no: through f's sibling)
    pk("f", {"1.0.0": (T0, {"g": "^2.0.0", "h": "^2.0.0"}, {})}),
    pk("g", {"1.0.0": (T0, {}, {}), "2.0.0": (T0, {"h": "^1.0.0"}, {})}),
    pk("h", {"1.0.0": (T0, {}, {}), "2.0.0": (T0, {}, {})}),
    pk("@types/node", {"1.0.0": (T0, {}, {}), "2.0.0": (LATE, {}, {})}),
]
PACKUMENTS[0]["versions"]["1.0.0"]["dependencies"]["g"] = "^1.0.0"


def resolve(releases):
    d = Path(tempfile.mkdtemp(prefix="rotets-pk-"))
    for doc in PACKUMENTS:
        (d / (doc["name"].replace("/", "%2f") + ".json")).write_text(json.dumps(doc))
    req = {"packuments": str(d), "releases": releases, "platform": {"os": "darwin",
                                                                    "cpu": "arm64"},
           "canonical_types": "@types/node", "out": str(d / "out.json")}
    (d / "req.json").write_text(json.dumps(req))
    subprocess.run([toolenv.which("node"), str(paths.TOOLS / "producer-resolve.cjs"),
                    str(d / "req.json")], env=toolenv.env(), check=True, capture_output=True)
    return json.loads((d / "out.json").read_text())


@unittest.skipUnless((paths.TOOLS / "node_modules" / "semver").is_dir(), "run make build")
class ResolvePolicyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.out = resolve([{"name": "r", "version": "1.0.0"}])
        cls.plan = cls.out["plans"]["r@1.0.0"]
        cls.tree = {s: p["version"] for s, p in cls.plan["packages"].items()}

    def test_publish_time_cutoff_and_layout(self):
        self.assertEqual(self.tree, {
            "node_modules/r": "1.0.0",
            "node_modules/a": "1.1.0",                     # 1.2.0 published after r
            "node_modules/b": "1.0.0",                     # r's own range
            "node_modules/a/node_modules/b": "2.0.0",      # a's range conflicts at the root
            "node_modules/p": "1.0.0",                     # non-optional peer, before cutoff
            "node_modules/f": "1.0.0",
            "node_modules/g": "1.0.0",
            "node_modules/f/node_modules/g": "2.0.0",
            "node_modules/h": "2.0.0",                     # f's h@^2 placed at the root
            # g@2 needs h@^1: node_modules/f/node_modules/h would shadow f's edge to
            # the root h@2, so it nests under g.
            "node_modules/f/node_modules/g/node_modules/h": "1.0.0",
            "node_modules/@types/node": "1.0.0",           # canonical env, before cutoff
        })
        self.assertNotIn("node_modules/q", self.tree)      # optional peer
        self.assertEqual(self.plan["violations"], [])
        self.assertEqual(self.plan["canonical_types"], "1.0.0")
        self.assertEqual(self.out["missing"], [])

    def test_missing_packument_is_reported(self):
        PACKUMENTS.append(pk("s", {"1.0.0": (CUT, {"zzz": "^1"}, {})}))
        try:
            out = resolve([{"name": "s", "version": "1.0.0"}])
        finally:
            PACKUMENTS.pop()
        self.assertEqual(out["missing"], ["zzz"])
        self.assertEqual(out["plans"], {})


class ProducerKeyTest(unittest.TestCase):
    PROF = {"typescript_version": "5.9.3", "options": {"module": "NodeNext"}}
    TREE = {"node_modules/r": {"name": "r", "version": "1.0.0", "integrity": "sha512-r"},
            "node_modules/a": {"name": "a", "version": "1.1.0", "integrity": "sha512-a"}}

    def key(self, tree=None, prof=None, pid="ts5.9-nodenext"):
        return produce.producer_key("r@1.0.0", "sha512-r", pid, prof or self.PROF,
                                    tree or self.TREE, "publish-time-max-v1", "@types/node")[0]

    def test_deterministic_and_order_free(self):
        rev = dict(reversed(list(self.TREE.items())))
        self.assertEqual(self.key(), self.key(rev))

    def test_inputs_split(self):
        base = self.key()
        dep = dict(self.TREE, **{"node_modules/a": dict(self.TREE["node_modules/a"],
                                                        version="1.2.0")})
        self.assertNotEqual(base, self.key(dep))
        self.assertNotEqual(base, self.key(prof={"typescript_version": "6.0.3",
                                                 "options": {"module": "NodeNext"}}))
        self.assertNotEqual(base, self.key(pid="ts5.9-bundler"))


# ------------------------------------------------------------------ applicability

def program(units, lib=("lib.es5.d.ts",), lib_globals=None):
    """A hand-built extractor program: units {path: (name@version, spec)}."""
    rows = []
    for i, (p, (ident, spec)) in enumerate(units.items()):
        rows.append({"unit": p, "index": i,
                     "files": [{"file": "index.d.ts", "entry_reachable": True}],
                     "entries": [{"subpath": ".", "mode": "import", "file": "index.d.ts",
                                  "extension": ".d.ts"}],
                     "externs": spec.get("externs", []), "ambient": spec.get("ambient", []),
                     "unresolved_specs": spec.get("unresolved", []),
                     "globals": {"names": spec.get("globals", []), "ambient_modules": [],
                                 "augmentations": spec.get("aug", [])}})
    ex = {"units": rows, "lib_files": list(lib),
          "lib_globals": lib_globals or {"lib.es5.d.ts": ["Promise", "Error"]},
          "typescript": "5.9.3", "module_resolution": "Bundler", "modes": ["import"]}
    idents = {p: ident for p, (ident, _) in units.items()}
    return backfill.prepare(produce.program_view(ex, lambda p: idents[p]))


def facts(targets):
    return {"declarations": {}, "exports": {}, "unresolved_exports": [],
            "references": [{"file": "index.d.ts", "line": 1, "col": 0, "len": 1, "target": t}
                           for t in targets]}


NODE = ("node_modules/@types/node", ["script declaration file (globals)"])


def units(node="20.0.0", dep="1.0.0", extra=None):
    u = {"node_modules/u": ("u@1.0.0", {"externs": [["module:d", ["node_modules/d"]],
                                                    ["types:node", [NODE[0]]]]}),
         "node_modules/d": (f"d@{dep}", {}),
         NODE[0]: (f"@types/node@{node}", {"ambient": NODE[1],
                                           "globals": [["Buffer", "globals.d.ts"]]})}
    u.update(extra or {})
    return u


class ApplicabilityTest(unittest.TestCase):
    def manifest(self, prog, targets):
        return produce.applicability_view(prog, "node_modules/u", facts(targets), "u")

    def test_projection_drops_unobserved_environment(self):
        prod = program(units(node="20.0.0"))
        m = self.manifest(prod, ["d@1.0.0|index.d.ts::D", "toolchain|lib.es5.d.ts::Promise"])
        self.assertEqual(m["observed"], ["d@1.0.0"])
        self.assertEqual(m["heads"], ["Promise"])
        self.assertEqual(m["global_sites"], {"Promise": ["lib:lib.es5.d.ts"]})
        # The consumer locks another @types/node: the unit never resolves into it.
        self.assertEqual(backfill.check(m, program(units(node="24.1.0")), "node_modules/u"), [])

    def test_observed_environment_must_match(self):
        prod = program(units(node="20.0.0"))
        m = self.manifest(prod, ["@types/node@20.0.0|globals.d.ts::Buffer"])
        self.assertEqual(m["heads"], ["Buffer"])   # a script-file global
        self.assertEqual(m["bindings"], {"@types/node@20.0.0": ["types:node"]})
        fails = backfill.check(m, program(units(node="24.1.0")), "node_modules/u")
        self.assertIn("A3 edges", fails)
        self.assertIn("A4 dependency binding", fails)
        self.assertIn("A5 environment globals", fails)
        self.assertEqual(backfill.check(m, program(units(node="20.0.0")), "node_modules/u"), [])

    def test_dependency_version(self):
        m = self.manifest(program(units()), ["d@1.0.0|index.d.ts::D"])
        fails = backfill.check(m, program(units(dep="1.1.0")), "node_modules/u")
        self.assertEqual(fails, ["A3 edges", "A4 dependency binding"])

    def test_lib_and_unresolved_globals(self):
        m = self.manifest(program(units()), ["toolchain|lib.es5.d.ts::Promise",
                                             "other|unresolved:fetch"])
        self.assertEqual(m["global_sites"], {"Promise": ["lib:lib.es5.d.ts"], "fetch": []})
        dom = program(units(), lib=("lib.es5.d.ts", "lib.dom.d.ts"),
                      lib_globals={"lib.es5.d.ts": ["Promise"], "lib.dom.d.ts": ["fetch"]})
        self.assertEqual(backfill.check(m, dom, "node_modules/u"), ["A5 lib globals"])
        env = program(units(extra={"node_modules/w": ("w@1.0.0", {
            "ambient": ["declare global"], "globals": [["fetch", "w.d.ts"]]})}))
        self.assertEqual(backfill.check(m, env, "node_modules/u"), ["A5 environment globals"])

    def test_augmentation_of_observed_package(self):
        m = self.manifest(program(units()), ["d@1.0.0|index.d.ts::D"])
        aug = program(units(extra={"node_modules/plug": ("plug@1.0.0", {
            "ambient": ["module augmentation"], "aug": [["d", "index.d.ts"]]})}))
        self.assertEqual(backfill.check(m, aug, "node_modules/u"), ["A6 augmentations"])


class HeadsTest(unittest.TestCase):
    def test_head_of(self):
        g = {("@types/node@1", "globals.d.ts", "NodeJS")}
        self.assertEqual(produce.head_of("toolchain|lib.es5.d.ts::Array.map"), "Array")
        self.assertEqual(produce.head_of("x@1|index.d.ts::global.Window.x"), "Window")
        self.assertEqual(produce.head_of("@types/node@1|globals.d.ts::NodeJS.Timer", g), "NodeJS")
        self.assertIsNone(produce.head_of("x@1|index.d.ts::Foo"))     # module-scoped
        self.assertIsNone(produce.head_of('x@1|fs.d.ts::"fs".readFile'))
        self.assertIsNone(produce.head_of("x@1|src:index.d.ts#3-4"))
        self.assertEqual(produce.head_of("other|unresolved:Buffer"), "Buffer")


class SoundnessTallyTest(unittest.TestCase):
    def row(self, chosen, fails, diff_parts, profile="p"):
        return {"run": "r", "unit": "u@1", "profile": profile, "chosen": chosen, "fails": fails,
                "differs": {p: p in diff_parts for p in backfill.PARTS}}

    def test_tally(self):
        rows = [self.row(True, [], []),
                self.row(True, [], ["references"]),                    # a failure
                self.row(True, ["A3 edges"], ["references", "exports"]),
                self.row(True, ["A5 lib globals"], []),                 # conservative miss
                self.row(False, ["A2 compiler version"], ["declarations"], profile="q")]
        s = backfill.summarize_soundness(rows)
        self.assertEqual(s["failures"], 1)
        self.assertEqual(s["chosen_profile"]["references"],
                         {"applicable-equal": 1, "applicable-different": 1,
                          "inapplicable-different": 1, "inapplicable-equal": 1})
        self.assertEqual(s["difference_causes"]["chosen"]["references"],
                         {"resolved dependency versions": 1,
                          "only: resolved dependency versions": 1,
                          "unexplained (options or rule gap)": 1,
                          "only: unexplained (options or rule gap)": 1})
        self.assertEqual(s["difference_causes"]["all"]["declarations"],
                         {"TS version": 1, "only: TS version": 1})


if __name__ == "__main__":
    unittest.main()
