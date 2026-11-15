"""The extractor over a hand-written install tree (tests/fixture), with the
pinned compilers. Needs `make build` (tools/node_modules); no network."""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from rotets import paths, toolenv

FIXTURE = Path(__file__).resolve().parent / "fixture"
PKGS = [{"path": "node_modules/alpha", "name": "alpha", "version": "1.0.0", "kind": "registry"},
        {"path": "node_modules/beta", "name": "beta", "version": "2.0.0", "kind": "registry"},
        {"path": "node_modules/@types/gamma", "name": "@types/gamma", "version": "1.0.0",
         "kind": "registry"}]


def extract(typescript, options):
    out = Path(tempfile.mkdtemp(prefix="rotets-"))
    req = {"root": str(FIXTURE), "tools": str(paths.TOOLS), "typescript": typescript,
           "options": options, "packages": PKGS, "out": str(out),
           "direct": {"alpha": "node_modules/alpha", "@types/gamma": "node_modules/@types/gamma"}}
    (out / "request.json").write_text(json.dumps(req))
    subprocess.run([toolenv.which("node"), str(paths.TOOLS / "extract.cjs"),
                    str(out / "request.json")], env=toolenv.env(), check=True,
                   capture_output=True)
    ex = json.loads((out / "extract.json").read_text())
    units = {u["unit"]: u for u in ex["units"]}
    facts = {u["unit"]: json.loads((out / "units" / f"{u['index']}.json").read_text())
             for u in ex["units"]}
    return ex, units, facts


@unittest.skipUnless((paths.TOOLS / "node_modules" / "typescript-5.9").is_dir(), "run make build")
class ExtractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ex, cls.units, cls.facts = extract("5.9", {"module": "ESNext",
                                                       "moduleResolution": "Bundler"})

    def test_units_and_environment(self):
        self.assertEqual(sorted(self.units), ["node_modules/@types/gamma", "node_modules/alpha",
                                              "node_modules/beta"])
        self.assertEqual(self.units["node_modules/@types/gamma"]["ambient"], ["declare global"])
        self.assertEqual(self.units["node_modules/alpha"]["ambient"], [])
        self.assertEqual(self.units["node_modules/alpha"]["externs"],
                         [["module:beta", ["node_modules/beta"]]])
        self.assertEqual(self.units["node_modules/alpha"]["entry_patterns_not_enumerated"], 1)
        self.assertEqual(sorted(e["subpath"] for e in self.units["node_modules/alpha"]["entries"]),
                         [".", "./extra"])
        self.assertEqual(self.ex["plan"]["missed_units"], [])

    def test_declarations(self):
        d = self.facts["node_modules/alpha"]["declarations"]
        self.assertEqual(sorted(d), ["lib/extra.d.ts::extra|variable",
                                     "lib/index.d.ts::Widget.size|method",
                                     "lib/index.d.ts::Widget.width|property",
                                     "lib/index.d.ts::Widget|interface",
                                     "lib/index.d.ts::make|function"])
        w = d["lib/index.d.ts::Widget|interface"]
        self.assertEqual(w["signature"], ["export interface Widget extends Base {"])
        self.assertIn("An alpha widget.", w["docs"])
        self.assertEqual(w["links"], [["Base", ["@@rote-unit:node_modules/beta@@|index.d.ts::Base"]]])
        self.assertEqual(d["lib/index.d.ts::Widget.width|property"]["deprecation"], "use size")
        self.assertEqual(d["lib/extra.d.ts::extra|variable"]["signature"],
                         ["const extra: Promise<Buffer>"])
        self.assertEqual(w["span"], {"file": "lib/index.d.ts", "begin": [3, 0], "end": [7, 1]})

    def test_exports(self):
        e = self.facts["node_modules/alpha"]["exports"]
        self.assertEqual(sorted(e), ["alpha/extra::extra|variable", "alpha::Reexported|interface",
                                     "alpha::Widget|interface", "alpha::make|function"])
        self.assertEqual(e["alpha::Reexported|interface"]["target"],
                         ["@@rote-unit:node_modules/beta@@|index.d.ts::Base"])

    def test_references_resolve_through_global_environment(self):
        refs = self.facts["node_modules/alpha"]["references"]
        buf = [o for o in refs if o["file"] == "lib/extra.d.ts" and o["len"] == 6]
        self.assertEqual(buf, [{"file": "lib/extra.d.ts", "line": 1, "col": 36, "len": 6,
                                "target": ["@@rote-unit:node_modules/@types/gamma@@|"
                                           "index.d.ts::global.Buffer"]}])
        prom = [o for o in refs if o["len"] == 7 and o["file"] == "lib/extra.d.ts"]
        self.assertTrue(all(t.startswith("toolchain|lib.") for t in prom[0]["target"]))
        bases = [o["target"] for o in refs if o["file"] == "lib/index.d.ts" and o["len"] == 4]
        self.assertEqual(len(bases), 2)  # `extends Base`, `export { Base as ...}`

    def test_two_modes_under_node16(self):
        _, units, _ = extract("6.0", {"module": "Node16", "moduleResolution": "Node16"})
        modes = sorted({e["mode"] for e in units["node_modules/alpha"]["entries"]})
        self.assertEqual(modes, ["import", "require"])


if __name__ == "__main__":
    unittest.main()
