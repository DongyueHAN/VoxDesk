"""D2 transforms are retrieval hints, never new facts or access grants."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from unittest import TestCase

from memory_lab.contracts import Ranking, Request, Session, Turn
from memory_lab.plugins import assemble, default_registry

NOW = datetime(2026, 12, 22, 12, tzinfo=timezone.utc)
Q = Request("昨天它没批准", NOW, scope="team", k=1)
ROW = Session("a", NOW - timedelta(days=1), (Turn("user", "星河"),), scope="team")
PROVIDERS = dict(aliases=lambda r: {"小星": "星河"}, references=lambda r: {"它": "小星"})


class QueryTransformTests(TestCase):
    def test_single_query_modes(self):
        for mode, expected in (("raw", "昨天小星没有"), ("time", "小星没有"),
                               ("aliases", "星河没有"), ("reference", "小星没有")):
            text = "昨天它没有" if mode == "reference" else "昨天小星没有"
            with self.subTest(mode=mode), assemble({"D2": mode}, **PROVIDERS) as lab:
                trace = lab.retrieve(replace(Q, text=text)).trace
                self.assertEqual(trace["query"]["subqueries"], [expected])
                self.assertEqual(trace["executed"].count("D3"), 1)

    def test_tool_keyword_cannot_remove_negation_date_or_expand_access(self):
        with assemble({"D1": "tool", "D2": "multi"}, decide=lambda *_: "星河",
                      **PROVIDERS) as lab:
            for row in (ROW, replace(ROW, id="old", at=NOW-timedelta(days=2)),
                        replace(ROW, id="private", scope="other"),
                        replace(ROW, id="future", at=NOW+timedelta(days=1))):
                lab.ingest(row)
            result = lab.retrieve(Q)
            self.assertEqual(result.context, (("a", "星河"),))
            self.assertEqual(lab.resolve(result.evidence[0], Q), "星河")
        trace = result.trace
        self.assertEqual(trace["eligible"], 1)
        query = trace["query"]
        self.assertEqual((query["original"], query["trigger"]), (Q.text, "星河"))
        self.assertEqual(query["since"], "2026-12-21")
        self.assertEqual(query["until"], query["since"])
        self.assertEqual(query["subqueries"], ["它没批准", "小星没批准", "星河没批准"])
        self.assertEqual(query["hits"], [(), (), ("a",)])
        self.assertEqual({r.route for r in result.recalled[0].routes}, {"q2/lexical", "query_rrf"})
        for axis, n in (("D2", 1), ("B3", 1), ("D3", 3), ("D4", 1), ("D5", 1)):
            self.assertEqual(trace["executed"].count(axis), n)

    def test_consensus_before_budget_and_invalid_subquery_rejected_before_fusion(self):
        for last in ("b", "hidden"):
            registry = default_registry()
            hits = iter(("a", "b", last))
            registry.register("D3", "fixed", lambda *_: Ranking((next(hits),)))
            with assemble({"D2": "multi", "D3": "fixed"}, registry=registry, **PROVIDERS) as lab:
                lab.ingest(ROW)
                lab.ingest(replace(ROW, id="b", turns=(Turn("user", "其他"),)))
                if last == "hidden":
                    with self.assertRaisesRegex(ValueError, "D3"):
                        lab.retrieve(Q)
                else:
                    self.assertEqual(lab.retrieve(Q).ranking.ids, ("b",))

    def test_substitutions_cannot_erase_constraints(self):
        for invalid in ({"没": "已"}, {"它": "不"}, {"昨天": "今天"}, {"它": ""}, None):
            with assemble({"D2": "reference"}, references=lambda _: invalid) as lab:
                with self.assertRaises(ValueError):
                    lab.retrieve(Q)

    def test_skip_and_identity(self):
        with assemble({"D1": "off", "D2": "multi"}, **PROVIDERS) as lab:
            self.assertEqual(lab.retrieve(Q).trace["query"]["subqueries"], [])
        with assemble({"D2": "multi"}, **PROVIDERS) as lab:
            self.assertEqual(lab.retrieve(replace(Q, text="昨天")).trace["executed"].count("D3"), 1)
