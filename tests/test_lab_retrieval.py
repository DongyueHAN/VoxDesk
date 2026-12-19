"""Retrieval-only experiments. All storage is in memory; no model downloads."""
from datetime import datetime, timezone
import unittest
from unittest.mock import Mock, patch

from memory_lab.contracts import Request, Session, Turn
from memory_lab.matrix import PLANS
from memory_lab.retrieval import TZ, rank


def day(d):
    return datetime(2026, 12, d, 12, tzinfo=TZ)


def doc(sid, d, text, role="user"):
    return Session(sid, day(d), (Turn(role, text),))


def run(n, history, query, k=5, embed=None):
    request = Request(query, day(19), k)
    return rank(tuple(history), request, PLANS[f"EXP-{n:04d}"].strategies, embed=embed)


class RetrievalBaselineTests(unittest.TestCase):
    def test_unsorted_history_timestamp_tie_and_no_implicit_cutoff(self):
        history = [doc("a", 5, "same"), doc("b", 20, "same"), doc("c", 5, "same")]
        for n in (1, 2, 3, 4, 5, 6):
            with self.subTest(n=n):
                self.assertEqual(run(n, history, "same", 2).ids, ("b", "c"))

    def test_legacy_raw_question_and_native_time_filter(self):
        history = [doc("old", 9, "数据库"), doc("now", 19, "数据库")]
        r = run(2, history, "上周数据库")
        self.assertEqual(r.ids, ("old",))
        self.assertEqual(r.details["keyword"], "数据库")
        self.assertEqual(r.details["since"], "2026-12-07")
        self.assertEqual(r.details["until"], "2026-12-13")
        self.assertGreaterEqual(r.details["ms"], 0)
        self.assertEqual(run(2, history, "What is my pet?").details["keyword"], "Whatismypet")
        self.assertEqual(run(2, history, "").ids, ("now", "old"))

    def test_legacy_budget_applies_to_messages_before_session_dedup(self):
        history = [doc("old", 2, "abc"), Session("new", day(3), (Turn("user", "abc"),) * 8)]
        self.assertEqual(run(2, history, "abc", 10).ids, ("new",))
        long = [doc(str(i), i, "abc " * 100) for i in range(1, 10)]
        r = run(2, long, "abc", 10)
        self.assertTrue(r.details["truncated"])
        self.assertEqual(r.ids, ("9", "8", "7", "6", "5"))

    def test_english_same_candidates_bm25_vs_time(self):
        history = [doc("a", 1, "database homework", "assistant"), doc("b", 2, "homework"),
                   doc("c", 3, "homework"), doc("d", 4, "unrelated")]
        query = 'database "homework" database?'
        recent = run(3, history, query)
        scored = run(4, history, query)
        self.assertEqual(recent.details["terms"], ["database", "homework"])
        self.assertEqual(recent.ids, ("c", "b", "a"))
        self.assertEqual(scored.ids, ("a", "c", "b"))

    def test_isolation_empty_history_query_and_miss(self):
        with patch("paths.EVENTS_DB", None):
            for n in (2, 3, 4, 5, 6):
                self.assertEqual(run(n, [doc("s", 5, "abcd")], "abcd").ids, ("s",))
                self.assertEqual(run(n, [doc("t", 4, "none")], "abcd").ids, ())
                self.assertEqual(run(n, [], "abcd").ids, ())
        for n in (3, 4, 5, 6):
            self.assertEqual(run(n, [doc("a", 1, "test")], "   ").ids, ())

    def test_han_bigrams_and_english(self):
        history = [doc("a", 1, "数据库索引"), doc("b", 2, "RUST")]
        self.assertEqual(run(4, history, "数据库").ids, ())
        r = run(5, history, "数据库 Rust")
        self.assertEqual(r.details["terms"], ["数据", "据库", "rust"])
        self.assertEqual(set(r.ids), {"a", "b"})
        self.assertEqual(run(5, history, "库索").ids, ("a",))
        self.assertEqual(run(5, [doc("a", 1, "数据，库索")], "据库").ids, ())

    def test_window_uses_shanghai_calendar_bounds_before_top_k(self):
        midnight = datetime(2026, 12, 6, 16, tzinfo=timezone.utc)
        history = [Session("mon", midnight, (Turn("user", "课程"),)),
                   doc("sun", 13, "课程"), doc("late", 14, "课程")]
        self.assertEqual(run(5, history, "上周课程", 2).ids, ("late", "sun"))
        result = run(6, history, "上周课程", 2)
        self.assertEqual(result.ids, ("sun", "mon"))
        self.assertEqual(result.details["keyword"], "课程")
        self.assertEqual(run(6, history, "上周").ids, ("sun", "mon"))
        self.assertEqual(run(6, history, "昨日课程").ids, ())


class VectorTests(unittest.TestCase):
    def test_cosine_not_dot_product_and_zero_vector(self):
        history = [doc("a", 4, "same"), doc("b", 3, "large"),
                   doc("c", 2, "empty"), doc("d", 1, "opposite")]
        embed = Mock(return_value=[[1, 0], [1, 0], [10, 10], [0, 0], [-1, 0]])
        self.assertEqual(run(23, history, "query", embed=embed).ids, ("a", "b", "d"))
        embed.assert_called_once_with(["query", "same", "large", "empty", "opposite"])

    def test_injection_and_shape_contract(self):
        history = [doc("a", 1, "value")]
        for n in (23, 24):
            with self.assertRaises(ValueError):
                run(n, history, "query")
            for vectors in ([[1]], [[1], [1, 2]], [[], []], [[1], [float("nan")]]):
                with self.assertRaises(ValueError):
                    run(n, history, "query", embed=Mock(return_value=vectors))
            embed = Mock()
            self.assertEqual(run(n, history, "", embed=embed).ids, ())
            self.assertEqual(run(n, [], "query", embed=embed).ids, ())
            embed.assert_not_called()

    def test_rrf_before_truncation_and_no_out_of_window_embedding(self):
        history = [doc("outside", 19, "data"), doc("dense", 12, "summary"),
                   doc("both", 11, "data"), doc("lexical", 10, "data data data")]
        # Newest dense-only hit, then shared hit, then lexical-only zero vector.
        embed = Mock(return_value=[[1, 0], [1, 0], [1, 1], [0, 0]])
        self.assertEqual(run(6, history, "上周 data", 1).ids, ("lexical",))
        r = run(24, history, "上周 data", 1, embed=embed)
        self.assertEqual(r.ids, ("both",))
        self.assertEqual(r.details["rrf_constant"], 60)
        embed.assert_called_once_with(["data", "summary", "data", "data data data"])


if __name__ == "__main__":
    unittest.main()
