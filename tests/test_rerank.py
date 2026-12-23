"""D4 can score a frozen D3 result without knowledge of the retrieval algorithm."""
from dataclasses import replace
from datetime import datetime, timezone
from unittest import TestCase
from unittest.mock import Mock

from memory_lab.contracts import Ranking, Request, Session, Turn
from memory_lab.plugin_search import Query
from memory_lab.plugins import assemble, default_registry
from memory_lab.rerank import compare_rerank, cross_encoder, install

NOW = datetime(2026, 12, 22, tzinfo=timezone.utc)
ROWS = (Session("a", NOW, (Turn("user", "旧地址"),)),
        Session("b", NOW, (Turn("user", "地址更正"),)))
RANKING = Ranking(("b", "a"), {"terms": ["地址"]})
QUERY = Query("地址")


class RerankTests(TestCase):
    def test_only_fixed_candidates_reach_model_and_reversed_order_reaches_delivery(self):
        registry = default_registry()
        if "cross_encoder" not in registry.catalog()["D4"]:
            install(registry)
        with self.assertRaisesRegex(ValueError, "reranker"):
            assemble({"D4": "cross_encoder"}, registry=registry)
        recall = Mock(return_value=RANKING)
        registry.register("D3", "fixed", recall)
        model = Mock(return_value=[-3, 1])
        with assemble({"D3": "fixed", "D4": "cross_encoder"}, registry=registry,
                      reranker=model) as lab:
            for row in (*ROWS, replace(ROWS[0], id="other"), replace(ROWS[0], id="private", scope="x")):
                lab.ingest(row)
            result = lab.retrieve(Request("地址", NOW, candidate_k=2, rerank_k=1))
        recall.assert_called_once()
        model.assert_called_once_with("地址", ("地址更正", "旧地址"))
        self.assertEqual(result.context, (("a", "旧地址"),))
        self.assertEqual(result.ranking.candidates[0].recall_rank, 2)
        self.assertEqual(result.ranking.candidates[0].rerank_rank, 1)
        self.assertEqual(result.ranking.details["terms"], ["地址"])
        self.assertEqual(result.ranking.details["rerank"]["scores"], {"b": -3., "a": 1.})

    def test_regression_and_cost_are_reported_without_second_recall(self):
        model = Mock(return_value=iter([0.1, 0.2]))
        report = compare_rerank(RANKING, ROWS, QUERY, model, relevant={"b"}, k=1,
                                evidence=(("b", "地址更正"),))
        model.assert_called_once_with("地址", ("地址更正", "旧地址"))
        self.assertEqual(report["score"]["recall"], 1)
        self.assertEqual(report["cross_encoder"]["recall"], 0)
        self.assertIn("mrr", report["regressions"])
        self.assertIn("evidence_recall", report["regressions"])
        self.assertEqual(report["cost"]["pairs"], 2)
        self.assertGreaterEqual(report["cost"]["elapsed_ms"], 0)
        self.assertNotIn("rerank", RANKING.details)

    def test_ties_preserve_d3_order_and_empty_input_skips_model(self):
        model = Mock(return_value=[1, 1])
        self.assertEqual(cross_encoder(Ranking(()), (), QUERY, reranker=model).ids, ())
        model.assert_not_called()
        self.assertEqual(cross_encoder(RANKING, ROWS, QUERY, reranker=model).ids, RANKING.ids)

    def test_rejects_bad_scores_or_mismatched_rows(self):
        for values in ([1], [1, 2, 3], [0, float("nan")], [float("inf"), 1], [True, 0], [None, 0]):
            with self.subTest(values=values), self.assertRaisesRegex(ValueError, "finite"):
                cross_encoder(RANKING, ROWS, QUERY, reranker=Mock(return_value=values))
        model = Mock()
        with self.assertRaisesRegex(ValueError, "candidate"):
            cross_encoder(RANKING, ROWS[:1], QUERY, reranker=model)
        model.assert_not_called()
