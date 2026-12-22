from dataclasses import replace
from datetime import datetime, timezone
from unittest import TestCase

from memory_lab.contracts import Session, Turn
from memory_lab.provenance import Record, Source, locate, make_chunk, make_session, resolve

NOW = datetime(2026, 12, 21, tzinfo=timezone.utc)
CODE = Source("build", "session", "1")
CHAIN = (Record("m1", "message", "跑测试"),
         Record("c1", "tool_call", "pytest", "m1"),
         Record("r1", "tool_result", "结果：失败", "c1", "exit=1"))


class ProvenanceTests(TestCase):
    def test_tool_chain_and_cross_record_excerpt(self):
        row = make_session(CODE, CHAIN, NOW)
        chunk = make_chunk(row, row)
        self.assertEqual(chunk, make_chunk(row, row))
        items = locate(row, row, chunk, row.text.index("test"), len(row.text))
        self.assertEqual([e.record_id for e in items], ["c1", "r1"])
        self.assertEqual([e.parent_id for e in items], ["m1", "c1"])
        self.assertEqual([resolve(row, e) for e in items], ["test", "结果：失败"])
        for ev in items:
            self.assertEqual(row.text[ev.projected_start:ev.projected_end], resolve(row, ev))

    def test_invalid_chain_and_identity_override(self):
        for records in [(), CHAIN[1:], CHAIN[:1] + CHAIN[2:], CHAIN * 2,
                        (Record("self", "message", "x", "self"),)]:
            with self.subTest(records=records), self.assertRaises(ValueError):
                make_session(CODE, records, NOW)
        for name in ["id", "turns", "origin"]:
            with self.assertRaises(ValueError):
                make_session(CODE, CHAIN, NOW, **{name: "bad"})

    def test_version_and_content_are_verified(self):
        source = Source("build", "document", "1")
        records = [Record("p", "paragraph", "😀说明文字", locator="page 2")]
        row = make_session(source, records, NOW)
        new = make_session(replace(source, version="2"), records, NOW)
        self.assertEqual(len({row.id, new.id, make_session(CODE, CHAIN, NOW).id}), 3)
        chunk = make_chunk(row, row)
        ev, = locate(row, row, chunk, 1, 3)
        self.assertEqual((ev.locator, resolve(row, ev)), ("page 2", "说明"))
        for other in (new, replace(row, allowed=False),
                      make_session(source, [replace(records[0], text="😀另一版本")], NOW)):
            with self.assertRaises(ValueError):
                resolve(other, ev)
        with self.assertRaises(ValueError):
            resolve(replace(row, origin=new.origin), replace(ev, source=new.origin))
        with self.assertRaises(ValueError):
            resolve(row, replace(ev, start=0))
        with self.assertRaises(ValueError):
            locate(new, new, chunk, 1, 3)
        for bounds in [(-1, 0), (1, 1), (2, 1), (0, 6)]:
            with self.assertRaises(ValueError):
                locate(row, row, chunk, *bounds)

    def test_projected_excerpts_never_guess(self):
        row = Session("legacy", NOW, (Turn("user", "一句。另一句。"), Turn("user", "一句。")))
        for role, text, result in (("user", "一句。", []), ("summary", "另一句。", []),
                                   ("user", "另一句。", ["另一句。"])):
            doc = replace(row, turns=(Turn(role, text),))
            spans = locate(row, doc, make_chunk(row, doc), 0, len(text))
            self.assertEqual([resolve(row, e) for e in spans], result)
        items = locate(row, row, make_chunk(row, row), 8, 11)
        self.assertEqual(items[0].record_id, "turn:1")
