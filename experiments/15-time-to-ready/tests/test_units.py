"""Unit tests with hand-computed expectations (no inputs from other experiments)."""

import time
import unittest

from rote15 import baselines, common, report, rote, select, sessions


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
