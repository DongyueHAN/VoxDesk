"""Offline extraction and link expansion require no model, tools or fixtures."""
import unittest
from dataclasses import replace
from datetime import datetime

from memory_lab.contracts import Session, Turn
from memory_lab.evolution import expand, extract


def session(sid, text, key=""):
    at = datetime.fromisoformat("2026-09-01T10:30:00+08:00")
    return Session(sid, at, (Turn("user", text),), key=key)


class ExtractTest(unittest.TestCase):
    def test_keeps_source_roles_order_and_metadata(self):
        original = session("s", "你好。已完成第三章。下周计划复习。谢谢。", "course")
        original = replace(original, persona="tutor", scope="school", pinned=True,
                           expires=original.at.replace(month=10))
        result, = extract((original,))
        self.assertEqual(result, replace(original, turns=(
            Turn("user", "已完成第三章。"), Turn("user", "下周计划复习。"))))
        self.assertEqual(original.turns[0].text, "你好。已完成第三章。下周计划复习。谢谢。")
        self.assertEqual(extract((original,)), (result,))

    def test_qualified_turns_are_not_shortened_or_merged(self):
        guards = (
            Turn("user", "这个办法可以使用。但仅在测试环境；禁止在生产环境使用。"),
            Turn("assistant", "This is permitted. Only if tests pass. Don't deploy yet."),
            Turn("user", "我以前喜欢喝咖啡。最近不喝了。"),
        )
        source = replace(session("s", ""), turns=guards + (
            Turn("assistant", "Hello. Done. Thank you."), Turn("user", "完成 10 题。计划复习。"),
        ))
        result, = extract((source,))
        self.assertEqual(result.turns[:3], guards)
        self.assertNotIn("Hello", result.text)
        for turn in result.turns:
            self.assertTrue(any(t.role == turn.role and turn.text in t.text for t in source.turns))

    def test_short_and_empty_history(self):
        self.assertEqual(extract(()), ())
        source = session("s", "版本 v2.3.4 已完成。")
        empty = replace(source, id="other", turns=())
        self.assertEqual(extract((source, empty)), (source, empty))


class ExpandTest(unittest.TestCase):
    def test_one_hop_with_budget_and_priority(self):
        history = (
            session("a", "VoxDesk [[c]]", "project"),
            session("b", "VoxDesk 文档"),
            session("c", "检查 [[d]]"),
            session("d", "不应扩展第二跳"),
            session("e", "重构", "project"),
            session("f", "无关"),
        )
        self.assertEqual(expand(history, ("a",), 8), ("a", "c", "e", "b"))
        self.assertEqual(expand(history, ("a", "f"), 2), ("a", "c"))
        self.assertEqual(expand(history, ("a", "f"), 3), ("a", "c", "f"))
        self.assertEqual(expand(history, ("a", "f"), 1), ("a",))
        self.assertEqual(expand(history, ("a",), 0), ())

    def test_ignores_invisible_sessions_and_filters_duplicate_ids(self):
        history = (session("s1", "相关记录 [[absent]]"), session("s2", "见 [[s1]]"))
        self.assertEqual(expand(history, ("s1", "absent", "s1", "s2"), 6), ("s1", "s2"))
        self.assertEqual(expand(history, ("absent",), 5), ())
        self.assertEqual(expand(history, (), 5), ())
        self.assertEqual(expand((), ("s1",), 5), ())

    def test_marked_entities_and_history_order_for_ties(self):
        history = (
            session("a", "[[数据库]] @Alice"),
            session("b", "#数据库"),
            session("c", "@alice"),
            session("d", "#数据库 @Alice"),
            session("e", "other"),
        )
        self.assertEqual(expand(history, ("a",), 5), ("a", "d", "b", "c"))
        self.assertEqual(expand(history, ("e", "e", "c"), 2), ("e", "c"))


if __name__ == "__main__":
    unittest.main()
