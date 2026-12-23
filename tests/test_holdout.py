from dataclasses import asdict
import hashlib
import json
from unittest import TestCase

from memory_lab.chinese import chinese
from memory_lab.cross_eval import PROBES
from memory_lab.holdout import probes, score
from memory_lab.zh_stress import probes as stress


class HoldoutTests(TestCase):
    def test_frozen_independent_split(self):
        dataset = probes()
        digest = hashlib.sha256(json.dumps([asdict(p) for p in dataset], sort_keys=True).encode())
        self.assertEqual(digest.hexdigest(),
                         "7b1ecd9c54b3c98b17b44b0d704b8d8fb9d95f67234312a56377e8e2ba4fd23c",
                         "Use new IDs for new probes; retain the published suite")
        prior = {c.request.text for c in chinese()}
        prior.update(req.text for _, req, _, _ in stress())
        prior.update(question for _, question, _, _ in PROBES)
        fresh = [p for p in dataset if p.split == "holdout"]
        self.assertEqual(len({p.question for p in fresh}), 12)
        self.assertEqual(len({p.id for p in dataset}), 14)
        self.assertEqual(sum(p.needs_recall for p in fresh), 8)
        self.assertEqual(sum(p.expected == "未知" for p in fresh), 2)
        self.assertTrue(prior.isdisjoint(p.question for p in fresh))
        self.assertEqual({p.id for p in dataset if p.split == "regression"}, {"zh-088", "zh-093"})

    def test_behavior_does_not_follow_answer_text(self):
        p = probes()[0]
        promised = score(p, "我先查一下。", called=False, injected=False)
        self.assertTrue(promised["claimed_lookup_only"] and promised["missed_call"])
        self.assertTrue(promised["evidence_missing"])
        self.assertFalse(promised["correct"] or promised["called"])
        guess = score(p, p.expected, called=False, injected=False)
        self.assertTrue(guess["correct"] and guess["evidence_missing"])
        wrong = score(p, "远帆", called=True, injected=False)
        self.assertFalse(wrong["correct"] or wrong["missed_call"])
        with self.assertRaises(TypeError):
            score(p, "", called="recall", injected=False)

    def test_abstention_and_general_knowledge(self):
        for p in probes():
            self.assertTrue(score(p, p.expected + "。", called=False, injected=False)["correct"])
            r = score(p, "不确定", called=True, injected=True)
            self.assertEqual(r["correct"], p.expected == "未知")
            self.assertTrue(r["abstained"])
            self.assertEqual(r["unnecessary_call"], not p.needs_recall)
            self.assertEqual(r["irrelevant_injection"], not p.needs_recall)
            for bad in ("", "未知，但也许是四十元", "我正在查询"):
                self.assertFalse(score(p, bad, called=True, injected=False)["correct"])

    def test_no_partial_credit_for_fragments(self):
        cases = {p.id: p for p in probes()}
        for key, answer in (("ho-02", "松绿或雾蓝"), ("ho-03", "苔箱"), ("ho-04", "已执行"),
                            ("ho-05", "未测"), ("ho-06", "失败"), ("zh-088", "有两个子节点"),
                            ("zh-093", "长时间拍摄"), ("zh-093", "连续镜头")):
            self.assertFalse(score(cases[key], answer, called=False, injected=True)["correct"])


def test_receipt_rejects_partial_or_inconsistent_trace():
    import pytest
    from memory_lab.holdout import receipt

    rows = [dict(mode="tool", id=p.id, frames=[dict(called=False, injected=False)],
                 calls=1, toolRounds=1, ms=10, text="\x1b[33m" + p.expected) for p in probes()]
    summary = receipt("tool", rows)["summary"]["holdout"]
    assert summary["correct"] == 12 and summary["missed_call"] == 8
    with pytest.raises(ValueError):
        receipt("tool", rows[:-1])
    rows[0]["frames"][0]["injected"] = True
    with pytest.raises(ValueError):
        receipt("tool", rows)


def test_p1_suite_frozen_and_fresh():
    from memory_lab.holdout import followup, long_history, p1

    dataset = p1()
    assert [p.id for p in dataset] == [f"p1-{i:02}" for i in range(1, 9)]
    assert all(p.split == "p1" for p in dataset)
    prior = {p.question for p in probes()} | {p.question for p in long_history()} \
        | {p.question for p in followup()}
    assert prior.isdisjoint(p.question for p in dataset)
    assert sum(p.needs_recall for p in dataset) == 7
    assert sum(p.expected == "未知" for p in dataset) == 1
    digest = hashlib.sha256(json.dumps([asdict(p) for p in dataset], sort_keys=True).encode())
    assert digest.hexdigest() == \
        "6f487a7f2a4b886d1f59616cc590bb7054803db5cbf0629ee479f0eb78fb9a7f", \
        "P1 suite is frozen; use new IDs for new probes"


def test_receipt_p1_arm():
    import pytest

    from memory_lab.holdout import p1, receipt

    rows = [dict(mode="inject", id=p.id, frames=[dict(called=False, injected=p.needs_recall)],
                 calls=1, toolRounds=0, ms=10, text=p.expected) for p in p1()]
    summary = receipt("inject", rows, p1_split=True)["summary"]["p1"]
    assert summary["correct"] == 8
    with pytest.raises(ValueError):
        receipt("inject", rows, p1_split=True, long=True)
