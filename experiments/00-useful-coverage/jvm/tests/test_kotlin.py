"""End-to-end check of the Kotlin indexer (RoteKotlinIndex) against hand-written expectations.

Compiles tests/fixtures/kotlin/lib (a Kotlin Multiplatform-shaped library:
commonMain with an `expect`, jvmMain with the `actual`) with the pinned
kotlinc into a jar and a sources jar, then runs extract.run_unit (ClassFacts,
and kotlinc + RoteKotlinIndex over the sources jar) for the library and for a
consumer unit (tests/fixtures/kotlin/use: Kotlin plus one Java file) whose
classpath is the library and the pinned kotlin-stdlib. Needs `make build`.

Positions and names below are written by hand from the fixture text.
"""

import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path

from rotejvm import extract, facts, manifest, toolenv, tools

FIXTURE = Path(__file__).parent / "fixtures" / "kotlin"


def _jar(path, root, pattern):
    with zipfile.ZipFile(path, "w") as z:
        for p in sorted(root.rglob(pattern)):
            z.write(p, p.relative_to(root).as_posix())


class KotlinFixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tc = toolenv.require()
        tools.identity()
        cls.ev = manifest.load_evaluation()
        cls.tmp = Path(tempfile.mkdtemp(prefix="rotejvm-ktest-"))
        stdlib = next(p for p in tools.kotlinc_classpath() if "kotlin-stdlib-" in p)
        lib_src = FIXTURE / "lib"
        common = sorted(str(p) for p in (lib_src / "commonMain").rglob("*.kt"))
        jvm = sorted(str(p) for p in (lib_src / "jvmMain").rglob("*.kt"))
        lib_classes = cls.tmp / "lib-classes"
        cmd = [cls.tc.java, "-cp", ":".join(tools.kotlinc_classpath()), tools.KOTLINC_MAIN, "-no-stdlib",
               "-no-reflect", "-cp", stdlib, "-d", str(lib_classes), "-Xmulti-platform", "-nowarn",
               "-Xexpect-actual-classes", "-Xfragments=commonMain,jvmMain", "-Xfragment-refines=jvmMain:commonMain",
               "-Xfragment-sources=" + ",".join([f"commonMain:{f}" for f in common] + [f"jvmMain:{f}" for f in jvm]),
               *common, *jvm]
        r = toolenv.measure(cmd, toolenv.tool_env(cls.tc))
        assert r.exit == 0, r.stderr[-3000:]
        cls.lib_jar = cls.tmp / "fx-1.0.jar"
        _jar(cls.lib_jar, lib_classes, "*.*")   # class files and META-INF/*.kotlin_module
        lib_sources = cls.tmp / "fx-1.0-sources.jar"
        _jar(lib_sources, lib_src, "*.kt")
        use_classes = cls.tmp / "use-classes"
        r = toolenv.measure([cls.tc.javac, "--release", "21", "-d", str(use_classes),
                             str(FIXTURE / "use" / "u" / "J.java")], toolenv.tool_env(cls.tc))
        assert r.exit == 0, r.stderr
        cls.use_jar = cls.tmp / "use-1.0.jar"
        _jar(cls.use_jar, use_classes, "*.class")
        use_sources = cls.tmp / "use-1.0-sources.jar"
        with zipfile.ZipFile(use_sources, "w") as z:
            for p in sorted((FIXTURE / "use").rglob("*")):
                if p.is_file():
                    z.write(p, p.relative_to(FIXTURE / "use").as_posix())

        units = {
            "std": {"id": "std", "artifact": {"file": stdlib, "name": "kotlin-stdlib.jar"}, "sources": None,
                    "closure": []},
            "lib": {"id": "lib", "artifact": {"file": str(cls.lib_jar), "name": cls.lib_jar.name},
                    "sources": {"file": str(lib_sources), "sha256": "a" * 64}, "closure": ["std"]},
            "use": {"id": "use", "artifact": {"file": str(cls.use_jar), "name": cls.use_jar.name},
                    "sources": {"file": str(use_sources), "sha256": "b" * 64}, "closure": ["lib", "std"]},
        }

        class Config:
            jvm = 21
        cls.run_dir = cls.tmp / "run"
        orig = extract.paths.SOURCES
        extract.paths.SOURCES = cls.tmp / "sources"
        try:
            norm = extract.Normalizer(cls.tc, cls.run_dir)
            for uid in ("lib", "use"):
                extract.run_unit(cls.tc, cls.ev, Config, cls.run_dir, norm, units[uid], units)
        finally:
            extract.paths.SOURCES = orig
        cls.units = units
        jar_keys = {stdlib: "STD", str(cls.lib_jar): "LIB", str(cls.use_jar): "SELF"}
        cls.lib_facts, cls.lib_counts = facts.unit_facts(cls.run_dir / "units" / "lib", units["lib"], "LIB", jar_keys)
        cls.facts, cls.counts = facts.unit_facts(cls.run_dir / "units" / "use", units["use"], "SELF", jar_keys)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def refs_at(self, line, col):
        return {(r["len"], r["target"]) for r in self.facts["references"] if (r["line"], r["col"]) == (line, col)}

    def test_invocations(self):
        inv = self.units["use"]["invocations"]
        self.assertEqual(set(inv), {"classfacts", "doclet", "index", "kindex"})
        self.assertEqual(inv["kindex"]["exit"], 0, inv["kindex"]["stderr_tail"])
        self.assertEqual(self.counts["kotlin_files_indexed"], 1)
        self.assertEqual(self.counts["kotlin_index_failures"], 0)
        lib = self.units["lib"]["invocations"]["kindex"]
        self.assertEqual(lib["exit"], 0, lib["stderr_tail"])          # expect/actual resolved across fragments
        self.assertIn("-Xfragment-refines=jvmMain:commonMain", lib["args"])

    def test_fragments_from_directory_layout(self):
        f = extract.kotlin_fragments("/s", ["/s/commonMain/a.kt", "/s/zlibMain/b.kt", "/s/jvmMain/c.kt"])
        self.assertEqual(f["fragments"], ["commonMain", "jvmMain", "zlibMain"])
        self.assertEqual(sorted(f["refines"]), [("jvmMain", "commonMain"), ("jvmMain", "zlibMain"),
                                                 ("zlibMain", "commonMain")])
        self.assertIsNone(extract.kotlin_fragments("/s", ["/s/okhttp3/a.kt"]))

    def test_kotlin_level_targets(self):
        # line 24: `    val p = Point(1, null)`; line 25: `    val c = Color.RED`
        self.assertIn((5, "LIB|kotlin:fx.Point#<init>(kotlin.Int,kotlin.Int?)|kotlin_constructor"), self.refs_at(24, 13))
        self.assertIn((5, "LIB|kotlin:fx.Color|kotlin_class"), self.refs_at(25, 13))
        self.assertIn((3, "LIB|kotlin:fx.Color#RED|kotlin_enum_entry"), self.refs_at(25, 19))
        # line 23: `suspend fun demo(d: Derived, b: Base<Int>, h: Handler<Int>): String {`
        self.assertIn((7, "LIB|kotlin:fx.Derived|kotlin_class"), self.refs_at(23, 21))
        self.assertIn((7, "LIB|kotlin:fx.Handler|kotlin_typealias"), self.refs_at(23, 47))
        self.assertIn((3, "toolchain|builtin:kotlin:kotlin.Int|kotlin_class"), self.refs_at(23, 38))
        # line 26: `    val v = d.get() + b.get() + Base.K + Base.make("q").value`
        self.assertIn((3, "LIB|kotlin:fx.Derived#get()|kotlin_function"), self.refs_at(26, 15))
        self.assertIn((3, "LIB|kotlin:fx.Base#get()|kotlin_function"), self.refs_at(26, 25))
        self.assertIn((1, "LIB|kotlin:fx.Base.Companion#K|kotlin_property"), self.refs_at(26, 38))
        # line 30: `    val s = "hi".shout(2) + "x".size2` (extension function and property)
        self.assertIn((5, "LIB|kotlin:fx#shout(kotlin.String;kotlin.Int)|kotlin_function"), self.refs_at(30, 18))
        self.assertIn((5, "LIB|kotlin:fx#kotlin.String;size2|kotlin_property"), self.refs_at(30, 33))
        # line 39: `    val r = b.load { 4 }` (suspend function type parameter)
        self.assertIn((4, "LIB|kotlin:fx.Base#load(kotlin.Function1<kotlin.coroutines.Continuation<T>, "
                          "kotlin.Any?>)|kotlin_function"), self.refs_at(39, 15))

    def test_java_targets(self):
        # line 35: `    val ai = AtomicInteger(5)` (JDK constructor, erased like javac)
        self.assertIn((13, "toolchain|java.util.concurrent.atomic.AtomicInteger#<init>(int)|constructor"),
                      self.refs_at(35, 14))
        # line 38: `    th.name = "t"` (synthetic property write -> the setter)
        self.assertIn((4, "toolchain|java.lang.Thread#setName(java.lang.String)|method"), self.refs_at(38, 8))
        # line 40: `    val q = J.twice(Color.valueOf("GREEN").ordinal)` (Java source in the same unit)
        self.assertIn((5, "SELF|u.J#twice(int)|method"), self.refs_at(40, 15))
        self.assertIn((7, "LIB|kotlin:fx.Color#valueOf(kotlin.String)|kotlin_function"), self.refs_at(40, 27))

    def test_locals(self):
        # line 41 uses `c`, declared at line 25 column 9
        self.assertIn((1, "SELF|src:u/Use.kt#25:9"), self.refs_at(41, 74))

    def test_every_library_target_is_declared(self):
        names = set(self.lib_facts["declarations"]) | set(self.lib_facts["jvm_names"])
        lib_targets = {r["target"].split("|", 1)[1] for r in self.facts["references"]
                       if r["target"].startswith("LIB|")}
        self.assertGreater(len(lib_targets), 15)
        self.assertEqual(sorted(t for t in lib_targets if t not in names), [])

    def test_classfacts_kotlin_additions(self):
        d = self.lib_facts["declarations"]
        self.assertIn("kotlin:fx.Color#RED|kotlin_enum_entry", d)
        self.assertIn("kotlin:fx.Point#copy(kotlin.Int,kotlin.Int?)|kotlin_function", d)   # synthesized
        self.assertIn("kotlin:fx#platformName()|kotlin_function", d)
        j = self.lib_facts["jvm_names"]
        self.assertEqual(j["fx.Base#get()|method"]["kotlin"], "kotlin:fx.Base#get()|kotlin_function")
        self.assertEqual(j["fx.PlatformKt#jvmOnly(int)|method"]["kotlin"], "kotlin:fx#onJvm(kotlin.Int)|kotlin_function")
        self.assertEqual(j["fx.Color#RED|enum_constant"]["kotlin"], "kotlin:fx.Color#RED|kotlin_enum_entry")
        self.assertEqual(j["fx.Base$Companion|class"]["kotlin"], "kotlin:fx.Base.Companion|kotlin_class")
        self.assertEqual(j["fx.Derived|class"]["superclass"], "fx.Base")

    def test_kdoc_joined(self):
        d = self.lib_facts["declarations"]
        self.assertEqual(d["kotlin:fx.Color|kotlin_class"]["docs"], "Two colors.")
        self.assertEqual(d["kotlin:fx#platformName()|kotlin_function"]["docs"], "The platform's name.")
        self.assertEqual(d["kotlin:fx.Color|kotlin_class"]["span"]["file"], "commonMain/fx/Lib.kt")


if __name__ == "__main__":
    unittest.main()
