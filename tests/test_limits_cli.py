"""Stage limits must agree in CLI, worker trace, scores and text-free receipts."""
from contextlib import redirect_stdout
from datetime import datetime, timezone
from io import StringIO
import json
from pathlib import Path
import tempfile
from unittest import TestCase
from unittest.mock import patch

from memory_lab.__main__ import main
from memory_lab.archive import archive
from memory_lab.contracts import Case, Limits, Request, Session, Turn
from memory_lab.engine import LabEngine
from memory_lab.matrix import PLANS
from memory_lab.metrics import score
from memory_lab.runner import run, validate_delivery


class LimitRuns(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        fake = patch("memory_lab.runner.git", return_value="")
        fake.start()
        self.addCleanup(fake.stop)

    def bench(self, ids, **options):
        with redirect_stdout(StringIO()):
            path, _ = run(dataset="zh", experiments=ids, data=self.root, output=self.root,
                          limit=1, **options)
        return path

    def test_parallel_cli_and_receipt(self):
        args = ["lab", "--compose", "D4=score", "--jobs", "2", "--limit", "2",
                "--candidate-k", "3", "--rerank-k", "2", "--context-k", "1",
                "--context-budget", "4", "--output", str(self.root)]
        with patch("sys.argv", args), redirect_stdout(StringIO()):
            main()
        path, = self.root.iterdir()
        limits = dict(candidate_k=3, rerank_k=2, context_k=1, context_budget=4)
        cfg = json.loads((path / "manifest.json").read_bytes())["config"]
        self.assertEqual(cfg["limits"], limits)
        self.assertEqual((cfg["k"], cfg["budget"]), (2, 4))
        first, second = map(json.loads, (path / "cases.jsonl").read_bytes().splitlines())
        self.assertEqual(first["trace"]["counts"], dict(candidates=3, reranked=2, contexts=1, chars=4))
        self.assertEqual(first["context_lengths"], [4])
        self.assertEqual(second["trace"]["limits"], limits)
        self.assertEqual(archive(path, self.root / "archive")["limits"], limits)
        first["trace"]["counts"]["chars"] = 500
        with self.assertRaises(ValueError):
            validate_delivery(first, limits)

    def test_legacy_preserves_shape_and_rejects_new_limits(self):
        for ids in (["EXP-0004"], ["EXP-0004", "EXP-0083"]):
            with self.assertRaises(ValueError):
                self.bench(ids, context_budget=20)
        self.assertFalse(list(self.root.iterdir()))
        path = self.bench(["EXP-0004"])
        self.assertNotIn("limits", json.loads((path / "manifest.json").read_bytes())["config"])
        self.assertNotIn("limits", archive(path, self.root / "archive"))

    def test_incompatible_limits_rejected_before_output(self):
        for options in [dict(candidate_k=1, rerank_k=2), dict(context_k=6),
                        dict(candidate_k=0), dict(context_budget=-1)]:
            with self.subTest(options=options), self.assertRaises(ValueError):
                self.bench(["EXP-0083"], **options)
        self.assertFalse(list(self.root.iterdir()))

    def test_defaults_and_invalid_types(self):
        self.assertEqual(Limits.resolve(5, 100), Limits(5, 5, 5, 100))
        self.assertEqual(Limits.resolve(5, 100, candidate_k=9), Limits(9, 5, 5, 100))
        self.assertEqual(Limits.resolve(5, 100, rerank_k=2), Limits(5, 2, 2, 100))
        self.assertEqual(Limits.resolve(5, 100, context_k=2), Limits(5, 5, 2, 100))
        for key in ("k", "budget", "candidate_k", "rerank_k", "context_k", "context_budget"):
            for invalid in (True, 1.5, "3"):
                with self.subTest(key=key, invalid=invalid), self.assertRaises(ValueError):
                    Limits.resolve(**({"k": 5, "budget": 100} | {key: invalid}))

    def test_direct_legacy_request_rejects_explicit_limits(self):
        with LabEngine(PLANS["EXP-0004"]) as engine:
            for key in ("candidate_k", "rerank_k", "context_k", "context_budget"):
                request = Request("test", datetime.now(timezone.utc), **{key: 1})
                with self.subTest(key=key), self.assertRaisesRegex(ValueError, "stage limits"):
                    engine.retrieve(request)

    def test_direct_scoring_uses_rerank_limit(self):
        now = datetime.now(timezone.utc)
        request = Request("apple", now, k=1, candidate_k=3, rerank_k=2, context_k=1)
        rows = tuple(Session(i, now, (Turn("user", "apple"),)) for i in "abc")
        case = Case("demo", "test", rows, request, frozenset("bc"))
        with LabEngine(PLANS["EXP-0083"]) as engine:
            for row in rows:
                engine.ingest(row)
            result = engine.retrieve(request)
        scores = score(case, result)
        self.assertEqual(scores["recall"], 1)
        self.assertEqual(scores["ndcg"], 1)
        self.assertEqual(scores["context_recall"], 0.5)

    def test_skip_still_reports_limits(self):
        path = self.bench([], compose={"D1": "off"}, candidate_k=2)
        trace = json.loads((path / "cases.jsonl").read_bytes())["trace"]
        self.assertEqual(trace["limits"], dict(candidate_k=2, rerank_k=2, context_k=2, context_budget=2000))
        self.assertEqual(trace["counts"], dict(candidates=0, reranked=0, contexts=0, chars=0))
