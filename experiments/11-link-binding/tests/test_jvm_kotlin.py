"""Kotlin additions to the JVM binder (rote11/jvm_kotlin.py), hand-computed expectations."""

import unittest

from rote11 import jvm, jvm_kotlin


class KotlinTables(unittest.TestCase):
    decls = {
        "kotlin:fx.Base|kotlin_class": {"kind": "kotlin_class",
                                        "signature": {"supertypes": ["kotlin.Any"]}},
        "kotlin:fx.Derived|kotlin_class": {"kind": "kotlin_class", "signature": {
            "supertypes": ["fx.Base<kotlin.String>", "kotlin.Comparable<fx.Derived>"]}},
        "kotlin:fx.Handler|kotlin_typealias": {"kind": "kotlin_typealias", "signature": {}},
        "kotlin:fx.Base#get()|kotlin_function": {"kind": "kotlin_function", "signature": {}},
        "kotlin:fx#shout(kotlin.String;kotlin.Int)|kotlin_function": {"kind": "kotlin_function",
                                                                     "signature": {}},
    }
    jvm_names = {
        "fx.Base|class": {"kotlin": "kotlin:fx.Base|kotlin_class", "superclass": "java.lang.Object",
                          "interfaces": []},
        "fx.Base#get()|method": {"kotlin": "kotlin:fx.Base#get()|kotlin_function"},
        "fx.LibKt|class": {"kotlin": None, "superclass": "java.lang.Object", "interfaces": []},
        "fx.LibKt#shout(java.lang.String,int)|method": {
            "kotlin": "kotlin:fx#shout(kotlin.String;kotlin.Int)|kotlin_function"},
    }

    def test_table_has_kotlin_classifiers_and_jvm_names(self):
        t = jvm.interface_table(self.decls, self.jvm_names)
        self.assertEqual(t["classes"]["kotlin:fx.Derived"], ["kotlin:fx.Base", ["kotlin:kotlin.Comparable"]])
        self.assertEqual(t["classes"]["kotlin:fx.Base"], [None, []])
        self.assertIn("kotlin:fx.Handler", t["classes"])
        self.assertEqual(t["classes"]["fx.Base"], ["java.lang.Object", []])
        self.assertEqual([m[:2] for m in t["members"]["get"]],
                         [["fx.Base", "fx.Base#get()|method"],
                          ["kotlin:fx.Base", "kotlin:fx.Base#get()|kotlin_function"]])
        self.assertEqual([m[:2] for m in t["members"]["shout"]],
                         [["fx.LibKt", "fx.LibKt#shout(java.lang.String,int)|method"],
                          ["kotlin:fx", "kotlin:fx#shout(kotlin.String;kotlin.Int)|kotlin_function"]])

    def test_names(self):
        self.assertEqual(jvm_kotlin.simple_name("kotlin:fx#kotlin.String;size2"), "size2")
        self.assertEqual(jvm_kotlin.simple_name("kotlin:fx#shout(kotlin.String;kotlin.Int)"), "shout")
        self.assertEqual(jvm_kotlin.simple_name("kotlin:fx.Base.Inner"), "Inner")
        self.assertEqual(jvm_kotlin.simple_name("a.B$C"), "C")
        self.assertEqual(jvm_kotlin.spellings("name"), {"name", "getName", "setName", "isName"})
        self.assertEqual(jvm_kotlin.spellings("getName"),
                         {"getName", "getGetName", "setGetName", "isGetName", "name"})
        self.assertTrue(jvm_kotlin.is_kotlin_site("a/B.kt:3:4:5"))
        self.assertFalse(jvm_kotlin.is_kotlin_site("a/B.java:3:4:5"))

    def test_package_members_take_the_first_declaring_jar(self):
        a = {"classes": {"kotlin:p.C": [None, []]},
             "members": {"f": [["kotlin:p", "kotlin:p#f()|kotlin_function", "d1"]],
                         "m": [["kotlin:p.C", "kotlin:p.C#m()|kotlin_function", "d2"]]}}
        b = {"classes": {}, "members": {"g": [["kotlin:p", "kotlin:p#g()|kotlin_function", "d3"]],
                                        "f": [["kotlin:p", "kotlin:p#f()|kotlin_function", "d1"]]}}
        jars = [{"name": "A"}, {"name": "B"}]
        its = {"A": a, "B": b}
        got = jvm_kotlin.package_members(jars, lambda j: its[j["name"]])
        self.assertEqual({k: v["name"] for k, v in got.items()},
                         {"kotlin:p#f()|kotlin_function": "A", "kotlin:p#g()|kotlin_function": "B"})

    def test_name_witness(self):
        mine = {"classes": {}, "members": {"getName": [["q.J", "q.J#getName()|method", "x"]]}}
        same = {"classes": {}, "members": {"getName": [["q.J", "q.J#getName()|method", "x"]]}}

        class B:
            def iface(self, j):
                return mine
        changed = [{"name": "g:q", "sha": "s1"}]
        ok = jvm_kotlin.name_witness(B(), changed, {"g:q": "g:q:1"}, lambda c: None)
        self.assertEqual(ok("name"), (False, "s1"))       # a new Java getter makes `name` resolvable
        self.assertEqual(ok("other"), (True, None))
        ok = jvm_kotlin.name_witness(B(), changed, {"g:q": "g:q:1"}, lambda c: same)
        self.assertEqual(ok("name"), (True, None))        # the producer's version declared the same


if __name__ == "__main__":
    unittest.main()
