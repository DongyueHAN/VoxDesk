"""Candidate and source identity across real plugin boundaries, including truncation."""
from dataclasses import replace
from datetime import datetime, timezone
from unittest import TestCase
from unittest.mock import Mock

from memory_lab.contracts import Ranking, Request, Session, Turn
from memory_lab.plugins import assemble, default_registry
from memory_lab.provenance import Record, Source, make_session

NOW = datetime(2026, 12, 21, tzinfo=timezone.utc)


class CandidatePipelineTests(TestCase):
    def test_hybrid_reverse_and_truncate_preserve_exact_origins(self):
        registry = default_registry()
        docs = [make_session(Source("manual", "document", str(i)),
                             [Record("p", "paragraph", f"apple {i}", locator="page 1")], NOW)
                for i in range(4)]
        req = Request("apple", NOW, candidate_k=3, rerank_k=2, context_k=1, context_budget=5)
        embed = Mock(return_value=[[1., 0.], [1., 0.], [4., 3.], [3., 4.], [0., 1.]])

        def reverse(ranking, rows, query):
            self.assertEqual(tuple(r.id for r in rows), tuple(d.id for d in docs[:0:-1]))
            self.assertEqual(tuple(c.sid for c in ranking.candidates), ranking.ids)
            # A reranker that returns only IDs cannot discard the D3 score history.
            return Ranking(ranking.ids[::-1])

        fair = registry.select({})[1]["D5"].function

        def inspect(rows, ranking, request):
            self.assertEqual(rows, (docs[1],))
            self.assertEqual(ranking.ids, (docs[1].id,))
            self.assertEqual(tuple(c.sid for c in ranking.candidates), ranking.ids)
            self.assertEqual(set(ranking.details["routes"]), set(ranking.ids))
            return fair(rows, ranking, request)

        registry.register("D4", "reverse", reverse)
        registry.register("D5", "inspect", inspect)
        config = dict(A1="documents", B3="mixed", D3="hybrid", D4="reverse", D5="inspect")
        with assemble(config, registry=registry, embed=embed) as lab:
            for row in docs:
                lab.ingest(row)
            result = lab.retrieve(req)
            self.assertEqual(result.trace["counts"], dict(candidates=3, reranked=2, contexts=1, chars=5))
            self.assertEqual(result.context, ((docs[1].id, "apple"),))
            self.assertEqual(result.ranking.ids, (docs[1].id, docs[2].id))
            for rank, candidate in enumerate(result.ranking.candidates, 1):
                self.assertEqual(candidate, replace(result.recalled[-rank], rerank_rank=rank))
            top = result.ranking.candidates[0]
            for candidate, doc in zip(result.recalled, docs[:0:-1], strict=True):
                span, = candidate.original_spans
                self.assertEqual(span.source, doc.origin)
                self.assertEqual(lab.resolve(span, req), doc.text)
            self.assertEqual(top.recall_rank, 3)
            scores = {s.route: s for s in top.routes}
            self.assertEqual(set(scores), {"lexical", "dense", "rrf"})
            self.assertTrue(all(s.rank == 3 for s in scores.values()))
            self.assertAlmostEqual(scores["dense"].score, .6)
            self.assertAlmostEqual(scores["rrf"].score, 2/63)
            self.assertLess(scores["lexical"].score, 0)
            evidence, = result.evidence
            self.assertEqual((evidence.chunk_id, evidence.source), (top.id, docs[1].origin))
            self.assertEqual((evidence.start, evidence.end), (0, 5))
            self.assertEqual(lab.resolve(evidence, req), "apple")
        embed.assert_called_once()

    def test_summary_never_claims_original_spans(self):
        with assemble({"B2": "summary_tree"}, summarize=lambda _: "apple") as lab:
            lab.ingest(Session("a", NOW, (Turn("user", "apple"),)))
            result = lab.retrieve(Request("apple", NOW))
            self.assertEqual(result.recalled[0].original_spans, ())
            self.assertEqual(result.evidence, ())

    def test_repeated_text_must_have_an_exact_span(self):
        item = Session("a", NOW, (Turn("user", "apple pie"), Turn("user", "apple")))
        req = Request("apple", NOW, context_budget=5)
        registry = default_registry()
        registry.register("D5", "ambiguous", lambda *_: (("a", "apple"),))
        with assemble({"D5": "ambiguous"}, registry=registry) as lab:
            lab.ingest(item)
            with self.assertRaisesRegex(ValueError, "explicit offsets"):
                lab.retrieve(req)
        with assemble({"D5": "window"}) as lab:
            lab.ingest(item)
            evidence, = lab.retrieve(req).evidence
            self.assertEqual(evidence.record_id, "turn:1")
            self.assertEqual(evidence.projected_start, 10)
            self.assertEqual(lab.resolve(evidence, req), "apple")

    def test_invalid_route_data_rejected_before_reranking(self):
        for bad in (None, {"dense": None}, {"dense": {"rank": 1}},
                    {"dense": {"rank": 0, "score": 1}},
                    {"dense": {"rank": 1, "score": float("nan")}}):
            registry = default_registry()
            registry.register("D3", "broken", lambda *_: Ranking(("a",), {"routes": {"a": bad}}))
            order = Mock()
            registry.register("D4", "spy", order)
            with self.subTest(bad=bad), assemble({"D3": "broken", "D4": "spy"}, registry=registry) as lab:
                lab.ingest(Session("a", NOW, (Turn("user", "apple"),)))
                with self.assertRaisesRegex(ValueError, "D3"):
                    lab.retrieve(Request("apple", NOW))
                order.assert_not_called()
