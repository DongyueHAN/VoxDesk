"""B2 authorization, overlap, record identity and session scoring."""
from dataclasses import replace
from datetime import datetime, timezone
from unittest import TestCase

from memory_lab.chunking import Partitions
from memory_lab.contracts import Case, Request, Session, Turn
from memory_lab.metrics import score
from memory_lab.plugins import assemble, default_registry
from memory_lab.provenance import Record, Source, make_session

NOW = datetime(2026, 12, 21, tzinfo=timezone.utc)
REQ = Request("上线", NOW)


class ChunkTests(TestCase):
    def test_repeated_turns_keep_independent_evidence_but_only_one_hit(self):
        row = Session("s", NOW, (Turn("user", "今晚上线"), Turn("user", "今晚上线"),
                                 Turn("user", "更正，今晚不上线")))
        case = Case("id", "correction", (row,), REQ, frozenset({"s"}),
                    evidence=(("s", row.turns[-1].text),))
        with assemble({"B2": "turn"}) as lab:
            lab.ingest(row)
            lab.ingest(replace(row, id="other", scope="private"))
            result = lab.retrieve(REQ)
            self.assertEqual(result.trace["eligible"], 3)
            self.assertEqual(len(set(result.ranking.ids)), 3)
            self.assertEqual({ev.record_id for ev in result.evidence},
                             {"turn:0", "turn:1", "turn:2"})
            by_start = sorted(result.evidence, key=lambda e: e.projected_start)
            self.assertEqual([lab.resolve(e, REQ) for e in by_start], [t.text for t in row.turns])
            a, b, c = sorted((item.chunk for item in result.recalled), key=lambda x: x.start)
            self.assertEqual((a.next_id, b.previous_id, b.next_id, c.previous_id),
                             (b.id, a.id, c.id, b.id))
            self.assertEqual([r.id for r in lab.index_rows()[:3]], [a.id, b.id, c.id])
            scores = score(case, result)
            self.assertEqual(scores["precision"], 1 / 3)
            self.assertEqual(scores["recall"], 1)
            self.assertEqual(scores["whole_turn_complete"], 1)
            self.assertEqual(score(replace(case, forbidden=case.gold), result)["forbidden"], 1)
            lab.forget("s")
            with self.assertRaises(ValueError):
                lab.resolve(by_start[-1], REQ)

    def test_window_crossing_negation_and_changed_version(self):
        body = "甲" * 251 + "更正，今晚不上线，等通知。" + "乙" * 200
        row = Session("s", NOW, (Turn("user", body),))
        with assemble({"B2": "window"}) as lab:
            lab.ingest(row)
            rows = lab.index_rows()
            self.assertEqual([(r.chunk.start, r.chunk.end) for r in rows],
                             [(0, 256), (192, 448), (384, len(body))])
            result = lab.retrieve(REQ)
            ev, = result.evidence
            self.assertIn("更正，今晚不上线", lab.resolve(ev, REQ))
            self.assertEqual(ev.start, 192)
            self.assertEqual(ev.chunk_id, rows[1].id)
            lab.forget("s")
            lab.ingest(replace(row, turns=(Turn("user", body + "。"),)))
            self.assertNotEqual(lab.index_rows()[1].id, rows[1].id)
            with self.assertRaises(ValueError):
                lab.resolve(ev, REQ)

    def test_structure_keeps_call_chain_and_document_headings(self):
        code = make_session(Source("job", "coding_session", "v1"),
                            [Record("m", "message", "检查上线"),
                             Record("c", "tool_call", "test", "m"),
                             Record("r", "tool_result", "失败", "c"),
                             Record("n", "message", "不发布")], NOW)
        doc = make_session(Source("file", "document", "v2"),
                           [Record("p", "paragraph", "# 第一节\n说明\n## 上线\n禁止", locator="p3")], NOW)
        with assemble({"A1": "documents", "B2": "structure"}) as lab:
            lab.ingest(code)
            lab.ingest(doc)
            self.assertEqual([r.text for r in lab.index_rows()],
                             ["检查上线 test 失败", "不发布", "# 第一节\n说明\n", "## 上线\n禁止"])
            result = lab.retrieve(REQ)
            evidence = {e.record_id: e for e in result.evidence}
            self.assertEqual(evidence["r"].parent_id, "c")
            self.assertEqual(evidence["p"].source.version, "v2")
            self.assertEqual(evidence["p"].locator, "p3")
            self.assertEqual(lab.resolve(evidence["p"], REQ), "## 上线\n禁止")

    def test_invalid_bounds_and_unknown_parent_rejected_before_index(self):
        for bounds in ({"x": ((0, 1),)}, {"s": ((0, 9),)}, {"s": ((0, 1), (0, 1))}):
            registry = default_registry()
            registry.register("B2", "bad", lambda rows: Partitions(bounds))
            with assemble({"B2": "bad"}, registry=registry) as lab:
                lab.ingest(Session("s", NOW, (Turn("user", "上线"),)))
                with self.assertRaisesRegex(ValueError, "B2"):
                    lab.retrieve(REQ)
