from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import unittest

from memory_lab.contracts import Request
from memory_lab.host import load_replay, scripted


class ReplayTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "decisions.jsonl"
        self.record = {"experiment": "EXP-0018", "case_id": "q1", "query": "上周骑行"}

    def load(self, *records):
        self.path.write_text("\n".join(json.dumps(row) for row in records), encoding="utf-8-sig")
        return load_replay(self.path)

    def test_independent_decisions_including_explicit_skip(self):
        rows = [self.record | {"experiment": f"EXP-{n:04d}"} for n in range(18, 23)]
        rows[1].update(query=None, usage={"prompt_tokens": 42})
        replay = self.load(*rows)
        self.assertEqual(len(replay), 5)
        self.assertEqual(replay["EXP-0018", "q1"], "上周骑行")
        self.assertIsNone(replay["EXP-0019", "q1"])
        self.assertNotIn(("EXP-0019", "q2"), replay)

    def test_duplicates_are_errors_including_explicit_skip(self):
        with self.assertRaisesRegex(ValueError, "line 2: duplicate"):
            self.load(self.record | {"query": None}, self.record)
        self.path.write_text('{"query":null,"query":"text"}', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "duplicate field"):
            load_replay(self.path)

    def test_invalid_input_never_defaults_to_skip(self):
        for change in ({"experiment": "EXP-0017"}, {"experiment": "EXP-0023"},
                       {"case_id": ""}, {"query": ""}, {"query": "  "}, {"query": False},
                       {"query": []}, {"gold": ["s1"]}, {"needs_recall": False},
                       {"usage": {"answer": "a"}}, {"usage": {"total_tokens": -1}}):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "line 1"):
                self.load(self.record | change)
        for malformed in ("", "\n", "{}", "null", "{", "[]"):
            with self.subTest(malformed=malformed), self.assertRaises(ValueError):
                self.path.write_text(malformed, encoding="utf-8")
                load_replay(self.path)


class ScriptedTests(unittest.TestCase):
    def decisions(self, text):
        req = Request(text, datetime(2026, 12, 19, tzinfo=timezone.utc))
        index = "回顾用户先前的活动、偏好或项目状态时使用记忆检索。"
        full = index + "仅在当前上下文不足时查询。提取实体与时间，保留否定和例外。缺证据时说明未知。"
        return [scripted(req, skill) for skill in ("", index, full)]

    def test_empty_index_and_full_skill_branches(self):
        self.assertEqual(self.decisions("天气如何"), [None, None, None])
        self.assertEqual(self.decisions("我的相机"), [None, "我的相机", "我的相机"])
        self.assertEqual(self.decisions("继续练习"), [None, None, "继续练习"])
        query = "帮我回忆一下上周不要买的东西？"
        self.assertEqual(self.decisions(query), [query, query, "上周不要买的东西"])
