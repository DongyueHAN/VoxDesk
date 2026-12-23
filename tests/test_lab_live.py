"""Controlled checks for the isolated local-model harness."""
from dataclasses import replace
import json
import unittest

from memory_lab.live import ARMS, cases, question


def completion(text="", calls=()):
    return (dict(message=dict(content=text, tool_calls=calls), finish_reason="stop"),
            dict(total_tokens=20, completion_tokens=5))


def tool(query):
    return dict(id="call1", type="function",
                function=dict(name="recall", arguments=json.dumps(dict(query=query))))


class LiveTests(unittest.TestCase):
    def setUp(self):
        self.rows = list(cases())
        self.p = self.rows[0]

    def test_population(self):
        self.assertEqual(len({p.key for p in self.rows}), 32)
        self.assertEqual(sum(p.kind == "常识" for p in self.rows), 4)
        self.assertEqual(sum(p.kind == "未知" for p in self.rows), 4)

    def test_one_real_decision_is_required_before_a_tool_round(self):
        seen = []

        def chat(messages, tools):
            seen.append((list(messages), tools))
            if tools:
                self.assertNotIn("周六", str(messages))
                return completion(calls=[tool("青禾展览")])
            self.assertEqual(messages[-1]["role"], "tool")
            self.assertIn("周六", messages[-1]["content"])
            self.assertNotIn("这份私有记录", str(messages))
            return completion("周六")

        row = question(self.p, "raw_tool", chat)
        self.assertTrue(row["complete"])
        self.assertEqual(row["tokens"], 40)
        self.assertEqual([t for _, t in seen], [True, False])

    def test_missing_calls_and_invalid_calls_are_distinct(self):
        for calls in ([], [tool("")], [tool("x"), tool("y")]):
            row = question(self.p, "extract_tool", lambda *_: completion("未知", calls))
            self.assertEqual(row["invalid"], bool(calls))
            self.assertFalse(row["delivered"])
            self.assertEqual(row["calls"], 1)

    def test_controls_and_permissions(self):
        for arm in ARMS:
            def chat(messages, tools):
                self.assertNotIn("定在十号", str(messages))
                return completion(calls=[tool("紫藤摄影课")]) if tools else completion("未知")

            row = question(self.rows[24], arm, chat)
            self.assertNotIn("b", row["ranking"])
        p = replace(self.rows[24], evidence={"b": "定在十号"})
        with self.assertRaises(ValueError):
            question(p, "oracle", chat)
        for arm in ("off", "oracle"):
            row = question(self.p, arm, lambda *_: completion("未知"))
            self.assertEqual(row["complete"], arm == "oracle")

    def test_review_requires_complete_pairs_and_explicit_abstentions(self):
        from memory_lab.live_review import summarize
        rows = [dict(id=p.key, arm=a, invalid=False, answer="未知", finish="stop",
                     query=None, complete=False, delivered=False, calls=1, ms=1,
                     tokens=10, completion=2) for a in ARMS for p in self.rows]
        labels = {a: "U" * len(self.rows) for a in ARMS}
        report = summarize(rows, labels)
        self.assertEqual(report["off"]["correct"], 4)
        self.assertEqual(report["raw_tool"]["missed"], 28)
        with self.assertRaises(ValueError):
            summarize(rows[:-1], labels)
        with self.assertRaises(ValueError):
            summarize(rows, dict(labels, off="U"))

    def test_explicit_lookup_is_confined_to_first_tool_request(self):
        from memory_lab.live import LOOKUP, SYSTEM
        seen = []

        def chat(messages, tools):
            seen.append(messages[0]["content"])
            return completion(calls=[tool("青禾展览")]) if tools else completion("周六")

        question(self.p, "raw_tool", chat, explicit=True)
        self.assertEqual(seen, [LOOKUP, SYSTEM])
        question(self.p, "off", chat, explicit=True)
        self.assertEqual(seen[-1], SYSTEM)
