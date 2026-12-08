"""Unit tests with hand-computed expectations (no inputs from other experiments)."""

import time
import unittest

from rote15 import baselines, common, javacpos, netbeans, report, rote, select, sessions


class NetworkModel(unittest.TestCase):
    def test_transfer(self):
        # 1 MiB over 100 Mbit/s = 8,388,608 bits / 1e8 = 0.08388608 s; 2 RTT x 20 ms = 0.04 s.
        p = {"rtt_ms": 20.0, "mbit_s": 100.0}
        self.assertAlmostEqual(common.transfer_s(2**20, 2, p), 0.12388608, places=9)
        self.assertEqual(common.transfer_s(0, 0, p), 0.0)

    def test_percentiles(self):
        v = [5, 1, 4, 2, 3]
        self.assertEqual(common.pct(v, 50), 3)
        self.assertEqual(common.pct(v, 95), 5)
        self.assertEqual(common.pct(v, 0), 1)
        self.assertEqual(common.median([4, 1, 3, 2]), 2.5)
        self.assertIsNone(common.median([]))


class Anchors(unittest.TestCase):
    def test_last_identifier_in_span(self):
        text = "    let x = grep::Searcher::new();"
        # span "grep::Searcher" starts at 0-based column 12, length 14 -> "Searcher" at 18.
        self.assertEqual(baselines.anchor_col(text, 12, 14), 18)
        # Read as 0-based, column 13 still spans "rep::Searcher:", whose last identifier starts at 18.
        self.assertEqual(baselines.anchor_col(text, 13, 14), 18)

    def test_one_based_fallback(self):
        text = "(x)"
        # col 3 is out of range 0-based; col-1 = 2 is ")" (no identifier); falls back to the clamp.
        self.assertEqual(baselines.anchor_col(text, 3, 1), 2)
        self.assertEqual(baselines.anchor_col("ab", 1, 1), 1)
        self.assertIsNone(baselines.anchor_col(None, 0, 1))

    def test_jdt_uri(self):
        u = ("jdt://contents/guava-32.1.2-jre.jar/com.google.common.net/HttpHeaders.java"
             "?=consumer/%5C/path%5C/to%5C/guava.jar%3Corg.example(Foo.class")
        self.assertEqual(baselines.jdt_class_of(u), ("guava-32.1.2-jre.jar", "com/google/common/net/HttpHeaders"))
        u2 = "jdt://contents/a.jar/p.q/Outer$Inner.class?=x"
        self.assertEqual(baselines.jdt_class_of(u2), ("a.jar", "p/q/Outer"))
        self.assertIsNone(baselines.jdt_class_of("file:///tmp/A.java"))

    def test_depth(self):
        edges = {"r": ["a", "b"], "a": ["c"], "b": [], "c": ["r"]}   # cycle back to the root
        # r -> a -> c (-> r is on the stack and counts 0): 3 edges.
        self.assertEqual(baselines._depth(set(edges), edges, ["r"]), 3)
        self.assertEqual(baselines._depth({"x"}, {"x": []}, ["x"]), 0)


class Answers(unittest.TestCase):
    def test_prefix_hits(self):
        ex = {"k1": '{"path":"a::b::Foo","kind":"struct"}', "k2": '{"path":"a::fob","kind":"fn"}',
              "k3": '{"path":"a::Bar","kind":"struct"}'}
        self.assertEqual(select.prefix_hits(ex, "Fo", "a"), [["a", "a::b::Foo", "struct"]])
        self.assertEqual(select.prefix_hits(ex, "fo", "a"), [["a", "a::fob", "fn"]])
        self.assertEqual(select.leaf('"node:tls"::ConnectionOptions'), "ConnectionOptions")

    def test_compare_verdicts(self):
        qs = [{"id": "d0", "op": "declaration", "truth": "X"},
              {"id": "d1", "op": "declaration", "truth": "Y"},
              {"id": "p0", "op": "prefix", "truth": [["a", "a::Foo", "struct"]]},
              {"id": "r0", "op": "references", "truth": [["u1", "f.rs", 3, 4, 5], ["u1", "f.rs", 9, 1, 2]]},
              {"id": "r1", "op": "references", "truth": [["u1", "f.rs", 3, 4, 5]]}]
        own = [{"id": "o0", "op": "own", "truth": {"src/a.ts:1:2:3": 1}}]
        rec = {"answers": {
            "d0": {"answered": True, "value": "X"},
            "d1": {"answered": True, "value": "Z"},                 # claimed and different: wrong
            "p0": {"answered": False, "cause": "unbound"},
            "r0": {"answered": True, "value": ["u1\x1ff.rs:3:4:5", "u1\x1ff.rs:9:1:2"]},
            "r1": {"answered": False, "value": ["u1\x1ff.rs:3:4:5"]},
            "o0": {"answered": True, "value": {"src/a.ts:1:2:3": 1}}}}
        rows = {r["id"]: r for r in rote.compare("ts", "x/y", qs, own, rec)}
        self.assertEqual(rows["d0"]["verdict"], "equal")
        self.assertEqual(rows["d1"]["verdict"], "wrong")
        self.assertEqual(rows["p0"]["verdict"], "unbound")
        self.assertEqual(rows["r0"]["verdict"], "equal")
        self.assertEqual(rows["r1"]["verdict"], "unbound")
        self.assertEqual(rows["o0"]["verdict"], "equal")

    def test_redirected_duplicate_install(self):
        qs = [{"id": "r0", "op": "references", "truth": [["u1", "f.ts", 3, 4, 5]]}]
        rec = {"answers": {"r0": {"answered": True, "value": ["u1\x1ff.ts:3:4:5", "stub\x1ff.ts:3:4:5"]}}}
        rows = rote.compare("ts", "x/y", qs, [], rec, ts_stub_units={"stub"})
        self.assertEqual((rows[0]["verdict"], rows[0]["redirected"]), ("equal", 1))
        rows = rote.compare("ts", "x/y", qs, [], rec, ts_stub_units=set())
        self.assertEqual(rows[0]["verdict"], "wrong")

    def test_sandbox_profile(self):
        p = rote.sandbox_profile(["/a/b", "/a/b", "/c"])
        self.assertEqual(p, '(version 1)(allow default)(deny file-read* (subpath "/a/b"))'
                            '(deny file-read* (subpath "/c"))')


class NetBeans(unittest.TestCase):
    def test_coordinates_and_repo_root(self):
        self.assertEqual(netbeans.coordinates("com.google.guava:guava:32.1.2-jre"),
                         ("com.google.guava", "guava", "32.1.2-jre", None))
        self.assertEqual(netbeans.coordinates("io.netty:netty-tcnative:2.0.65.Final:osx-aarch_64")[3], "osx-aarch_64")
        f = "/x/elide-m2/com/google/guava/guava/32.1.2-jre/guava-32.1.2-jre.jar"
        self.assertEqual(netbeans.repo_root(f, "com.google.guava:guava:32.1.2-jre"), "/x/elide-m2")
        self.assertIsNone(netbeans.repo_root("/x/other/guava.jar", "com.google.guava:guava:32.1.2-jre"))
        with self.assertRaises(ValueError):
            netbeans.coordinates("guava")

    def test_pom_lists_every_closure_component_once(self):
        inv = {"root": "org.example:consumer:1", "jvm": 21, "jars": [
            {"file": "/r/org/example/consumer/1/consumer-1.jar", "component": "org.example:consumer:1"},
            {"file": "/r/com/google/guava/guava/32.1.2-jre/guava-32.1.2-jre.jar", "component": "com.google.guava:guava:32.1.2-jre"},
            {"file": "/r/com/google/guava/guava/32.1.2-jre/guava-32.1.2-jre.jar", "component": "com.google.guava:guava:32.1.2-jre"},
            {"file": "/r/io/netty/netty-tcnative/2.0.65.Final/netty-tcnative-2.0.65.Final-osx-aarch_64.jar",
             "component": "io.netty:netty-tcnative:2.0.65.Final:osx-aarch_64"}]}
        x = netbeans.pom(inv, 21)
        self.assertEqual(x.count("<dependency>"), 2)
        self.assertNotIn("<artifactId>consumer</artifactId><version>1</version>", x)
        self.assertIn("<artifactId>guava</artifactId><version>32.1.2-jre</version></dependency>", x)
        self.assertIn("<version>2.0.65.Final</version><classifier>osx-aarch_64</classifier>", x)
        self.assertIn("<maven.compiler.release>21</maven.compiler.release>", x)
        self.assertIn("<offline>true</offline>", netbeans.settings_xml("/r"))

    def test_jar_entry_uri(self):
        u = "jar:file:/r/com/google/guava/guava/32.1.2-jre/guava-32.1.2-jre-sources.jar!/com/google/common/net/HttpHeaders.java"
        jar, entry = netbeans.jar_entry_of(u)
        self.assertEqual(entry, "com/google/common/net/HttpHeaders.java")
        self.assertTrue(jar.endswith("/guava-32.1.2-jre-sources.jar"))
        self.assertEqual(netbeans.jar_entry_of("jar:file:/r/with%20space/a-sources.jar!/p/A.java")[1], "p/A.java")
        self.assertIsNone(netbeans.jar_entry_of("file:///tmp/A.java"))
        self.assertIsNone(netbeans.jar_entry_of("nbjrt:file:/jdk/!/modules/java.base/?CLASS#java.lang.String"))
        self.assertEqual(netbeans.src_uri("/r/a b-sources.jar", "p/A.java"), "jar:file:/r/a%20b-sources.jar!/p/A.java")

    def test_ps_time(self):
        self.assertAlmostEqual(netbeans.cpu_seconds("0:40.81"), 40.81)
        self.assertAlmostEqual(netbeans.cpu_seconds("1:02:03.50"), 3723.5)
        self.assertAlmostEqual(netbeans.cpu_seconds("1-00:00:01"), 86401.0)

    def test_launcher_inputs(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d:
            h = Path(d)
            (h / "etc").mkdir()
            (h / "etc" / "netbeans.clusters").write_text("# platform first\nplatform\nnb\nergonomics\nide\njava\nmissing\n")
            for c in ("platform", "nb", "ergonomics", "ide", "java"):
                (h / c).mkdir()
            (h / "etc" / "netbeans.conf").write_text(
                'netbeans_default_userdir="x"\n'
                'netbeans_default_options="-J-Xss2m -J-Dfoo=bar -J-javaagent:\\"${BASEDIR}/ide/agent.jar\\""\n')
            # platform (nbexec adds it) and ergonomics (features on demand) are left out; missing dirs too.
            self.assertEqual(netbeans.clusters(h), [str(h / "nb"), str(h / "ide"), str(h / "java")])
            self.assertEqual(netbeans.default_options(h), ["-J-Xss2m", "-J-Dfoo=bar", f"-J-javaagent:{h}/ide/agent.jar"])
            av = netbeans.argv(h, h / "work", "/jdk")
            self.assertIn("--nogui", av)
            self.assertEqual(av[-1], "--start-java-language-server=listen:0")
            self.assertEqual(av[av.index("--clusters") + 1], f"{h}/nb:{h}/ide:{h}/java")
            self.assertEqual(av[av.index("--jdkhome") + 1], "/jdk")


class TimeToReady(unittest.TestCase):
    def _run(self):
        stages = {s: {"wall_s": w, "cpu_s": w, "children_cpu_s": 0.0, "bytes": b, "rtts": n}
                  for s, w, b, n in (("startup", 0.1, 0, 0), ("establish", 0.1, 1000, 1),
                                     ("manifest", 0.1, 1000, 1), ("link", 0.2, 2000, 1),
                                     ("own", 1.0, 4000, 1), ("queries", 0.1, 2000, 1))}
        return {"tier": 1, "stages": stages, "outer_wall_s": 2.0, "process_cpu_s": 0.6, "children_cpu_s": 1.0,
                "answers": {"d0": {"local_s": 0.01, "bytes": 2000, "rtts": 1}},
                "rows": [{"id": "d0", "op": "declaration", "verdict": "equal"}],
                "audit": {"dependency_opened": 0, "dependency_probed": 0, "examples": [],
                          "client": {"opened": 3}, "own_tool": {"opened": 4}}}

    def test_rote_ttr(self):
        p = {"bb": {"name": "bb", "rtt_ms": 20.0, "mbit_s": 100.0}}
        r = report.rote_tier([self._run()], 1, p)
        # 10,000 bytes = 80,000 bits / 1e8 = 0.0008 s; 5 round trips x 20 ms = 0.1 s.
        self.assertAlmostEqual(r["ttr_cold_s"]["bb"], 2.0 + 0.1 + 0.0008, places=9)
        self.assertEqual(r["ttr_warm_s"], 2.0)
        self.assertAlmostEqual(r["own_cpu_s"], 1.0)
        self.assertAlmostEqual(r["dependency_cpu_s"], 1.6 - 1.0)
        # First dependency answer: startup..link walls (0.5) + query 0.01, network over
        # 4,000 + 2,000 bytes and 3 + 1 round trips: 0.08 + 0.00048.
        self.assertAlmostEqual(r["first_dependency_answer_s"]["bb"], 0.51 + 0.08 + 0.00048, places=9)

    def test_baseline_ttr_on_sets(self):
        p = {"bb": {"name": "bb", "rtt_ms": 20.0, "mbit_s": 100.0}}
        runs = [{"mode": "cold", "cpu_s": 5.0, "session_s": 9.0,
                 "answers": {"d0": {"t": 3.0, "detail": None}, "r0": {"t": None, "detail": "x"}}},
                {"mode": "warm", "cpu_s": 4.0, "session_s": 8.0,
                 "answers": {"d0": {"t": 2.0, "detail": None}, "r0": {"t": None, "detail": "x"}}}]
        inv = {"bytes": 10**7, "rtts": 3, "unpack_cpu_s": 0.5}
        b = report.baseline_side("ts", runs, inv, p, {"both": ["d0"], "baseline": ["d0"]})
        # Cold: 3.0 s session + 0.5 s unpack + 0.06 s RTT + 0.8 s for 10 MB.
        self.assertAlmostEqual(b["cold"]["ttr_s"]["both"]["bb"], 3.0 + 0.5 + 0.06 + 0.8, places=9)
        self.assertAlmostEqual(b["warm"]["ttr_s"]["both"]["bb"], 2.0 + 0.5, places=9)
        self.assertEqual(b["cold"]["cpu_s"], 5.5)
        # JVM: 00's resolution is charged to a baseline on a pre-resolved classpath (JDT LS),
        # not to one that resolves in-session (NetBeans over Maven).
        inv = {"bytes": 10**7, "rtts": 3, "resolution_wall_s": 2.0, "resolution_cpu_s": 6.0}
        j = report.baseline_side("jvm", runs, inv, p, {"both": ["d0"], "baseline": ["d0"]})
        self.assertAlmostEqual(j["cold"]["ttr_s"]["both"]["bb"], 3.0 + 2.0 + 0.06 + 0.8, places=9)
        self.assertEqual(j["cold"]["cpu_s"], 11.0)
        n = report.baseline_side("jvm", runs, inv, p, {"both": ["d0"], "baseline": ["d0"]}, charge_resolution=False)
        self.assertAlmostEqual(n["cold"]["ttr_s"]["both"]["bb"], 3.0 + 0.06 + 0.8, places=9)
        self.assertEqual(n["cold"]["cpu_s"], 5.0)

    def test_summary_with_a_second_baseline(self):
        profiles = [{"name": "bb", "rtt_ms": 20.0, "mbit_s": 100.0}]
        cfg = {"revision": "test", "status": "draft",
               "network_model": {"profiles": profiles, "headline_profile": "bb"},
               "gates": {"declaration_coverage_min": 0.99, "bound_references_min": {"jvm": 0.95},
                         "dependency_cpu_ratio_min": {"jvm": 10.0}, "ttr_wall_ratio_min": {"jvm": 4.0},
                         "ts_first_dependency_answer_ratio_min": 3.0, "cold_p95_ms_tier3_max": 50.0,
                         "cold_p95_ms_cached_manifest_max": 20.0, "bytes_fetched_max_fraction_of_baseline": 0.25}}
        run = TimeToReady._run(self)
        run["rows"] = [{"id": "d0", "op": "declaration", "verdict": "equal",
                        "javac": {"agree": False, "server": [3, 3, None, None], "javac": [3, 3, 5, 2]}},
                       {"id": "r0", "op": "references", "verdict": "equal"}]
        run["answers"]["r0"] = {"local_s": 0.01, "bytes": 1000, "rtts": 1}
        rote_runs = [run, {**run, "tier": 3}]

        def base(t_d0, t_r0, cpu, javac=None):
            return [{"mode": m, "cpu_s": cpu, "session_s": 9.0,
                     "answers": {"d0": {"t": t_d0, "detail": None, "javac": javac}, "r0": {"t": t_r0, "detail": "x"}}}
                    for m in ("cold", "warm")]
        rec = {"eco": "jvm", "run": "p/c", "queries": [{"id": "d0", "op": "declaration"}, {"id": "r0", "op": "references"}],
               "own": [], "inventory": {"bytes": 10**6, "rtts": 2, "resolution_wall_s": 1.0, "resolution_cpu_s": 1.0},
               "rote": rote_runs,
               "baseline": base(3.0, None, 20.0, {"agree": False, "server": [1, 0, 5, 1], "javac": [3, 2, 5, 1]}),
               "baselines": {"netbeans": [dict(r, charges_resolution=False)
                                         for r in base(4.0, 6.0, 30.0, {"agree": True, "server": [3, 2, 5, 1],
                                                                        "javac": [3, 2, 5, 1]})],
                             "other": None}}
        row = report.summarize_config(cfg, rec)
        self.assertEqual(row["sets"]["both"], ["d0"])
        self.assertEqual(row["baselines"]["netbeans"]["sets"]["both"], ["d0", "r0"])
        self.assertNotIn("other", row["baselines"])
        # JDT LS is charged the 1.0 s resolution, NetBeans is not.
        self.assertAlmostEqual(row["baseline"]["cold"]["ttr_s"]["both"]["bb"], 3.0 + 1.0 + 0.04 + 0.08, places=9)
        self.assertAlmostEqual(row["baselines"]["netbeans"]["side"]["cold"]["ttr_s"]["both"]["bb"], 6.0 + 0.04 + 0.08, places=9)
        agg = report.aggregate(cfg, [row])["jvm"]
        self.assertEqual(agg["baseline"]["both"], 1)
        self.assertEqual(agg["baselines"]["netbeans"]["both"], 2)
        # Declaration ranges against javac: JDT LS's symbol starts two lines early (-1),
        # NetBeans's is javac's (+1).
        self.assertEqual(agg["baseline"]["javac_ranges"]["score"], -1)
        self.assertEqual(agg["baselines"]["netbeans"]["javac_ranges"]["score"], 1)
        md = report.markdown(cfg, {}, {"jvm": agg}, [row])
        self.assertIn("| jvm | JDT LS | 0 | 1 | -1 | d0: server 1:0–5:1, javac 3:2–5:1 |", md)
        self.assertIn("| jvm | NetBeans LSP (Maven project) | 1 | 0 | +1 | – |", md)
        # Rote's published span without an end position differs from javac's range too.
        self.assertEqual(agg["rote1"]["javac_ranges"], {"agree": 0, "differ": 1,
                                                         "examples": ["d0: server 3:3–(no end), javac 3:3–5:2"]})
        self.assertIn("| jvm | Rote tier 1 | 0 | 1 | -1 | d0: server 3:3–(no end), javac 3:3–5:2 |", md)
        self.assertEqual(agg["baselines"]["netbeans"]["answered"]["references"], 1.0)
        self.assertEqual(agg["baselines"]["netbeans"]["configs"], 1)
        md = report.markdown(cfg, {}, {"jvm": agg}, [row])
        self.assertIn("NetBeans LSP (Maven project) (on Q_both)", md)
        self.assertIn("## Further baselines, per configuration", md)


class JavacRanges(unittest.TestCase):
    def test_parse_and_verdict(self):
        jp = javacpos.parse("OK 109 2 113 3 3 4")
        self.assertEqual(jp, {"start": [109, 2], "end": [113, 3], "linemap": [[109, 3], [113, 4]]})
        self.assertEqual(javacpos.parse("ERR member x not in Y"), {"error": "member x not in Y"})
        # The annotated method: javac starts at the annotation (line 109), the identifier is
        # on line 111; a selection range there is on a line of javac's range.
        self.assertTrue(javacpos.on_a_line_of(jp, 110))
        self.assertFalse(javacpos.on_a_line_of(jp, 113))
        same = {"start": {"line": 108, "character": 2}, "end": {"line": 112, "character": 3}}
        doc = {"start": {"line": 105, "character": 2}, "end": {"line": 112, "character": 3}}
        self.assertEqual(javacpos.verdict(same, jp), {"agree": True, "server": [109, 2, 113, 3],
                                                      "javac": [109, 2, 113, 3]})
        # Rote's published span (javac LineMap columns): begin only is not the range.
        self.assertTrue(javacpos.span_verdict({"begin": [109, 3], "end": [113, 4]}, jp)["agree"])
        self.assertEqual(javacpos.span_verdict({"begin": [109, 3], "end": None}, jp),
                         {"agree": False, "server": [109, 3, None, None], "javac": [109, 3, 113, 4]})
        self.assertIsNone(javacpos.span_verdict(None, jp))
        self.assertFalse(javacpos.verdict(doc, jp)["agree"])
        self.assertIsNone(javacpos.verdict(doc, {"error": "x"}))
        self.assertIsNone(javacpos.verdict(None, jp))
        tally = javacpos.tally({"d1": {"t": 1.0, "javac": javacpos.verdict(doc, jp)},
                                "d2": {"t": 1.0, "javac": javacpos.verdict(same, jp)},
                                "d3": {"t": None, "javac": None}, "r0": {"t": 2.0}})
        self.assertEqual((tally["agree"], tally["differ"], tally["score"]), (1, 1, 0))
        self.assertEqual(tally["examples"], ["d1: server 106:2–113:3, javac 109:2–113:3"])

    def test_symbol_name_strips_parameters_and_type_parameters(self):
        self.assertEqual(sessions.symbol_name("renumberBci(IntList, Map)"), "renumberBci")
        self.assertEqual(sessions.symbol_name("EntityGraph<T>"), "EntityGraph")
        self.assertEqual(sessions.symbol_name("Map<K, V>.Entry"), "Map")
        self.assertEqual(sessions.symbol_name("UNIMPLEMENTED"), "UNIMPLEMENTED")
        self.assertEqual(sessions.symbol_name(None), "")

    def test_driver_records_extra_fields(self):
        class Srv:
            pass
        res, passes = sessions.drive(Srv(), {"a": lambda: (True, "found", {"javac": {"agree": True}}),
                                             "b": lambda: (False, "no")},
                                     time.perf_counter(), 0.0, 1.0, lambda: True, poll_s=0.0)
        self.assertEqual(res["a"]["javac"], {"agree": True})
        self.assertIsNotNone(res["a"]["t"])
        self.assertNotIn("javac", res["b"])


class Driver(unittest.TestCase):
    def test_answers_and_quiet_termination(self):
        calls = {"a": 0, "b": 0}

        def a():
            calls["a"] += 1
            return calls["a"] >= 2, "x"

        def b():
            calls["b"] += 1
            return False, "never"
        quiet = iter([False, False, True, True, True, True])
        t0 = time.perf_counter()
        res, passes = sessions.drive(None, {"a": a, "b": b}, t0, 0.0, 30, lambda: next(quiet), poll_s=0.0)
        self.assertIsNotNone(res["a"]["t"])
        self.assertIsNone(res["b"]["t"])
        # Pass 1 (busy): nothing; pass 2 (busy): a answered; pass 3 (quiet): nothing new -> stop.
        self.assertEqual(passes, 3)
        self.assertEqual(res["a"]["attempts"], 2)


if __name__ == "__main__":
    unittest.main()
