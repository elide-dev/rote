"""Judgment construction and ranking metrics, against hand-computed values."""

import math
import tempfile
import unittest
from pathlib import Path

from rote07 import corpus, fixtures, judgments, metrics


class Metrics(unittest.TestCase):
    def test_ranking(self):
        m = metrics.ranking(["a", "b", "c"], ["b", "x"])
        self.assertEqual(m["mrr"], 0.5)
        self.assertEqual(m["recall@1"], 0.0)
        self.assertEqual(m["recall@10"], 0.5)
        self.assertAlmostEqual(m["ndcg@10"], (1 / math.log2(3)) / (1 + 1 / math.log2(3)))
        # more relevant groups than k: recall@k normalized by k
        many = [str(i) for i in range(20)]
        self.assertEqual(metrics.ranking(many[:10], many)["recall@10"], 1.0)
        self.assertEqual(metrics.ranking([], ["a"])["mrr"], 0.0)

    def test_pct(self):
        self.assertEqual(metrics.pct([1, 2, 3, 4], 0.5), 2)
        self.assertEqual(metrics.pct(list(range(1, 101)), 0.95), 95)


class Judgments(unittest.TestCase):
    def test_first_sentence(self):
        self.assertEqual(judgments.first_sentence("Parses a [`Config`](struct.Config.html) file. More."),
                         ["parses", "a", "config", "file"])
        self.assertEqual(judgments.first_sentence("Uses v1.2 rules\n\nSecond paragraph."),
                         ["uses", "v1", "rules"])  # words start with a letter
        self.assertEqual(judgments.first_sentence(None), [])

    def test_name_words(self):
        self.assertEqual(judgments.name_words("HTTPServer"), ["http", "server"])
        self.assertEqual(judgments.name_words("choose_app_strategy"), ["choose", "app", "strategy"])

    def test_queries_on_fixture(self):
        with tempfile.TemporaryDirectory() as tmp:
            rows, _, _ = corpus.discover(fixtures.write_tree(Path(tmp)))
            c = judgments.scan(rows)
        qcfg = {"doc_min_words": 2, "doc_max_words": 8}
        g = "alpha@1.0.0|alpha::parse_config|function"
        text, rel = judgments.make_query(c, "name", g, qcfg)
        self.assertEqual(text, "parse_config")
        self.assertEqual(sorted(rel), [g, "alpha@1.1.0|alpha::parse_config|function"])
        text, rel = judgments.make_query(c, "doc", g, qcfg)
        # own path words (alpha, parse, config) and stopwords removed
        self.assertEqual(text, "parses configuration file disk")
        self.assertEqual(sorted(rel), [g, "alpha@1.1.0|alpha::parse_config|function"])
        self.assertEqual(judgments.make_query(c, "path", "alpha@1.0.0|alpha::io::FileReader|struct", qcfg)[0],
                         "io::FileReader")
        self.assertEqual(judgments.make_query(c, "words", g, qcfg)[0], "parse config")
        self.assertIsNone(judgments.make_query(c, "doc", "alpha@1.0.0|alpha::io::FileReader|struct", qcfg))

    def test_split_is_stable(self):
        self.assertEqual(judgments.split_of(1, "name", "x"), judgments.split_of(1, "name", "x"))


if __name__ == "__main__":
    unittest.main()
