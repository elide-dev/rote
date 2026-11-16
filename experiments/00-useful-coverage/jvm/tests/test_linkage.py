"""linkage-v1: facts for code-free releases from published metadata, applied by table lookup."""

import json
import unittest

from rotejvm import linkage

POM_RELOC = b"""<project xmlns="http://maven.apache.org/POM/4.0.0"><distributionManagement><relocation>
<groupId>new.g</groupId><artifactId>new-a</artifactId></relocation></distributionManagement></project>"""
MODULE = json.dumps({"variants": [
    {"name": "metadataApiElements", "attributes": {"org.jetbrains.kotlin.platform.type": "common"}},
    {"name": "jvmApiElements-published", "attributes": {"org.jetbrains.kotlin.platform.type": "jvm",
                                                        "org.gradle.usage": "java-api"},
     "available-at": {"group": "g", "module": "lib-jvm", "version": "1"}},
    {"name": "jvmRuntimeElements-published", "attributes": {"org.jetbrains.kotlin.platform.type": "jvm",
                                                            "org.gradle.usage": "java-runtime"},
     "available-at": {"group": "g", "module": "lib-jvm", "version": "1"}},
    {"name": "jsApiElements-published", "attributes": {"org.jetbrains.kotlin.platform.type": "js"},
     "available-at": {"group": "g", "module": "lib-js", "version": "1"}}]}).encode()


class Classify(unittest.TestCase):
    def test_kinds(self):
        self.assertEqual(linkage.classify("g:lib:1", b"<project/>", MODULE),
                         ("kmp-root", "g:lib-jvm:1", "jvmRuntimeElements-published"))
        self.assertEqual(linkage.classify("old.g:a:2", POM_RELOC, None)[:2], ("relocation", "new.g:new-a:2"))
        self.assertEqual(linkage.classify("g:bom:1", b"<project/>", None), ("code-free", None, None))


class Apply(unittest.TestCase):
    def test_follows_target_keeps_resolved_versions(self):
        comps = {"g:app:1": {"deps": ["g:lib:1"], "artifacts": []},
                 "g:lib:1": {"deps": ["g:std:3"], "artifacts": []},
                 "g:std:3": {"deps": [], "artifacts": []}}
        lock = {"releases": {"g:lib:1": {"kind": "kmp-root", "target": "g:lib-jvm:1"}},
                "targets": {"g:lib-jvm:1": {"components": {
                    "g:lib-jvm:1": {"deps": ["g:std:2"], "files": {"lib-jvm-1.jar": "x"}},
                    "g:std:2": {"deps": [], "files": {"std-2.jar": "y"}}}}}}
        added = linkage.apply(comps, lock)
        self.assertEqual(added, ["g:lib-jvm:1"])                 # g:std stays at the resolved 3
        self.assertEqual(comps["g:lib:1"]["deps"], ["g:lib-jvm:1", "g:std:3"])
        self.assertEqual(comps["g:lib-jvm:1"]["deps"], ["g:std:3"])
        self.assertTrue(comps["g:lib-jvm:1"]["linkage"])
        self.assertFalse(comps["g:lib-jvm:1"]["artifacts"][0]["admitted"])   # no file on disk here
        self.assertEqual(linkage.apply({"g:a:1": {"deps": [], "artifacts": []}}, None), [])


if __name__ == "__main__":
    unittest.main()
