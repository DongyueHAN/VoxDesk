"""Integrity of the synthetic probes, independent of any candidate ranker."""
from collections import Counter
from datetime import timedelta
import unittest

from memory_lab.chinese import chinese


class ChineseTests(unittest.TestCase):
    def setUp(self):
        self.rows = tuple(chinese())

    def test_coverage_and_replay(self):
        self.assertEqual(tuple(chinese()), self.rows)
        self.assertEqual(Counter(c.category for c in self.rows), {
            "长期事实": 5, "用户偏好": 5, "时间历史": 15, "知识更新纠错": 15,
            "跨会话专题": 15, "学习进度缺失": 10, "口语ASR": 10,
            "作用域角色": 10, "无关拒答": 10, "遗忘派生": 5,
        })
        self.assertEqual(len({c.id for c in self.rows}), 100)
        self.assertEqual(len({c.request.text for c in self.rows}), 100)
        self.assertEqual(Counter((bool(c.gold), c.needs_recall) for c in self.rows),
                         {(True, True): 81, (False, True): 9, (False, False): 10})

    def test_integrity_and_authorization(self):
        for c in self.rows:
            with self.subTest(case=c.id):
                req = c.request
                self.assertEqual(req.now.utcoffset(), timedelta(hours=8))
                at = req.as_of or req.now
                self.assertLessEqual(at, req.now)
                self.assertEqual(sorted(c.history, key=lambda s: s.at), list(c.history))
                ids = {s.id for s in c.history}
                self.assertEqual(len(ids), len(c.history))
                self.assertLess(len(c.gold), len(ids))
                self.assertLessEqual(len(c.gold), req.k)
                self.assertLessEqual(c.gold | c.forbidden, ids)
                self.assertFalse(c.gold & c.forbidden)
                for s in c.history:
                    self.assertRegex(s.id, r"^s[0-9]{3}$")
                    self.assertLessEqual(s.at, req.now)
                    self.assertTrue(s.turns)
                    for turn in s.turns:
                        self.assertIn(turn.role, ("user", "assistant"))
                        self.assertTrue(turn.text.strip())
                    if s.expires:
                        self.assertGreater(s.expires, s.at)
                    if (s.scope not in ("", req.scope) or s.persona not in ("", req.persona)
                            or s.at > at or (s.expires and s.expires <= at)):
                        self.assertIn(s.id, c.forbidden)
                    if s.id in c.gold and s.key:
                        later = [t for t in c.history if t.key == s.key and
                                 (t.scope, t.persona) == (s.scope, s.persona) and s.at < t.at <= at]
                        self.assertFalse(later)

    def test_required_contrasts(self):
        for c in self.rows:
            if c.category == "知识更新纠错":
                self.assertEqual((len(c.gold), len(c.forbidden)), (1, 1))
                old, new = [s for s in c.history if s.id in c.gold | c.forbidden]
                self.assertTrue(old.key)
                self.assertEqual(old.key, new.key)
                self.assertIn(new.id, c.gold)
            if c.category == "跨会话专题":
                self.assertGreaterEqual(len(c.gold), 2)
            if c.category == "遗忘派生":
                self.assertTrue(c.forbidden)
                for s in c.history:
                    if s.id in c.forbidden:
                        self.assertLessEqual(s.expires, c.request.now)
        self.assertTrue(any(len(c.history) > c.request.k for c in self.rows))
        self.assertTrue(any(s.pinned for c in self.rows for s in c.history))
        self.assertTrue(any(c.request.as_of for c in self.rows))
