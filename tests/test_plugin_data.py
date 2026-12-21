"""Behavior of independently assembled storage, projection and visibility stages."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import unittest
from unittest.mock import Mock

from memory_lab.contracts import Request, Session, Turn
from memory_lab.plugins import assemble


NOW = datetime(2026, 12, 21, tzinfo=timezone.utc)
QUERY = Request("apple", NOW)
SOURCE = Session("a", NOW - timedelta(days=2),
                 (Turn("assistant", "chatter"), Turn("user", "apple 1"), Turn("user", "apple 2")))


class DataPluginTests(unittest.TestCase):
    def test_summary_receives_selected_projection(self):
        for mode, expected in (("raw", "chatter apple 1 apple 2"),
                               ("extract", "apple 1 apple 2"),
                               ("structured", "fruit chatter apple 1 apple 2")):
            summary = Mock(return_value="apple summary")
            with self.subTest(mode=mode), assemble(
                {"A3": mode, "B2": "summary_tree"}, summarize=summary
            ) as engine:
                engine.ingest(replace(SOURCE, key="fruit"))
                result = engine.retrieve(QUERY)
                summary.assert_called_once()
                self.assertEqual(summary.call_args.args[0].text, expected)
                self.assertEqual(result.context, (("a", "apple summary"),))

    def test_expired_replacement_never_revives_older_fact(self):
        for mode in ("latest", "evidence"):
            with self.subTest(mode=mode), assemble({"C2": mode}) as engine:
                old = replace(SOURCE, key="fruit")
                new = replace(old, id="b", at=NOW - timedelta(days=1), expires=NOW)
                engine.ingest(new)
                engine.ingest(old)
                self.assertEqual(engine.retrieve(QUERY).ranking.ids, ())
                before = replace(QUERY, as_of=NOW - timedelta(hours=1))
                self.assertEqual(engine.retrieve(before).ranking.ids, ("b",))

    def test_pinned_preference_and_exact_duplicates_are_independent(self):
        for mode, expected in (("latest", "b"), ("evidence", "a")):
            with self.subTest(mode=mode), assemble({"C2": mode, "C4": "exact"}) as engine:
                engine.ingest(replace(SOURCE, key="fruit", pinned=True))
                engine.ingest(replace(SOURCE, key="fruit", id="b", at=NOW))
                engine.ingest(replace(SOURCE, id="c"))
                engine.ingest(replace(SOURCE, id="d", at=NOW))
                self.assertCountEqual(engine.retrieve(QUERY).ranking.ids, [expected, "d"])

    def test_user_only_and_explicit_filter_work_on_both_stores(self):
        for store in ("memory", "sqlite"):
            with self.subTest(store=store), assemble(
                {"A1": "user", "A2": "explicit", "B1": store}
            ) as engine:
                engine.ingest(SOURCE)
                engine.ingest(replace(SOURCE, id="b", pinned=True))
                self.assertEqual(engine.retrieve(QUERY).context, (("b", "apple 1 apple 2"),))
                engine.forget("b")
                self.assertEqual(engine.retrieve(QUERY).context, ())

    def test_document_intake_and_project_filter(self):
        for intake, scope, ids in (("dialogue", "scoped", ["a"]),
                                   ("documents", "scoped", ["a", "b"]),
                                   ("documents", "project", ["b"])):
            with self.subTest(intake=intake, scope=scope), assemble(
                {"A1": intake, "C3": scope}
            ) as engine:
                engine.ingest(SOURCE)
                engine.ingest(replace(SOURCE, id="b", source="document", scope="demo"))
                engine.ingest(replace(SOURCE, id="c", source="document", scope="other"))
                self.assertCountEqual(engine.retrieve(replace(QUERY, scope="demo")).ranking.ids, ids)
