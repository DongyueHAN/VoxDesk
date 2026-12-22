"""MEM-15: pin the ranked input and verify both native delivery formats."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from unittest import TestCase

from memory_lab.contracts import Ranking, Request, Session, Turn
from memory_lab.plugins import assemble, default_registry
from memory_lab.provenance import Source
from recall import format_hits, injection_preview

NOW = datetime(2026, 12, 21, tzinfo=timezone.utc)
REQ = Request("会议", NOW, scope="lab")
ROW = Session("a", NOW, tuple(Turn("user", t) for t in (
    "前言", "会议在北楼", "更正，不在北楼，在南楼", "附录")), scope="lab")


class PostprocessingTests(TestCase):
    def test_fixed_candidates_and_native_delivery(self):
        reg = default_registry()
        reg.register("D3", "fixed", lambda index, query, k: Ranking(("a", "b")))
        options = dict(D3="fixed")
        rows = (ROW, replace(ROW, id="b"))
        for mode, texts in (
            ("passthrough", [ROW.text, ROW.text]),
            ("dedup", [ROW.text]),
            ("expand", [ROW.text, ROW.text]),
            ("compress", ["会议在北楼 更正，不在北楼，在南楼"] * 2),
        ):
            with self.subTest(mode=mode), assemble(options | {"D5": mode}, registry=reg) as lab:
                for row in rows:
                    lab.ingest(row)
                result = lab.retrieve(REQ)
                self.assertEqual(result.ranking.ids, ("a", "b"))
                self.assertEqual(result.trace["executed"].count("D3"), 1)
                report = result.trace["delivery"]
                self.assertEqual(report["status"], "delivered")
                self.assertEqual(report["duplicates"], {"b": "a"} if mode == "dedup" else {})
                self.assertEqual([t for _, t in result.context], texts)
                self.assertEqual(result.trace["counts"]["chars"], sum(map(len, texts)))
                for sid, text in result.context:
                    self.assertEqual(text, " ".join(lab.resolve(ev, REQ) for ev in result.evidence
                                                     if ev.source.id == sid))

                payload = dict(hits=[dict(conversation_id=sid, event_date=NOW.date(),
                                          role="user", text=t) for sid, t in result.context])
                tool = format_hits(payload)
                injection, count = injection_preview(payload)
                self.assertEqual(count, len(texts))
                for channel in tool, injection:
                    self.assertEqual(channel.count(texts[0]), len(texts))
                    self.assertIn("更正，不在北楼，在南楼", channel)
                # Native injection has an independent envelope including its header.
                self.assertEqual(injection_preview(payload, max_chars=len(injection) - 1)[1],
                                 count - 1)

    def test_expand_authorized_parent_only_and_resolve_after_change(self):
        with assemble({"B2": "turn", "D5": "expand", "C2": "latest"}) as lab:
            lab.ingest(replace(ROW, key="place", origin=Source("place", "session", "1")))
            for options in (dict(scope="other"), dict(persona="other"),
                            dict(at=NOW + timedelta(days=1)), dict(expires=NOW)):
                lab.ingest(replace(ROW, id=str(options), **options))
            result = lab.retrieve(replace(REQ, k=1))
            self.assertEqual(len(result.context), 1)
            self.assertEqual(result.context[0][1], ROW.text)
            self.assertEqual(result.trace["delivery"]["coordinates"], "parent")
            ev = result.evidence[2]
            self.assertEqual(lab.resolve(ev, REQ), ROW.turns[2].text)
            with self.assertRaises(ValueError):
                lab.resolve(ev, replace(REQ, scope="other"))
            lab.ingest(replace(ROW, id="v2", key="place", origin=Source("place", "session", "2")))
            with self.assertRaises(ValueError):
                lab.resolve(ev, REQ)

    def test_recheck_before_expansion(self):
        def forget(ranking, rows, query):
            lab.forget("a")
            return ranking

        reg = default_registry()
        reg.register("D4", "forget", forget)
        with assemble({"B2": "turn", "D4": "forget", "D5": "expand"}, registry=reg) as lab:
            lab.ingest(ROW)
            with self.assertRaises(ValueError):
                lab.retrieve(REQ)

    def test_conflict_or_budget_never_counts_as_complete(self):
        with assemble({"D5": "compress"}) as lab:
            self.assertEqual(lab.retrieve(REQ).trace["delivery"]["status"], "insufficient")
            lab.ingest(replace(ROW, key="place"))
            short = lab.retrieve(replace(REQ, context_budget=6))
            self.assertFalse(short.context)
            self.assertFalse(short.evidence)
            self.assertEqual(short.trace["delivery"]["issues"], {"a": "budget"})
            lab.ingest(replace(ROW, id="c", key="place", turns=(Turn("user", "会议在东楼"),)))
            conflict = lab.retrieve(REQ)
            self.assertEqual(conflict.trace["delivery"]["status"], "insufficient")
            self.assertIn("conflict", conflict.trace["delivery"]["issues"].values())

    def test_distinct_versions_are_not_duplicates(self):
        with assemble({"D5": "dedup"}) as lab:
            for version in ("1", "2"):
                lab.ingest(replace(ROW, id=version, origin=Source("memo", "session", version)))
            self.assertEqual(len(lab.retrieve(REQ).context), 2)

    def test_derived_projection_is_not_an_original(self):
        with self.assertRaises(ValueError):
            assemble({"A3": "structured", "D5": "expand"})

    def test_child_without_correction_is_insufficient(self):
        with assemble({"B2": "turn", "D5": "passthrough"}) as lab:
            lab.ingest(ROW)
            result = lab.retrieve(replace(REQ, k=1))
            self.assertEqual(result.context[0][1], "会议在北楼")
            self.assertEqual(result.trace["delivery"]["status"], "insufficient")
            self.assertEqual(result.trace["delivery"]["issues"], {"a": "missing_qualifier"})
