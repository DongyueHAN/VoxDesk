"""Behavioral checks for independently selected search policies."""
from datetime import datetime, timedelta, timezone
import unittest
from unittest.mock import Mock

from memory_lab.contracts import Request, Session, Turn
from memory_lab.engine import SKILL_INDEX
from memory_lab.plugins import assemble


NOW = datetime(2026, 12, 20, 12, tzinfo=timezone(timedelta(hours=8)))


def row(sid, days, text):
    return Session(sid, NOW - timedelta(days=days), (Turn("user", text),))


HISTORY = (row("a", 2, "database homework"), row("b", 1, "homework"),
           row("c", 0, "homework"), row("d", 0, "unrelated"))


def query(policies, text="database homework", rows=HISTORY, budget=2000, **providers):
    with assemble(policies, **providers) as engine:
        for session in rows:
            engine.ingest(session)
        return engine.retrieve(Request(text, NOW, budget=budget))


class SearchPluginTests(unittest.TestCase):
    def test_reranking_reorders_only_recalled_rows(self):
        a = query({"B3": "fts"})
        b = query({"B3": "fts", "D4": "recent"})
        self.assertEqual(a.ranking.ids, ("a", "c", "b"))
        self.assertEqual(b.ranking.ids, ("c", "b", "a"))
        self.assertEqual(tuple(sid for sid, _ in b.context), b.ranking.ids)
        self.assertEqual(query({"B3": "scan", "D3": "recent"}).ranking.ids, ("d", "c", "b", "a"))

    def test_time_transform_filters_before_embedding(self):
        embed = Mock(return_value=[[1.], [1.]])
        cfg = {"B3": "flat", "D3": "dense", "D2": "time"}
        result = query(cfg, "昨天homework", embed=embed)
        self.assertEqual(result.ranking.ids, ("b",))
        embed.assert_called_once_with(["homework", "homework"])
        date_only = query(cfg, "昨天", embed=embed)
        self.assertTrue(date_only.ranking.details["date_only"])
        self.assertEqual(date_only.ranking.ids, ("b",))
        self.assertEqual(embed.call_count, 1)

    def test_hybrid_keeps_both_paths(self):
        embed = Mock(return_value=[[1.], [1.], [0.], [0.], [0.]])
        result = query({"B3": "mixed", "D3": "hybrid"}, "database", embed=embed)
        self.assertEqual(result.ranking.ids, ("d", "a"))
        self.assertEqual(result.ranking.details["dense_count"], 1)
        self.assertEqual(result.ranking.details["lexical_count"], 1)
        self.assertEqual(embed.call_count, 1)

    def test_tool_uses_selected_skill_and_transformed_lookup(self):
        decide = Mock(return_value="database")
        result = query({"E1": "index", "D1": "skill"}, "answer", decide=decide)
        decide.assert_called_once_with(Request("answer", NOW), SKILL_INDEX)
        self.assertEqual(result.ranking.ids, ("a",))
        decide.reset_mock()
        self.assertFalse(query({"D1": "hybrid"}, "昨天missing", decide=decide).ranking.ids)
        decide.assert_not_called()
        decide.return_value = None
        self.assertFalse(query({"D1": "hybrid"}, "answer", decide=decide).triggered)
        decide.assert_called_once()

    def test_windows_use_evidence_without_changing_candidates(self):
        rows = (row("z", 1, "intro " * 40 + "database test"),)
        prefix = query({"D5": "fair"}, "database", rows, 20)
        window = query({"D5": "window"}, "database", rows, 20)
        self.assertEqual(prefix.ranking.ids, window.ranking.ids)
        self.assertNotIn("database", prefix.context[0][1])
        self.assertIn("database", window.context[0][1])

    def test_incompatible_or_missing_dependencies_fail_before_lookup(self):
        for cfg in ({"D3": "hybrid"}, {"D3": "dense", "B3": "flat"},
                    {"D1": "tool"}, {"E1": "full"}, {"D4": "cross"}):
            with self.subTest(cfg=cfg), self.assertRaises(ValueError):
                assemble(cfg)
