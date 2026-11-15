"""Projection, index, exact operations and maintenance on hand-checked fixtures."""

import math
import random
import tempfile
import unittest
from pathlib import Path

from rote07 import corpus, fixtures, index, judgments, maintenance, project, reference, textnorm
from rote07.fixtures import A, K1, K2, K3, K4

PROFILE = project.profile_config()


def load_fixtures(root):
    rows, _, _ = corpus.discover(fixtures.write_tree(root))
    projs = {k: project.project_unit(r, corpus.verified_facts(r), PROFILE, "test-profile")
             for k, r in rows.items()}
    return rows, projs


def conf(**weights):
    return {"weights": weights, "k1": 1.2, "b": 0.75, "max_candidates": 1000}


class Text(unittest.TestCase):
    def test_components(self):
        self.assertEqual(textnorm.components("HTTPServer"), ["http", "server"])
        self.assertEqual(textnorm.components("find_iter"), ["find", "iter"])
        self.assertEqual(textnorm.components("u32"), ["u32"])
        self.assertEqual(textnorm.ident_terms("FindIter"), ["find", "iter", "finditer"])
        self.assertEqual(textnorm.ident_terms("find_iter"), ["find", "iter", "finditer"])

    def test_text_and_query(self):
        self.assertEqual(textnorm.text_terms("Returns the [`Foo`](struct.Foo.html) of a file."),
                         ["returns", "foo", "file"])
        self.assertEqual(textnorm.query_terms("app_strategy::choose"),
                         ["app", "strategy", "appstrategy", "choose", "appstrategychoose"])
        self.assertEqual(textnorm.query_terms("choose app strategy"),
                         ["choose", "app", "strategy", "chooseappstrategy"])
        # five words: no joined term
        self.assertNotIn("abcde", textnorm.query_terms("a b c d e"))


class Targets(unittest.TestCase):
    def test_canonical_target(self):
        ct = project.canonical_target
        self.assertEqual(ct(f"{A}|alpha/fn.parse_config.html"), f"{A}|alpha::parse_config|function")
        self.assertEqual(ct(f"{A}|alpha/function.parse_config.html"), f"{A}|alpha::parse_config|function")
        self.assertEqual(ct(f"{A}|alpha/io/index.html"), f"{A}|alpha::io|module")
        self.assertEqual(ct(f"{A}|alpha/module.io.html"), f"{A}|alpha::io|module")
        self.assertEqual(ct(f"{A}|a/type.T.html"), f"{A}|a::T|type_alias")
        self.assertEqual(ct(f"{A}|alpha/struct.Config.html#method.load"),
                         f"{A}|alpha::Config|struct#method.load")
        for verbatim in (f"{A}|src:lib.rs#1-2", "toolchain|std/x/struct.S.html",
                         "unproduced:z.rlib|z/fn.f.html", "url|https://docs.rs/x", "crate:z|z/fn.f.html"):
            self.assertEqual(ct(verbatim), verbatim)

    def test_reference_spellings(self):
        self.assertEqual(reference.decl_urls("a::b::f", "function"), {"a/b/fn.f.html", "a/b/function.f.html"})
        self.assertEqual(reference.decl_urls("a::m", "module"), {"a/m/index.html", "a/module.m.html"})


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.rows, self.projs = load_fixtures(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def test_discover_excludes_private(self):
        self.assertEqual(sorted(self.rows), sorted([K1, K2, K3, K4]))

    def test_payload_sharing(self):
        p1 = {e["subject"]: e["payload"] for e in self.projs[K1]["entries"]}
        p3 = {e["subject"]: e["payload"] for e in self.projs[K3]["entries"]}
        p4 = {e["subject"]: e["payload"] for e in self.projs[K4]["entries"]}
        self.assertEqual(p1, p3)  # same declarations, other context
        self.assertEqual(p1["alpha::parse_config|function"], p4["alpha::parse_config|function"])  # across versions
        idx = index.build(self.projs)
        self.assertEqual(len(idx.entries), 4 + 1 + 4 + 1)
        self.assertEqual(len(idx.payloads), 4 + 1)

    def test_exact_name_and_negatives(self):
        idx = index.build(self.projs)
        self.assertEqual(idx.exact_name("parse_config"), sorted([
            f"{K1}|alpha::parse_config|function", f"{K3}|alpha::parse_config|function",
            f"{K4}|alpha::parse_config|function"]))
        self.assertEqual(idx.exact_name("Parse_config"), [])
        self.assertEqual(idx.exact_name("parse"), [])

    def test_refs_to_declaration(self):
        idx = index.build(self.projs)
        self.assertEqual(idx.refs_to(f"{K1}|alpha::parse_config|function"), [
            (K1, "lib.rs", 30, 4, 12), (K1, "lib.rs", 31, 8, 12), (K2, "main.rs", 5, 4, 12)])
        # the member anchor is not a reference to the struct itself
        self.assertEqual(idx.refs_to(f"{K1}|alpha::Config|struct"), [(K2, "main.rs", 7, 4, 6)])
        self.assertEqual(idx.refs_to(f"{K1}|alpha::io|module"), [(K2, "main.rs", 6, 4, 2)])
        # same declaration under another rustc key: nobody links to that context
        self.assertEqual(idx.refs_to(f"{K3}|alpha::parse_config|function"), [])

    def test_reference_agrees(self):
        idx = index.build(self.projs)
        c = judgments.Corpus()
        for k in sorted(self.rows):
            c.add_unit(self.rows[k], corpus.verified_facts(self.rows[k]))
        subjects = sorted(idx.entries)
        refs, bindings = reference.answers(self.rows, set(idx.units), subjects, subjects, c)
        for e in subjects:
            self.assertEqual(idx.refs_to(e), refs[e], e)
            got = idx.binding(e)
            got.pop("payload")
            self.assertEqual(got, bindings[e], e)
        for name in ("parse_config", "Config", "nope"):
            self.assertEqual(idx.exact_name(name), reference.exact_name(c, name, set(idx.units)))

    def test_late_target(self):
        idx = index.Index()
        idx.apply(admit=[self.projs[K2]])
        idx.apply(admit=[self.projs[K1]])
        self.assertIn((K2, "main.rs", 5, 4, 12), idx.refs_to(f"{K1}|alpha::parse_config|function"))

    def test_withdrawal_keeps_shared_payload_with_its_own_membership(self):
        idx = index.build(self.projs)
        c = conf(name=1.0, ident=4.0)
        idx.apply(withdraw=[K1])
        hits = idx.search("parse_config", c, 10)["hits"]
        # exact-name matches first; Config follows on the shared term "config"
        self.assertEqual([(g, e) for g, _, e in hits[:2]], [
            ("alpha@1.0.0|alpha::parse_config|function", [f"{K3}|alpha::parse_config|function"]),
            ("alpha@1.1.0|alpha::parse_config|function", [f"{K4}|alpha::parse_config|function"])])
        self.assertEqual(hits[2][0], "alpha@1.0.0|alpha::Config|struct")
        # U1's references are gone with it; U2's link to rustc key A no longer binds
        self.assertEqual(idx.refs_to(f"{K3}|alpha::parse_config|function"), [])
        idx.apply(withdraw=[K3])
        self.assertEqual([g for g, _, _ in idx.search("parse_config", c, 10)["hits"]],
                         ["alpha@1.1.0|alpha::parse_config|function"])  # no live Config entry
        # "settings" occurs only in Config's docs, whose payload has no live entry now
        self.assertNotIn("settings", idx.postings["docs"])
        idx.apply(withdraw=[K4])
        self.assertNotIn("parse", idx.postings["name"])
        self.assertEqual(idx.exact_name("parse_config"), [])

    def test_bm25_hand_computed(self):
        proj = {"key": "x" * 64, "self_key": "e" * 64, "package": {"name": "x", "version": "1"},
                "refs": {}, "entries": [], "payloads": {}}
        for path in ("x::foo_bar", "x::foo"):
            fact = {"path": path, "kind": "function", "docs": None, "signature": None}
            p = project.payload_of(fact, PROFILE)
            pid = corpus.digest(p)
            proj["payloads"][pid] = p
            proj["entries"].append({"subject": f"{path}|function", "path": path, "kind": "function",
                                    "span": None, "decl_digest": "0", "payload": pid})
        idx = index.Index()
        idx.apply(admit=[proj])
        hits = idx.search("foo", conf(name=1.0), 10)["hits"]
        idf = math.log(1.2)                       # N=2, df=2
        foo = idf * 2.2 / (1 + 1.2 * (0.25 + 0.75 * 1 / 2))      # dl=1, avg=2
        foo_bar = idf * 2.2 / (1 + 1.2 * (0.25 + 0.75 * 3 / 2))  # dl=3
        self.assertEqual([g for g, _, _ in hits], ["x@1|x::foo|function", "x@1|x::foo_bar|function"])
        self.assertAlmostEqual(hits[0][1], foo, places=12)
        self.assertAlmostEqual(hits[1][1], foo_bar, places=12)
        self.assertAlmostEqual(foo, 0.2292042, places=6)
        boosted = idx.search("foo", conf(name=1.0, ident=4.0), 10)["hits"]
        self.assertAlmostEqual(boosted[0][1], foo + 4.0, places=12)

    def test_cursor_restart(self):
        idx = index.build({k: self.projs[k] for k in (K1, K2)})
        c = conf(name=1.0, docs=1.0)
        cur = idx.open_cursor("config", "c", 1)
        page1, cur2 = idx.page(cur, c)
        self.assertEqual(len(page1), 1)
        idx.apply(withdraw=[K2])
        with self.assertRaises(index.RestartRequired):
            idx.page(cur2, c)

    def test_refusals(self):
        idx = index.build(self.projs)
        with self.assertRaises(index.Refused):
            idx.apply(admit=[self.projs[K1]])
        with self.assertRaises(index.Refused):
            idx.apply(withdraw=["f" * 64])

    def test_determinism_across_orders(self):
        base = index.build(self.projs).serialize()
        keys = sorted(self.projs)
        for seed in range(5):
            random.Random(seed).shuffle(keys)
            self.assertEqual(index.build(self.projs, order=keys).serialize(), base)

    def test_convergence_random_sequences(self):
        projs = dict(self.projs)
        projs.update(synthetic_units(12, seed=7))
        keys = sorted(projs)
        for seed in range(30):
            rng = random.Random(seed)
            idx = index.Index()
            live = set()
            for _ in range(25):
                out = rng.sample(sorted(live), rng.randint(0, min(2, len(live)))) if live else []
                avail = sorted(set(keys) - live - set(out))
                inn = rng.sample(avail, rng.randint(0, min(3, len(avail))))
                idx.apply(admit=[projs[k] for k in inn], withdraw=out)
                live = (live - set(out)) | set(inn)
                clean = index.build(projs, order=sorted(live))
                self.assertEqual(index.compare(idx, clean), dict.fromkeys(clean.components(), 0))
                self.assertEqual(idx.serialize(), clean.serialize())

    def test_comparison_catches_a_leaky_withdrawal(self):
        """Power check: a withdrawal that forgets reference postings must be caught."""
        class Leaky(index.Index):
            def _withdraw(self, key, work):
                self.units[key]["targets"] = []
                super()._withdraw(key, work)
        idx = Leaky()
        idx.apply(admit=[self.projs[k] for k in sorted(self.projs)])
        idx.apply(withdraw=[K2])
        clean = index.build({k: self.projs[k] for k in (K1, K3, K4)})
        self.assertGreater(index.compare(idx, clean)["refs"], 0)

    def test_maintenance_on_fixtures(self):
        projs = dict(self.projs)
        projs.update(synthetic_units(6, seed=3))
        cfg = {"maintenance": {"seed": 1, "admission_batches": 3, "withdraw_top": 1,
                               "withdraw_random": 1, "readmit": 1, "queries_per_step": 3}}
        confs = {"a": conf(name=3.0, path=1.0, ident=4.0), "b": conf(name=3.0, path=1.0, docs=1.0, sig=0.5)}
        queries = [{"query": q} for q in ("parse_config", "configuration file", "w3 w5", "alpha::io")]
        recs = maintenance.run(projs, cfg, confs, queries)
        self.assertEqual(len(recs), 3 + 2 + 1)
        for r in recs:
            self.assertEqual(sum(r["mismatch"].values()) + r["answer_mismatches"], 0, r["label"])
            self.assertEqual(r["stale_cursor_accepted"], 0)
            self.assertEqual(r.get("suppression_leaks", 0), 0)


def synthetic_units(n, seed):
    """Random small units sharing vocabulary and linking to each other's declarations."""
    rng = random.Random(seed)
    words = [f"w{i}" for i in range(8)]
    keys = [f"{i:x}".rjust(64, "e") for i in range(n)]
    selfs = [f"{i:x}".rjust(64, "f") for i in range(n)]
    out = {}
    for i, key in enumerate(keys):
        crate = f"s{i % 4}"
        version = f"0.{i // 4}.0"
        decls = {}
        for j in range(rng.randint(1, 4)):
            name = "_".join(rng.sample(words, 2))
            path = f"{crate}::{name}"
            decls[f"{path}|function"] = {"path": path, "kind": "function",
                                         "docs": " ".join(rng.choices(words, k=5)), "signature": None,
                                         "span": {"file": "lib.rs", "begin": [j, 0], "end": [j, 1]}}
        refs = []
        for _ in range(rng.randint(0, 5)):
            t = rng.randrange(n)
            refs.append({"file": "lib.rs", "line": rng.randint(1, 9), "col": 0, "len": 1,
                         "target": f"{selfs[t]}|s{t % 4}/fn.{'_'.join(rng.sample(words, 2))}.html"})
        row = type("Row", (), {"key": key, "self_key": selfs[i], "crate": crate,
                               "package": {"name": crate, "version": version, "checksum": "0"},
                               "facts_digest": "0"})
        out[key] = project.project_unit(row, {"declarations": decls, "references": refs}, PROFILE, "t")
    return out


class Missing00(unittest.TestCase):
    def test_fails_clearly_without_00(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(SystemExit) as cm:
                corpus.discover(Path(tmp) / "facts")
            self.assertIn("Run 00 first", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
