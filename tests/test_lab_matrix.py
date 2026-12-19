"""Cross-stage contracts for projections and experimental retrieval variants."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import unittest

from memory_lab.contracts import Session, Turn, Request
from memory_lab.engine import LabEngine
from memory_lab.matrix import PLANS


NOW = datetime(2026,12,19,12,tzinfo=timezone(timedelta(hours=8)))
Q = Request("数据库",NOW)
SOURCE = Session("a", NOW-timedelta(days=1), (Turn("user","数据库索引 [[b]]"),))


class MatrixTests(unittest.TestCase):
    def test_ready_plans_round_trip(self):
        for plan in PLANS.values():
            if plan.status == "ready":
                with self.subTest(plan=plan.id), LabEngine(plan) as engine:
                    engine.ingest(replace(SOURCE,pinned=True))
                    result = engine.retrieve(replace(Q,text="我的数据库"))
                    self.assertFalse(set(result.ranking.ids)-{"a"})
                    engine.forget("a")
                    self.assertFalse(engine.retrieve(Q).ranking.ids)

    def test_private_data_never_reaches_summarizer(self):
        for n in [27,29,30]:
            seen = []
            def summarize(s):
                seen.append(s.id)
                return "数据库摘要"
            with LabEngine(PLANS[f"EXP-{n:04d}"],summarize=summarize) as engine:
                for row in [SOURCE, replace(SOURCE,id="b"),replace(SOURCE,id="c",allowed=False),
                            replace(SOURCE,id="d",scope="elsewhere")]:
                    engine.ingest(row)
                result = engine.retrieve(Q)
                self.assertEqual(seen,["a","b"])
                if n==29:
                    self.assertIn("索引",result.context[0][1])
                if n==30:
                    self.assertEqual(result.trace["skill_candidate_sources"],[["a","b"]])
                engine.forget("a")
                self.assertEqual(engine.retrieve(Q).ranking.ids, ("b",))

    def test_expansion_does_not_escape_scope_or_time(self):
        for n in [26,34]:
            for fields,expected in [({},("a","b")),({"scope":"x"},("a",)),
                                    ({"allowed":False},("a",)),({"at":NOW},("a",))]:
                with self.subTest(plan=n,fields=fields), LabEngine(PLANS[f"EXP-{n:04d}"]) as engine:
                    engine.ingest(SOURCE)
                    engine.ingest(replace(SOURCE,id="b",turns=(Turn("user","练习"),),**fields))
                    self.assertEqual(engine.retrieve(replace(Q,text="昨天数据库")).ranking.ids,expected)

    def test_evidence_first(self):
        with LabEngine(PLANS["EXP-0028"]) as engine:
            engine.ingest(replace(SOURCE,pinned=True,source="document",key="课程"))
            engine.ingest(replace(SOURCE,id="b",key="课程",at=NOW))
            self.assertEqual(engine.retrieve(Q).ranking.ids, ("a",))
