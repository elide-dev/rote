"""Hand-computed expectations for the JVM comparison (no 00 inputs needed)."""

import json
import tempfile
import unittest
from pathlib import Path

from rote11i import jvm


def index(occ, origins):
    return {"occurrences": occ, "origins": origins}


class Targets(unittest.TestCase):
    def test_origin_mapping(self):
        with tempfile.TemporaryDirectory() as d:
            jar = str(Path(d).resolve() / "dep.jar")
            origins = [f"jar:file:{jar}!/a/B.class", "self-source", "unresolved",
                       "jar:file:/jdk/lib/ct.sym!/9/java/lang/String.sig", "jrt:/java.base/x"]
            occ = [["F.java", 1, 1, 1, "a.B", "class", 0],
                   ["F.java", 1, 3, 1, "q.Own", "class", 1],
                   ["F.java", 2, 1, 3, "unresolved:Foo", "unresolved", 2],
                   ["F.java", 2, 5, 6, "java.lang.String", "class", 3],
                   ["F.java", 3, 1, 1, "local:F.java#3:1", "local_variable", 1],
                   ["F.java", 3, 1, 1, "java.lang.Object", "class", 4]]
            f = Path(d) / "index.json"
            f.write_text(json.dumps(index(occ, origins)))
            t, _ = jvm.targets(f, {jar: "g:a:1::dep.jar"})
            self.assertEqual(t[("F.java", 1, 1, 1)], [("g:a:1::dep.jar", "a.B", "class")])
            self.assertEqual(t[("F.java", 1, 3, 1)], [("own", "q.Own", "class")])
            self.assertEqual(t[("F.java", 2, 1, 3)], [("unresolved", "Foo", "")])
            self.assertEqual(t[("F.java", 2, 5, 6)], [("toolchain", "java.lang.String", "class")])
            self.assertEqual(t[("F.java", 3, 1, 1)], sorted([("own-local", "local:F.java#3:1", "local_variable"),
                                                             ("toolchain", "java.lang.Object", "class")]))


class Compare(unittest.TestCase):
    def test_bound_unbound_wrong_no_item(self):
        R = "g:a:1::a.jar"
        truth = {(1,): [(R, "a.B", "class")],
                 (2,): [(R, "a.B#m()", "method")],
                 (3,): [(R, "a.B#n()", "method")],
                 (4,): [(R, "a.B#class", "field")],
                 (5,): [("own", "q.X", "class")]}
        client = {(1,): [(R, "a.B", "class")],
                  (2,): [("unresolved", "m", "")],
                  (3,): [(R, "a.B#m()", "method")],
                  (4,): [(R, "a.B#class", "field")],
                  (5,): [("own", "q.X", "class")],
                  (6,): [(R, "a.B", "class")]}
        table = {"a.B|class", "a.B#m()|method", "a.B#n()|method"}
        c = jvm.compare(truth, client, {R}, {R: table})
        # The class literal a.B#class is an item of its class a.B.
        self.assertEqual((c["truth_dep"], c["bound"], c["unbound"], c["wrong"], c["bound_no_item"]),
                         (4, 2, 1, 1, 0))
        self.assertEqual(c["no_item_causes"], {})
        self.assertEqual((c["truth_other"], c["other_equal"], c["client_extra_positions"]), (1, 1, 1))

    def test_kotlin_shard_cause(self):
        jvm._OWNERS.clear()
        table = {"kotlin:okhttp3.Call#execute()|kotlin_function"}
        self.assertTrue(jvm.no_item_cause("ok", "okhttp3.Call", "interface", table).startswith("Kotlin"))


class Verbose(unittest.TestCase):
    def test_loaded_entries(self):
        log = "[loading /c/a.stub.jar(/p/A.class)]\n[loading /jdk/lib/ct.sym(/9/java/lang/Object.sig)]\n" \
              "[loading /c/a.stub.jar(/p/A.class)]\n[parsing started x]\n"
        per, other = jvm.loaded_entries(log, {"/c/a.stub.jar"})
        self.assertEqual(per, {"/c/a.stub.jar": {"p/A.class"}})
        self.assertEqual(other, 1)


class Stubz(unittest.TestCase):
    """jvm-abi-stub-v2 packaging: sorted entries in one frame, unpacked byte-identically."""

    def test_pack_round_trip_and_page_estimate(self):
        import zipfile
        with tempfile.TemporaryDirectory() as d:
            jar = Path(d) / "s.jar"
            with zipfile.ZipFile(jar, "w") as z:
                z.writestr("b/B.class", b"\xca\xfe" + b"x" * 10)
                z.writestr("a/A.class", b"\xca\xfe\nA\n")      # newlines inside data survive
                z.writestr("META-INF/MANIFEST.MF", b"Manifest-Version: 1.0\n")
            raw = jvm.stubz_pack(jar)
            self.assertTrue(raw.startswith(jvm.STUBZ_MAGIC))
            self.assertEqual(jvm.stubz_entries(raw), [("META-INF/MANIFEST.MF", b"Manifest-Version: 1.0\n"),
                                                     ("a/A.class", b"\xca\xfe\nA\n"),
                                                     ("b/B.class", b"\xca\xfe" + b"x" * 10)])
        pages = {"dictionary_bytes": 100, "releases": {"r": {
            "pages": [10, 20, 30], "entry_page": {"a/A.class": 0, "a/C.class": 0, "b/B.class": 2},
            "directory_bytes": 5}}}
        est = jvm.page_estimate(pages, {"jars": [{"release": "r"}]}, {"r": {"a/A.class", "a/C.class"}})
        self.assertEqual(est, {"bytes": 100 + 5 + 10, "pages": 1})
        self.assertIsNone(jvm.page_estimate(pages, {"jars": [{"release": "q"}]}, {}))


if __name__ == "__main__":
    unittest.main()
