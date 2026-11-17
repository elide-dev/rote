"""jvm-producer-v1 keys, applicability rules and the soundness comparison, against hand-computed values."""

import json
import struct
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from rotejvm import backfill, facts, producer, report_v2

TOOLCHAIN = {"java": "jdk", "tools": "t"}
TDIG = facts.digest(TOOLCHAIN)


def unit(uid, sha, *, java=0, closure=(), sources="s" * 64, mr=None, kind="registry"):
    comp = uid.split("::")[0]
    return {"id": uid, "component": comp, "kind": kind,
            "artifact": {"name": uid.split("::")[1], "sha256": sha},
            "sources": {"sha256": sources} if sources else None, "java_files": java,
            "mr_selected": mr, "closure": list(closure)}


A, B, C = "g:a:1::a-1.jar", "g:b:1::b-1.jar", "g:c:1::c-1.jar"


def closure(**kw):
    return {A: unit(A, "1" * 64, java=3, closure=[B, C]),
            B: unit(B, "2" * 64, java=1, closure=[C]),
            C: unit(C, "3" * 64, **kw)}


class ProducerKey(unittest.TestCase):
    def test_key_is_the_documented_digest(self):
        keys = producer.content_keys(closure(), 21, TOOLCHAIN)
        base_b = {"artifact_sha256": "2" * 64, "sources_sha256": "s" * 64, "release": 21, "mr_selected": None,
                  "toolchain": TDIG}
        base_c = {"artifact_sha256": "3" * 64, "sources_sha256": "s" * 64, "release": None, "mr_selected": None,
                  "toolchain": TDIG}
        want_a = facts.digest({"profile": "jvm-producer-v1", "artifact_sha256": "1" * 64,
                               "sources_sha256": "s" * 64, "release": 21, "mr_selected": None,
                               "toolchain": TDIG, "classpath": [facts.digest(base_b), facts.digest(base_c)]})
        want_c = facts.digest({"profile": "jvm-producer-v1", **base_c, "classpath": None})
        self.assertEqual(keys[A], want_a)
        self.assertEqual(keys[C], want_c)

    def test_resolver_labels_are_not_keyed(self):
        # A resolver may name a file differently from its Central path; keys never see the name.
        u1 = closure()
        u2 = {k.replace("a-1.jar", "renamed.jar"): dict(v) for k, v in closure().items()}
        u2["g:a:1::renamed.jar"]["artifact"] = {"name": "renamed.jar", "sha256": "1" * 64}
        u2["g:a:1::renamed.jar"]["component"] = "other:coords:9"
        self.assertEqual(producer.content_keys(u1, 21, TOOLCHAIN)[A],
                         producer.content_keys(u2, 21, TOOLCHAIN)["g:a:1::renamed.jar"])

    def test_classpath_version_and_order_split_indexed_units_only(self):
        k = producer.content_keys(closure(), 21, TOOLCHAIN)
        other = closure()
        other[C]["artifact"]["sha256"] = "4" * 64           # another version of c on the classpath
        k2 = producer.content_keys(other, 21, TOOLCHAIN)
        self.assertNotEqual(k[A], k2[A])
        self.assertNotEqual(k[B], k2[B])
        reordered = closure()
        reordered[A]["closure"] = [C, B]
        self.assertNotEqual(k[A], producer.content_keys(reordered, 21, TOOLCHAIN)[A])

    def test_release_keyed_only_with_java_sources(self):
        k17, k21 = (producer.content_keys(closure(), r, TOOLCHAIN) for r in (17, 21))
        self.assertNotEqual(k17[A], k21[A])
        self.assertEqual(k17[C], k21[C])                     # no Java sources: bytes and MR only
        mr = closure(mr=9)
        self.assertNotEqual(producer.content_keys(mr, 21, TOOLCHAIN)[C], k21[C])

    def test_min_release_reads_class_files(self):
        with tempfile.TemporaryDirectory() as d:
            jar = Path(d) / "x.jar"
            with zipfile.ZipFile(jar, "w") as z:
                z.writestr("a/A.class", b"\xca\xfe\xba\xbe" + struct.pack(">HH", 0, 52))   # Java 8
                z.writestr("a/B.class", b"\xca\xfe\xba\xbe" + struct.pack(">HH", 0, 55))   # Java 11
                z.writestr("module-info.class", b"\xca\xfe\xba\xbe" + struct.pack(">HH", 0, 61))
                z.writestr("META-INF/versions/17/a/A.class", b"\xca\xfe\xba\xbe" + struct.pack(">HH", 0, 61))
            self.assertEqual(producer.min_release(jar), 11)
        self.assertEqual(producer.releases_for(11, [8, 11, 17, 21, 25]), [11, 17, 21, 25])
        self.assertEqual(producer.releases_for(26, [8, 11, 17, 21, 25]), [])

    def test_central_identity(self):
        self.assertEqual(producer.coordinates_of("com/google/guava/guava/32.1.2-android/guava-32.1.2-android.jar"),
                         ("com.google.guava", "guava", "32.1.2-android", None))
        self.assertEqual(producer.coordinates_of("g/x/1.0/x-1.0-jdk8.jar"), ("g", "x", "1.0", "jdk8"))
        with tempfile.TemporaryDirectory() as d:
            m2, em2 = Path(d) / "m2", Path(d) / "elide-m2"
            f = em2 / "com/google/guava/guava/33.6.0-android/guava-33.6.0-android.jar"
            f.parent.mkdir(parents=True)
            f.write_bytes(b"")
            with mock.patch.object(producer.paths, "M2", m2), mock.patch.object(producer.paths, "ELIDE_M2", em2):
                # Elide's local repository mirrors Central, as Maven's does.
                self.assertEqual(producer.central_path_of(str(f), "com.google.guava", "guava", "33.6.0-android",
                                                          f.name),
                                 "com/google/guava/guava/33.6.0-android/guava-33.6.0-android.jar")


def variant(key, release, mr=None, refs=True):
    return {"key": key, "release": release, "profile_release": release or 8, "mr_selected": mr,
            "iface": f"{key}.iface", "refs": f"{key}.refs" if refs else None}


class Applicability(unittest.TestCase):
    REC = {"status": "ok", "sources_sha256": "s" * 64,
           "variants": [variant("K8", 8, 0), variant("K11", 11, 11), variant("K17", 17, 11),
                        variant("K21", 21, 11)]}

    def cu(self, mr=11, sources="s" * 64):
        return {"sources": {"sha256": sources} if sources else None, "mr_selected": mr}

    def test_exact_applies_everything(self):
        status, exact, iface, at = backfill.choose_variants(self.cu(), 17, "K17", self.REC)
        self.assertEqual((status, exact["key"], iface["key"], at["key"]), ("exact", "K17", "K17", "K17"))

    def test_interface_prefers_the_consumer_release(self):
        status, exact, iface, at = backfill.choose_variants(self.cu(), 21, "consumer-key", self.REC)
        self.assertEqual(status, "interface")
        self.assertIsNone(exact)
        self.assertEqual(iface["key"], "K21")
        self.assertEqual(at["key"], "K21")

    def test_interface_needs_the_same_multi_release_selection(self):
        # A consumer at release 9 selects versions/9 (say): no producer variant read those entries.
        status, exact, iface, at = backfill.choose_variants(self.cu(mr=9), 9, "x", self.REC)
        self.assertEqual(status, "multi-release selection not produced")
        self.assertIsNone(iface)
        # At release 12 the consumer selects versions/11 like the 11, 17 and 21 variants: nearest wins.
        _, _, iface, at = backfill.choose_variants(self.cu(mr=11), 12, "x", self.REC)
        self.assertEqual(iface["key"], "K11")
        self.assertIsNone(at)

    def test_sources_and_backfill_gaps_are_inapplicable(self):
        self.assertEqual(backfill.choose_variants(self.cu(sources="t" * 64), 21, "K21", self.REC)[0],
                         "sources jar differs from the release's own")
        self.assertEqual(backfill.choose_variants(self.cu(), 21, "K21", None)[0], "not backfilled")
        self.assertEqual(backfill.choose_variants(self.cu(), 21, "K21", {"status": "refused"})[0],
                         "producer: refused")


class Soundness(unittest.TestCase):
    def ref(self, line, target, col=1):
        return {"file": "F.java", "line": line, "col": col, "len": 3, "target": target}

    def test_identity_naming_and_translation(self):
        local = [self.ref(2, "KEYB|b.B|class"), self.ref(1, "SELF|src:F.java#1:1"),
                 self.ref(3, "toolchain|java.lang.String|class")]
        named = producer.identity_refs(local, {"KEYB": "rel:bbb", "SELF": "rel:aaa"})
        self.assertEqual([o["target"] for o in named],
                         ["rel:aaa|src:F.java#1:1", "rel:bbb|b.B|class", "toolchain|java.lang.String|class"])
        back = backfill.translate(named, {"rel:bbb": "KEYB", "rel:aaa": "SELF"})
        self.assertEqual(back, sorted(local, key=lambda r: (r["line"], r["target"])))
        # A defining jar the consumer does not have stays foreign, so answers differ.
        self.assertEqual(backfill.translate([self.ref(1, "rel:zzz|z.Z|class")], {})[0]["target"],
                         "rel:zzz|z.Z|class")

    def test_difference_reasons(self):
        consumer = [self.ref(1, "rel:b1|b.B|class"), self.ref(2, "unresolved|Foo"),
                    self.ref(3, "rel:b1|b.B#f(int)|method"), self.ref(4, "toolchain|x|class"),
                    self.ref(5, "rel:b1|b.B|class")]
        prod = [self.ref(1, "rel:b2|b.B|class"), self.ref(2, "rel:c|c.Foo|class"),
                self.ref(3, "rel:b1|b.B#f(long)|method"), self.ref(4, "toolchain|x|class"),
                self.ref(6, "rel:b1|b.B|class")]
        self.assertEqual(dict(backfill.classify_ref_diffs(consumer, prod)), {
            "same symbol, different defining jar (another version on the classpath)": 1,
            "resolved on one side only (producer classpath resolves it)": 1,
            "different symbol (overload or member resolved differently)": 1,
            "occurrence only in consumer facts": 1,
            "occurrence only in producer facts": 1})

    def test_closure_diff(self):
        d = backfill.closure_diff(["g:a:2", "g:b:1", "g:x:1"], ["g:a:1", "g:b:1", "g:y:1"])
        self.assertEqual(d, {"other_versions": ["g:a"], "only_consumer": ["g:x"], "only_producer": ["g:y"]})

    def test_applied_part_differences_fail_the_candidate(self):
        run = {"status": "ok", "unit_coverage": 1.0, "fetched_facts_bytes": 0,
               "query_coverage": {"declaration": 1.0, "prefix": 1.0, "references": 0.0},
               "partial_query_coverage": {"declaration": 1.0, "prefix": 1.0, "references": 0.5},
               "refs_projected_query_coverage": 1.0, "answer_mismatches": 0, "partial_answer_mismatches": 0,
               "refs_projected_answer_mismatches": 2,
               "work": {"declaration": {"avoided_share": 0.9}, "context_establishment_share": 0.1}}
        v2 = {"runs": [run], "latency": {op: {"warm": {"p95_ms": 1}, "cold": {"p95_ms": 1}}
                                         for op in backfill.OPS},
              "soundness": {"failures": [{"part": "declarations"}]},
              "references_at_consumer_release": {"units": {"different": 3}}}
        self.assertEqual(len(report_v2.candidate_view(v2, None, "backfill")["mismatches"]), 1)
        view = report_v2.candidate_view(v2, None, "backfill-refs-projected")
        self.assertEqual(len(view["mismatches"]), 4)
        self.assertEqual(view["runs"][0]["answer_mismatches"], 2)
        self.assertEqual(view["runs"][0]["query_coverage"]["references"], 1.0)
        self.assertEqual(report_v2.candidate_view(v2, None, "backfill-partial")["runs"][0]
                         ["query_coverage"]["references"], 0.5)


class InterfaceTypeCheck(unittest.TestCase):
    """The `interface` rule's per-type classpath check (javadoc-joined variants)."""

    def setUp(self):
        self.decls = {"a.B|class": {"signature": {"superclass": "a.A", "interfaces": []}},
                      "a.B#m(x.T)|method": {"signature": {"descriptor": "(Lx/T;)V"}}}

    def run_check(self, cons, prod, classpath=("x:t:1",)):
        class T:
            coords_sha = {"x:t:1": "p1"}

            def mr_at(self, sha, release):
                return None

            def classes(self, sha, mr):
                return {"c1": cons, "p1": prod}.get(sha)
        cunits = {"d": {"artifact": {"sha256": "c1"}, "mr_selected": None}}
        cu = {"closure": ["d"]}
        iface = {"release": 17, "iface": "f", "classpath": list(classpath)}
        with mock.patch.object(backfill.producer, "load_part",
                               lambda rel, name: {"declarations": self.decls, "exports": {}}):
            return backfill.javadoc_classpath_ok(T(), cu, cunits, {"release": "r"}, iface, 17)

    def test_class_table(self):
        t = backfill.class_table(self.decls, {"k.C|class": {"superclass": "java.lang.Object", "interfaces": []}})
        self.assertEqual(t, {"a.B": ["a.A", []], "k.C": ["java.lang.Object", []]})

    def test_same_resolution_applies(self):
        both = {"x.T": [None, []], "a.A": [None, []]}
        self.assertIsNone(self.run_check(both, dict(both)))

    def test_type_missing_on_consumer_refuses(self):
        # jackson-datatype-jsr310 without jackson-databind: a named type resolved only for the producer.
        self.assertIsNotNone(self.run_check({"a.A": [None, []]}, {"x.T": [None, []], "a.A": [None, []]}))

    def test_jar_without_table_is_undetermined(self):
        self.assertIsNotNone(self.run_check({"x.T": [None, []], "a.A": [None, []]}, None))


if __name__ == "__main__":
    unittest.main()
