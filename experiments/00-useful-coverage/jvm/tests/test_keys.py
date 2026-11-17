"""jvm-context-v1 keys, reference targets, resolver normalization and accounting."""

import copy
import unittest

from rotejvm import analyze, extract, facts, resolve

EVALUATION = {"baseline": {"jvm_flags": ["-XX:+UseSerialGC"]}}


def unit(uid, sha, *, java=0, closure=(), deps=(), sources="s" * 64, mr=None, kind="registry",
         variant="jvmRuntimeElements"):
    comp = uid.split("::")[0]
    return {"id": uid, "component": comp, "kind": kind, "group": "g", "module": comp.split(":")[1],
            "version": comp.split(":")[2], "artifact": {"name": uid.split("::")[1], "sha256": sha},
            "sources": {"sha256": sources} if sources else None, "java_files": java,
            "mr_selected": mr, "closure": list(closure), "deps": list(deps),
            "variant": {"name": variant, "attributes": {}}}


def run(*units, jvm=21):
    return {"project": "p-1", "config": "c", "jvm": jvm, "units": list(units),
            "toolchain": {"java": "jdk"}, "tools": {"tool_sources_sha256": "t", "libraries": {}}}


A = "g:a:1::a-1.jar"
B = "g:b:1::b-1.jar"
C = "g:c:1::c-1.jar"


def keys_of(r):
    return facts.compute_keys(r, EVALUATION)[0]


class Keys(unittest.TestCase):
    def base(self, **kw):
        return run(unit(A, "1" * 64, java=3, closure=[B, C], deps=[B]),
                   unit(B, "2" * 64, closure=[C], deps=[C]),
                   unit(C, "3" * 64), **kw)

    def test_closure_jar_change_splits_only_indexed_dependents(self):
        k1 = keys_of(self.base())
        r2 = self.base()
        r2["units"][2]["artifact"]["sha256"] = "4" * 64  # C's bytes differ
        k2 = keys_of(r2)
        self.assertNotEqual(k1[A], k2[A])  # A's javac/javadoc read C on the classpath
        self.assertEqual(k1[B], k2[B])     # B has no Java sources: no classpath observed
        self.assertNotEqual(k1[C], k2[C])

    def test_release_is_keyed_only_when_observed(self):
        k21 = keys_of(self.base(jvm=21))
        k17 = keys_of(self.base(jvm=17))
        self.assertNotEqual(k21[A], k17[A])  # --release reached javadoc/javac
        self.assertEqual(k21[B], k17[B])     # class files only, not multi-release

    def test_multi_release_selection_is_keyed(self):
        r1 = self.base()
        r1["units"][1]["mr_selected"] = 9
        r2 = self.base()
        r2["units"][1]["mr_selected"] = 11
        self.assertNotEqual(keys_of(r1)[B], keys_of(r2)[B])

    def test_variant_name_is_recorded_not_keyed(self):
        r1 = self.base()
        r2 = copy.deepcopy(r1)
        for u in r2["units"]:
            u["variant"] = {"name": "maven:jar:runtime", "attributes": {}}
        self.assertEqual(keys_of(r1), keys_of(r2))

    def test_tool_identity_splits_everything(self):
        r2 = self.base()
        r2["tools"] = {"tool_sources_sha256": "t2", "libraries": {}}
        k1, k2 = keys_of(self.base()), keys_of(r2)
        self.assertTrue(all(k1[u] != k2[u] for u in (A, B, C)))

    def test_private_units_are_never_keyed_for_lookup(self):
        r = self.base()
        r["units"].append(unit("g:root:1::root-1.jar", "9" * 64, kind="private", deps=[A]))
        self.assertTrue(keys_of(r)["g:root:1::root-1.jar"].startswith("private:"))


class Targets(unittest.TestCase):
    ORIGINS = ["jar:file:///x/jdk/lib/ct.sym!/L/java.base/java/lang/String.sig",
               "jar:file:///m2/g/b/1/b-1.jar!/b/B.class", "self-source", "unresolved", "builtin",
               "jar:file:///m2/g/z/1/z-1.jar!/z/Z.class"]

    def t(self, symbol, kind, origin):
        return facts.target_of(["F.java", 1, 1, 1, symbol, kind, origin], self.ORIGINS, "SELF",
                               {"/m2/g/b/1/b-1.jar": "KEYB"})

    def test_kinds(self):
        self.assertEqual(self.t("java.lang.String", "class", 0), "toolchain|java.lang.String|class")
        self.assertEqual(self.t("b.B#f()", "method", 1), "KEYB|b.B#f()|method")
        self.assertEqual(self.t("a.A#x", "field", 2), "SELF|a.A#x|field")
        self.assertEqual(self.t("local:F.java#3:5", "local_variable", 2), "SELF|src:F.java#3:5")
        self.assertEqual(self.t("unresolved:Foo", "unresolved", 3), "unresolved|Foo")
        self.assertEqual(self.t("Array#length", "field", 4), "toolchain|builtin:Array#length|field")
        self.assertEqual(self.t("z.Z", "class", 5), "unproduced:z-1.jar|z.Z|class")


class Resolution(unittest.TestCase):
    def node(self, a, v, children=(), scope="compile", optional="false"):
        return {"groupId": "g", "artifactId": a, "version": v, "type": "jar", "scope": scope,
                "classifier": "", "optional": optional, "children": list(children)}

    def test_maven_nearest_wins_and_verbose_edges(self):
        # root -> a:1 -> c:2 ; root -> b:1 -> c:1 (omitted: nearest c is 2 via a? both depth 2:
        # first declaration wins), b also has optional d.
        tree = self.node("consumer", "0", [self.node("a", "1", [self.node("c", "2")]),
                                           self.node("b", "1")])
        verbose = self.node("consumer", "0", [
            self.node("a", "1", [self.node("c", "2")]),
            self.node("b", "1", [self.node("c", "1"), self.node("d", "1", optional="true")])])
        comps, root_deps = resolve._normalize_maven({"tree": tree, "verbose": verbose})
        self.assertEqual(sorted(comps), ["g:a:1", "g:b:1", "g:c:2"])
        self.assertEqual(root_deps, ["g:a:1", "g:b:1"])
        self.assertEqual(comps["g:b:1"]["deps"], ["g:c:2"])  # edge kept, mapped to the selected version
        self.assertEqual(comps["g:a:1"]["deps"], ["g:c:2"])

    def test_elide_classpath_to_components(self):
        import os
        import tempfile
        from pathlib import Path
        from unittest import mock
        with tempfile.TemporaryDirectory() as d:
            em2 = Path(d) / "elide-m2"
            files = ["g/root/1/root-1.jar", "g/root/1/root-1-sources.jar", "g/a/2/a-2.jar",
                     "g/n/3/n-3-linux-x86_64.jar"]
            for f in files:
                (em2 / f).parent.mkdir(parents=True, exist_ok=True)
                (em2 / f).write_bytes(b"x")
            # Elide's classpath entries are links under the project's .dev/dependencies/m2.
            dev = Path(d) / "p" / ".dev" / "dependencies" / "m2"
            links = []
            for f in files[:1] + files[2:]:
                link = dev / f
                link.parent.mkdir(parents=True, exist_ok=True)
                os.symlink(em2 / f, link)
                links.append(str(link))
            with mock.patch.object(resolve.paths, "ELIDE_M2", em2):
                comps, root_deps = resolve._normalize_elide({"usage": "main:runtime", "classpath": links},
                                                            "g:root:1")
        self.assertEqual(sorted(comps), ["g:a:2", "g:n:3:linux-x86_64", "g:root:1"])
        self.assertEqual(root_deps, ["g:root:1"])
        self.assertTrue(comps["g:root:1"]["sources"]["file"].endswith("root-1-sources.jar"))
        self.assertIsNone(comps["g:a:2"]["sources"])
        # No POM: a unit's closure is the rest of the classpath, never the root it serves.
        self.assertEqual(comps["g:a:2"]["deps"], ["g:n:3:linux-x86_64"])
        self.assertEqual(comps["g:root:1"]["deps"], ["g:a:2", "g:n:3:linux-x86_64"])

    def write_pom(self, repo, g, a, v, deps=(), parent=None, managed=()):
        def dep(dg, da, scope=None, optional=None):
            return (f"<dependency><groupId>{dg}</groupId><artifactId>{da}</artifactId>"
                    + (f"<scope>{scope}</scope>" if scope else "")
                    + (f"<optional>{optional}</optional>" if optional else "") + "</dependency>")
        par = (f"<parent><groupId>{parent[0]}</groupId><artifactId>{parent[1]}</artifactId>"
               f"<version>{parent[2]}</version></parent>") if parent else ""
        body = (f'<project xmlns="http://maven.apache.org/POM/4.0.0">{par}<groupId>{g}</groupId>'
                f"<artifactId>{a}</artifactId><version>{v}</version>"
                f"<dependencyManagement><dependencies>{''.join(dep(*m) for m in managed)}"
                f"</dependencies></dependencyManagement>"
                f"<dependencies>{''.join(dep(*d) for d in deps)}</dependencies></project>")
        f = repo.joinpath(*g.split("."), a, v, f"{a}-{v}.pom")
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(body)

    def test_pom_edges_inherit_parent_dependencies(self):
        # jackson-datatype-jsr310 declares jackson-annotations itself and inherits
        # jackson-core and jackson-databind from jackson-modules-java8's <dependencies>.
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d:
            repo = Path(d)
            self.write_pom(repo, "m", "parent", "1",
                           deps=[("c", "core"), ("c", "databind"), ("t", "junit", "test")])
            self.write_pom(repo, "d", "jsr310", "1", parent=("m", "parent", "1"),
                           deps=[("c", "annotations"), ("c", "databind", "test"), ("o", "opt", None, "true")])
            edges = resolve.pom_edges("d", "jsr310", "1", repo)
        # The child's own test-scoped databind overrides the inherited compile edge.
        self.assertEqual(edges, {"c:annotations", "c:core"})

    def test_pom_edges_test_jar_does_not_hide_the_jar(self):
        # logback-classic: logback-core as a compile jar and again as a test-scoped test-jar.
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d:
            repo = Path(d)
            f = repo / "l" / "classic" / "1" / "classic-1.pom"
            f.parent.mkdir(parents=True)
            f.write_text('<project xmlns="http://maven.apache.org/POM/4.0.0"><groupId>l</groupId>'
                         "<artifactId>classic</artifactId><version>1</version><dependencies>"
                         "<dependency><groupId>l</groupId><artifactId>core</artifactId></dependency>"
                         "<dependency><groupId>l</groupId><artifactId>core</artifactId><type>test-jar</type>"
                         "<scope>test</scope></dependency></dependencies></project>")
            self.assertEqual(resolve.pom_edges("l", "classic", "1", repo), {"l:core"})

    def test_pom_edges_second_repository(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d:
            first, second = Path(d) / "elide", Path(d) / "maven"
            first.mkdir()
            self.write_pom(second, "k", "coroutines-jvm", "1", deps=[("k", "stdlib")])
            self.assertIsNone(resolve.pom_edges("k", "coroutines-jvm", "1", first))
            self.assertEqual(resolve.pom_edges("k", "coroutines-jvm", "1", [first, second]), {"k:stdlib"})

    def test_closure_passes_through_artifactless_components(self):
        res = {"components": {
            "g:root:1": {"group": "g", "module": "root", "version": "1", "deps": ["g:kmp:1"],
                         "artifacts": [{"file": "/r.jar", "name": "root-1.jar", "sha256": "0", "admitted": True}],
                         "sources": None, "variant": None},
            "g:kmp:1": {"group": "g", "module": "kmp", "version": "1", "deps": ["g:kmp-jvm:1"],
                        "artifacts": [], "sources": None, "variant": None},
            "g:kmp-jvm:1": {"group": "g", "module": "kmp-jvm", "version": "1", "deps": ["g:std:1"],
                            "artifacts": [{"file": "/k.jar", "name": "kmp-jvm-1.jar", "sha256": "1",
                                           "admitted": True}], "sources": None, "variant": None},
            "g:std:1": {"group": "g", "module": "std", "version": "1", "deps": [],
                        "artifacts": [{"file": "/s.jar", "name": "std-1.jar", "sha256": "2", "admitted": False}],
                        "sources": None, "variant": None}}}

        class P:
            def is_private(self, ga):
                return ga == "g:root"
        import os
        orig = os.path.getsize
        os.path.getsize = lambda p: 1
        try:
            units = extract.build_units(P(), None, res)
        finally:
            os.path.getsize = orig
        root = units["g:root:1::root-1.jar"]
        self.assertEqual(root["kind"], "private")
        self.assertEqual(root["deps"], ["g:kmp-jvm:1::kmp-jvm-1.jar"])
        self.assertEqual(root["closure"], ["g:kmp-jvm:1::kmp-jvm-1.jar", "g:std:1::std-1.jar"])
        self.assertEqual(units["g:std:1::std-1.jar"]["kind"], "refused")  # checksum not admitted

    def test_mr_selection(self):
        self.assertIsNone(extract.mr_selection(False, [9, 11], 21))
        self.assertEqual(extract.mr_selection(True, [9, 11, 17], 11), 11)
        self.assertEqual(extract.mr_selection(True, [9, 11, 17], 8), 0)
        self.assertEqual(extract.mr_selection(True, [], 21), 0)


class Accounting(unittest.TestCase):
    def test_work(self):
        r = {"summary": {"context": {"user_s": 3.0, "sys_s": 1.0, "wall_s": 2.0}}}
        deps = [{"key": "a", "cpu_s": 2.0, "refs_cpu_s": 4.0, "sources_bytes": 10},
                {"key": "b", "cpu_s": 6.0, "refs_cpu_s": 0.0, "sources_bytes": 30}]
        w = analyze.work(r, deps, {"b"})
        self.assertEqual(w["declaration"]["base_cpu_s"], 12.0)
        self.assertEqual(w["declaration"]["reuse_cpu_s"], 6.0)
        self.assertAlmostEqual(w["declaration"]["avoided_share"], 0.5)
        self.assertEqual(w["references"]["base_cpu_s"], 8.0)
        self.assertEqual(w["references"]["reuse_cpu_s"], 8.0)
        self.assertAlmostEqual(w["context_establishment_share"], 4.0 / 12.0)
        self.assertAlmostEqual(w["extraction_only_avoided_share"], 6.0 / 12.0)
        self.assertEqual(w["sources_bytes_avoided"], 30)


if __name__ == "__main__":
    unittest.main()
