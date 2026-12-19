"""Corpus-only LSA tests. No pretrained model or data files are used."""
from datetime import datetime, timezone
import unittest
from unittest.mock import patch

import numpy as np

from memory_lab.contracts import Request, Session, Turn
from memory_lab.matrix import PLANS
from memory_lab.retrieval import rank
from memory_lab.semantic import lsa


class LsaTests(unittest.TestCase):
    def test_empty_and_out_of_vocabulary(self):
        self.assertEqual(lsa([]), [])
        self.assertEqual(lsa(["query"]), [[0.0]])
        self.assertEqual(lsa(["query", " ", "？"]), [[0.0], [0.0], [0.0]])
        vectors = np.asarray(lsa(["absent", "alpha", "", "alpha"]))
        self.assertEqual(vectors.shape, (4, 1))
        np.testing.assert_array_equal(vectors[[0, 2]], 0)
        self.assertGreater(np.linalg.norm(vectors[1]), 0)
        np.testing.assert_allclose(vectors[1], vectors[3])

    def test_held_out_query_never_changes_fit(self):
        docs = ["sql sql 索引", "事务 Database", "coffee", "索引 SQL"]
        a = np.asarray(lsa(["sql", *docs]))
        b = np.asarray(lsa(["coffee coffee coffee", *docs]))
        c = np.asarray(lsa(["SQL unseen words", *docs]))
        np.testing.assert_allclose(a[1:], b[1:])
        np.testing.assert_allclose(a, c)

    def test_matches_independent_small_svd_up_to_rotation(self):
        texts = ["A A b", "a b", "a a c", "d e", "d b"]
        counts = np.array([[2, 1, 0, 0, 0], [1, 1, 0, 0, 0], [2, 0, 1, 0, 0],
                           [0, 0, 0, 1, 1], [0, 1, 0, 1, 0]])
        idf = 1 + np.log(5 / np.array([3, 3, 2, 3, 2]))
        weighted = np.where(counts, 1 + np.log(counts.clip(min=1)), 0) * idf
        weighted /= np.linalg.norm(weighted, axis=1, keepdims=True)
        _, _, vt = np.linalg.svd(weighted[1:], full_matrices=False)
        expected = weighted @ vt[:2].T
        actual = np.asarray(lsa(texts))
        self.assertEqual(actual.shape, (5, 2))
        np.testing.assert_allclose(actual @ actual.T, expected @ expected.T, atol=1e-12)

    def test_han_bigrams_and_case_insensitive_english(self):
        for word in ("据库", "SQL"):
            v = np.asarray(lsa([word, "数据库sql"]))
            self.assertEqual(v.shape, (2, 1))
            self.assertGreater(v[0] @ v[1], 0)
        self.assertEqual(lsa(["据库", "数据，库"])[0], [0.0])

    def test_diagonalize_only_session_gram_and_keep_ties(self):
        texts = ["term0", " ".join(f"term{i}" for i in range(1000)), "alpha", "beta"]
        with patch("numpy.linalg.eigh", wraps=np.linalg.eigh) as eigh:
            v = np.asarray(lsa(texts))
        self.assertEqual(eigh.call_args.args[0].shape, (3, 3))
        self.assertEqual(v.shape, (4, 3))
        np.testing.assert_allclose(v[1:] @ v[1:].T, np.eye(3), atol=1e-12)

    def test_works_through_both_injection_points(self):
        now = datetime(2026, 12, 20, tzinfo=timezone.utc)
        history = tuple(Session(str(i), now, (Turn("user", text),))
                        for i, text in enumerate(["sql index", "coffee", ""]))
        for code in ("EXP-0023", "EXP-0024"):
            strategies = PLANS[code].strategies
            self.assertEqual(rank(history, Request("SQL", now, 1), strategies,
                                  embed=lsa).ids, ("0",))
            self.assertEqual(rank(history, Request("unseen", now), strategies,
                                  embed=lsa).ids, ())


if __name__ == "__main__":
    unittest.main()
