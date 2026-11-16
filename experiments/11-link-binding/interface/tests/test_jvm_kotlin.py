"""Kotlin consumers (rote11i/jvm_kotlin.py) and the JVM table item rules, hand-computed."""

import unittest

from rote11i import jvm, jvm_kotlin


class Items(unittest.TestCase):
    table = {"p.C|class", "p.C#m()|method", "kotlin:p.K|kotlin_class", "p.K|class",
             "kotlin:p#f(kotlin.Int)|kotlin_function"}

    def test_class_literal_is_an_item_of_its_class(self):
        self.assertTrue(jvm.item_of("p.C#class", "field", self.table))
        self.assertTrue(jvm.item_of("p.K#class", "field", self.table))     # JVM name of a Kotlin class
        self.assertFalse(jvm.item_of("p.D#class", "field", self.table))

    def test_plain_items(self):
        self.assertTrue(jvm.item_of("p.C#m()", "method", self.table))
        self.assertTrue(jvm.item_of("kotlin:p#f(kotlin.Int)", "kotlin_function", self.table))
        self.assertFalse(jvm.item_of("p.C#n()", "method", self.table))

    def test_no_item_causes(self):
        self.assertEqual(jvm.no_item_cause("r", "kotlin:p.Hidden#x", "kotlin_property", self.table),
                         "Kotlin target not declared (internal, private or synthetic)")


class Fragments(unittest.TestCase):
    def test_kmp_layout(self):
        f = jvm_kotlin.fragments("/s", ["/s/commonMain/a.kt", "/s/jvmMain/b.kt", "/s/concurrentMain/c.kt"])
        self.assertEqual(f["fragments"], ["commonMain", "concurrentMain", "jvmMain"])
        self.assertEqual(sorted(f["refines"]), [("concurrentMain", "commonMain"), ("jvmMain", "commonMain"),
                                                 ("jvmMain", "concurrentMain")])

    def test_plain_layout(self):
        self.assertIsNone(jvm_kotlin.fragments("/s", ["/s/com/squareup/moshi/A.kt"]))


class OwnComponent(unittest.TestCase):
    def test_kmp_root_without_artifacts_uses_its_jvm_component(self):
        project = {"private": ["g:lib", "g:lib-jvm"]}
        res = {"components": {
            "g:lib:1": {"group": "g", "module": "lib", "artifacts": [], "sources": None},
            "g:lib-jvm:1": {"group": "g", "module": "lib-jvm", "artifacts": [{"file": "x.jar"}],
                            "sources": {"file": "x-sources.jar"}},
            "g:dep:1": {"group": "g", "module": "dep", "artifacts": [{"file": "d.jar"}],
                        "sources": {"file": "d-sources.jar"}}}}
        cid, c = jvm_kotlin.own_component(project, res)
        self.assertEqual(cid, "g:lib-jvm:1")


if __name__ == "__main__":
    unittest.main()
