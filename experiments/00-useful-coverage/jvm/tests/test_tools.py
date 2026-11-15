"""End-to-end check of the pinned extraction tools against hand-written expectations.

Compiles tests/fixtures/java into a jar and a sources jar with the pinned JDK,
runs ClassFacts, the doclet and javac+RoteIndex exactly as extract.py does, and
derives facts with facts.unit_facts. Needs `make build` (compiled tools).
"""

import json
import os
import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path

from rotejvm import extract, facts, toolenv, tools

FIXTURE = Path(__file__).parent / "fixtures" / "java"


class ToolsFixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tc = toolenv.require()
        tools.identity()  # fails clearly when tools are not built
        cls.tmp = Path(tempfile.mkdtemp(prefix="rotejvm-test-"))
        sources = sorted(str(p) for p in FIXTURE.rglob("*.java"))
        classes = cls.tmp / "classes"
        r = toolenv.measure([cls.tc.javac, "--release", "21", "-d", str(classes), *sources],
                            toolenv.tool_env(cls.tc))
        assert r.exit == 0, r.stderr
        cls.jar = cls.tmp / "fx-1.0.jar"
        with zipfile.ZipFile(cls.jar, "w") as z:
            for p in sorted(classes.rglob("*.class")):
                z.write(p, p.relative_to(classes).as_posix())
        cls.sources_jar = cls.tmp / "fx-1.0-sources.jar"
        with zipfile.ZipFile(cls.sources_jar, "w") as z:
            for p in sorted(FIXTURE.rglob("*.java")):
                z.write(p, p.relative_to(FIXTURE).as_posix())
        cls.run_dir = cls.tmp / "run"
        unit = {"id": "fx:fx:1.0::fx-1.0.jar", "artifact": {"file": str(cls.jar), "name": cls.jar.name},
                "sources": {"file": str(cls.sources_jar), "sha256": "f" * 64}, "closure": []}

        class Config:
            jvm = 21
        orig = extract.paths.SOURCES
        extract.paths.SOURCES = cls.tmp / "sources"
        try:
            evaluation = {"baseline": {"jvm_flags": ["-XX:+UseSerialGC"]}}
            cls.unit = extract.run_unit(cls.tc, evaluation, Config, cls.run_dir,
                                        extract.Normalizer(cls.tc, cls.run_dir), unit, {})
        finally:
            extract.paths.SOURCES = orig
        cls.unit_dir = cls.run_dir / "units" / extract.safe_id(unit["id"])
        cls.facts, cls.counts = facts.unit_facts(cls.unit_dir, cls.unit, "SELF",
                                                 {str(cls.jar): "SELF"})

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_invocations_succeed(self):
        inv = self.unit["invocations"]
        self.assertEqual(set(inv), {"classfacts", "doclet", "index"})
        for name, rec in inv.items():
            self.assertEqual(rec["exit"], 0, f"{name}: {rec['stderr_tail']}")
        self.assertEqual(self.unit["java_files"], 2)  # module-info.java is excluded

    def test_declarations_from_class_files(self):
        d = self.facts["declarations"]
        expected = {
            "fx.Outer|class", "fx.Outer#LIMIT|field", "fx.Outer#name|field",
            "fx.Outer#<init>(java.lang.String)|constructor",
            "fx.Outer#max(java.lang.Comparable,java.lang.Comparable)|method",
            "fx.Outer$Inner|class", "fx.Outer$Inner#<init>(fx.Outer,int)|constructor",
            "fx.Outer$Nested|class", "fx.Outer$Nested#<init>()|constructor",
            "fx.Outer$Nested#run(java.lang.String[])|method",
            "fx.Outer$Api|interface", "fx.Outer$Api#call()|method",
            "fx.internal.Impl|class", "fx.internal.Impl#<init>()|constructor",
            "fx.internal.Impl#twice(int)|method",
        }
        self.assertEqual(set(d), expected)  # no private `hidden`, no module-info
        self.assertEqual(d["fx.Outer#LIMIT|field"]["signature"]["constant"], "3")
        self.assertEqual(d["fx.Outer|class"]["signature"]["generic"],
                         "<T::Ljava/lang/Comparable<TT;>;>Ljava/lang/Object;")
        self.assertIn("varargs", d["fx.Outer$Nested#run(java.lang.String[])|method"]["signature"]["modifiers"])

    def test_docs_join_on_identical_keys(self):
        d = self.facts["declarations"]
        self.assertEqual(d["fx.Outer|class"]["docs"].strip(), "Doc for Outer.")
        self.assertEqual(d["fx.Outer#max(java.lang.Comparable,java.lang.Comparable)|method"]["docs"].strip(),
                         "Returns the larger.")
        # The inner-class constructor carries javac's outer-instance parameter in
        # both the class file and the doclet key, so its span joins too.
        self.assertEqual(d["fx.Outer$Inner#<init>(fx.Outer,int)|constructor"]["span"]["file"], "fx/Outer.java")
        self.assertEqual(d["fx.Outer#LIMIT|field"]["span"]["begin"], [8, 5])
        self.assertEqual(self.counts["doclet_source_only"], 0)
        self.assertEqual(self.counts["doclet_joined"], self.counts["doclet_elements"])

    def test_exports_follow_module_info(self):
        e = self.facts["exports"]
        self.assertIn("fx::Outer|class", e)
        self.assertIn("fx::Outer::Inner|class", e)
        self.assertIn("fx::Outer::max|method", e)
        self.assertFalse([k for k in e if k.startswith("fx.internal")], "fx.internal is not exported")
        self.assertEqual(e["fx::Outer::max|method"]["target"],
                         "fx.Outer#max(java.lang.Comparable,java.lang.Comparable)|method")

    def test_references_are_compiler_resolved(self):
        refs = self.facts["references"]
        by_pos = {(r["file"], r["line"], r["col"]): r["target"] for r in refs}
        # a.compareTo(b) on line 19 resolves to the JDK's Comparable.compareTo.
        self.assertEqual(by_pos[("fx/Outer.java", 19, 18)],
                         "toolchain|java.lang.Comparable#compareTo(java.lang.Object)|method")
        # this.name -> the field declared in this unit.
        self.assertEqual(by_pos[("fx/Outer.java", 14, 14)], "SELF|fx.Outer#name|field")
        # List.of(args) -> JDK; Impl.twice -> this unit (other package, same jar).
        self.assertEqual(by_pos[("fx/Outer.java", 32, 35)],
                         "toolchain|java.util.List#of(java.lang.Object[])|method")
        self.assertEqual(by_pos[("fx/Outer.java", 33, 64)], "SELF|fx.internal.Impl#twice(int)|method")
        self.assertEqual(by_pos[("fx/Outer.java", 33, 59)], "SELF|fx.internal.Impl|class")
        # n (a local) names its declaration position.
        self.assertEqual(by_pos[("fx/Outer.java", 33, 32)], "SELF|src:fx/Outer.java#31:13")
        self.assertEqual(self.counts["unresolved_references"], 0)
        self.assertEqual(refs, sorted(refs, key=lambda r: (r["file"], r["line"], r["col"], r["len"], r["target"])))

    def test_classfacts_reads_kotlin_metadata(self):
        stdlib = next(p for p in tools.classpath() if os.path.basename(p).startswith("kotlin-stdlib-"))
        out = self.tmp / "stdlib.json"
        r = toolenv.measure([self.tc.java, "-cp", ":".join(tools.classpath()), "rote.jvm.ClassFacts",
                             stdlib, "21", str(out)], toolenv.tool_env(self.tc))
        self.assertEqual(r.exit, 0, r.stderr)
        cf = json.loads(out.read_text())
        self.assertTrue(cf["multi_release"])
        self.assertEqual(cf["kotlin_metadata_errors"], [])
        lst = [d for k, d in cf["declarations"].items()
               if k.startswith("kotlin:kotlin.collections#listOf(") and d["signature"]["parameters"]
               and d["signature"]["parameters"][0]["vararg"] == "T"]
        self.assertEqual(len(lst), 1)
        self.assertEqual(lst[0]["kind"], "kotlin_function")
        self.assertEqual(lst[0]["signature"]["returns"], "kotlin.collections.List<T>")
        self.assertIn("kotlin.collections::listOf|kotlin_function", cf["exports"])
        # `internal` Kotlin declarations are JVM-public but not exported.
        self.assertFalse([k for k, d in cf["declarations"].items()
                          if d["signature"].get("visibility") == "INTERNAL"])


if __name__ == "__main__":
    unittest.main()
