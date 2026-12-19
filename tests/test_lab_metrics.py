"""Offline dataset fixtures and session-level retrieval scoring."""
from __future__ import annotations

import hashlib
import io
import json
import math
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from memory_lab.contracts import Case, Ranking, Request, Result, Turn
from memory_lab.datasets import SOURCES, Source, download, locomo, longmemeval
from memory_lab.metrics import score


class DatasetsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def fixture(self, rows):
        path = self.root / "test.json"
        path.write_text(json.dumps(rows), encoding="utf-8")
        return path

    def test_longmemeval_session_labels_stay_in_evaluator(self):
        row = {
            "question_id": "sample",
            "question_type": "temporal-reasoning",
            "question_date": "2023/05/30 (Tue) 21:40",
            "question": "When?",
            "answer": "secret",
            "haystack_dates": ["2023/05/30 (Tue) 23:41", "2023/05/30 (Tue) 02:21"],
            "haystack_sessions": [
                [{"role": "assistant", "content": "later"}],
                [{"role": "user", "content": "earlier", "has_answer": True}],
            ],
            "haystack_session_ids": ["answer_123", "other"],
            "answer_session_ids": ["answer_123"],
        }
        path = self.fixture([row, {**row, "question_id": "sample_abs"}])
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            list(longmemeval(path))
        case, abstain = longmemeval(path, verify_hash=False)
        self.assertEqual(case.request.now.isoformat(), "2023-05-30T21:40:00+08:00")
        self.assertEqual(case.request.text, "When?")
        self.assertEqual(case.history[0].at.hour, 23)
        self.assertEqual(case.history[0].turns, (Turn("assistant", "later"),))
        self.assertEqual(case.history[1].turns, (Turn("user", "earlier"),))
        self.assertEqual([s.id for s in case.history], ["s0", "s1"])
        self.assertEqual(case.gold, {"s0"})
        self.assertFalse(abstain.gold)
        self.assertIsNone(abstain.needs_recall)
        self.assertEqual(case.history, abstain.history)
        for changes in ({"haystack_dates": []}, {"answer_session_ids": ["missing"]}):
            with self.assertRaises(ValueError):
                list(longmemeval(self.fixture([{**row, **changes}]), verify_hash=False))

    def test_locomo_numeric_order_labels_dates_and_incomplete_evidence(self):
        chat = {
            "speaker_a": "Alice", "speaker_b": "Bob",
            "session_11_date_time": "12:04 pm on 12 January, 2023",
            "session_11": [{"speaker": "Bob", "dia_id": "D11:26", "text": "world"}],
            "session_2_date_time": "12:04 am on 12 January, 2023",
            "session_2": [{"speaker": "Alice", "dia_id": "D2:5", "text": "hello"}],
        }
        qa = {"category": 1, "question": "what?", "evidence": ["D2:05; D:11:26"]}
        rows = [qa, {**qa, "category": 5}, {**qa, "evidence": []},
                {**qa, "evidence": ["D2:5", "D11:99"]}]
        path = self.fixture([{"sample_id": "abc", "conversation": chat, "qa": rows}])
        with self.assertWarnsRegex(UserWarning, "skipped 2"):
            case, adversarial = locomo(path, verify_hash=False)
        self.assertEqual(case.request.now.isoformat(), "2023-01-12T12:04:00+08:00")
        self.assertEqual(case.history[0].at.hour, 0)
        self.assertEqual(case.history[1].turns, (Turn("assistant", "Bob: world"),))
        self.assertEqual(case.gold, {"s0", "s1"})
        self.assertFalse(adversarial.gold)

    def test_download_verifies_before_publication_and_rechecks_cache(self):
        source = Source("https://example.org/test.json", hashlib.sha256(b"ok").hexdigest())
        with patch.dict(SOURCES, {"fake": source}), patch("memory_lab.datasets.urlopen") as get:
            get.return_value = io.BytesIO(b"bad")
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                download("fake", self.root)
            self.assertEqual(list(self.root.iterdir()), [])
            get.return_value = io.BytesIO(b"ok")
            path = download("fake", self.root)
            self.assertEqual(path.read_bytes(), b"ok")
            self.assertEqual(path, download("fake", self.root))
            path.write_bytes(b"stale")
            with self.assertRaises(ValueError):
                download("fake", self.root)
            self.assertEqual(get.call_count, 2)


class MetricsTest(unittest.TestCase):
    def evaluate(self, ids, *, gold="ab", wanted=True, actual=True, context=()):
        request = Request("?", datetime.fromisoformat("2023-01-12T12:00:00+08:00"), k=3)
        case = Case("q", "test", (), request, frozenset(gold), wanted, frozenset("x"))
        return score(case, Result(Ranking(tuple(ids)), actual, context, {}))

    def test_ranking_budget_context_and_forbidden(self):
        m = self.evaluate("xab", context=(("a", "hello"), ("b", " ")))
        self.assertEqual(m["recall"], 1)
        self.assertEqual(m["precision"], 2 / 3)
        self.assertEqual(m["complete"], 1)
        self.assertEqual(m["mrr"], .5)
        second = 1 / math.log2(3)
        self.assertAlmostEqual(m["ndcg"], (second + .5) / (1 + second))
        self.assertEqual(m["context_recall"], .5)
        self.assertEqual(m["context_complete"], 0)
        self.assertEqual(m["ranked_forbidden"], 1)
        self.assertEqual(m["forbidden"], 0)
        self.assertEqual(m["trigger_tp"], 1)

    def test_duplicates_dont_earn_credit_and_top_k_applies(self):
        m = self.evaluate("aaab")
        self.assertEqual(m["recall"], .5)
        self.assertEqual(m["precision"], 1 / 3)
        self.assertEqual(m["complete"], 0)
        self.assertAlmostEqual(m["ndcg"], 1 / (1 + 1 / math.log2(3)))

    def test_empty_retrieval_is_failure_only_on_positive_probes(self):
        m = self.evaluate("", actual=False)
        self.assertEqual(m["empty"], 1)
        self.assertEqual(m["trigger_fn"], 1)
        negative = self.evaluate("", gold="", wanted=None, actual=False)
        for key in ("recall", "precision", "complete", "ndcg", "mrr", "context_recall"):
            self.assertEqual(m[key], 0)
            self.assertIsNone(negative[key])
        self.assertIsNone(negative["trigger_correct"])
        self.assertIsNone(negative["trigger_tn"])
        fp = self.evaluate("x", gold="", wanted=False, context=(("x", "wrong"),))
        self.assertEqual(fp["forbidden"], 1)
        self.assertEqual(fp["trigger_fp"], 1)
        self.assertEqual(fp["trigger_correct"], 0)
        tn = self.evaluate("", gold="", wanted=False, actual=False)
        self.assertEqual(tn["trigger_tn"], 1)
        self.assertEqual(tn["trigger_correct"], 1)


if __name__ == "__main__":
    unittest.main()
