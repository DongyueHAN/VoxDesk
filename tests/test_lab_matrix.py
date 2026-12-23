"""Cross-stage contracts for projections and experimental retrieval variants."""
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import unittest

from memory_lab.contracts import Session, Turn, Request, Case
from memory_lab.metrics import score
from memory_lab.engine import LabEngine
from memory_lab.matrix import PLANS
from memory_lab.runner import encode


NOW = datetime(2026,12,19,12,tzinfo=timezone(timedelta(hours=8)))
Q = Request("数据库",NOW)
SOURCE = Session("a", NOW-timedelta(days=1), (Turn("user","数据库索引 [[b]]"),))


class MatrixTests(unittest.TestCase):
    def test_archived_experiment_definitions(self):
        directory = Path(__file__).resolve().parents[1] / "memory_lab" / "results"
        lock = json.loads((directory / "plans-0001-0038.json").read_bytes())
        self.assertEqual(set(lock), {f"EXP-{n:04d}" for n in range(1,39)})
        for eid, expected in lock.items():
            with self.subTest(experiment=eid):
                config = encode(asdict(PLANS[eid])).encode()
                self.assertEqual(hashlib.sha256(config).hexdigest(), expected,
                                 "Register a new experiment instead of changing a published plan")

    def test_context_id_is_not_evidence_text(self):
        req = replace(Q, text="transaction", budget=40)
        t = "transaction committed"
        row = replace(SOURCE, turns=(Turn("assistant", "intro "*50), Turn("user", t)))
        probe = Case("test", "probe", (row,), req, frozenset({"a"}), evidence=(("a",t),))
        for n, expected in [(38, 0), (37, 1)]:
            with LabEngine(PLANS[f"EXP-{n:04d}"]) as engine:
                engine.ingest(row)
                result = engine.retrieve(req)
                self.assertEqual(score(probe,result)["context_complete"], 1)
                self.assertEqual(score(probe,result)["whole_turn_complete"], expected)
                self.assertIsNone(score(replace(probe,evidence=()),result)["whole_turn_complete"])

    def test_application_replay_preserves_message_offsets_and_injection_limit(self):
        from memory_lab.delivery import replay_delivery

        fact = "数据库计划改为周五，周三已取消。"
        rows = tuple(replace(SOURCE, id=str(i), turns=(
            Turn("user", "甲" * 2100), Turn("user", "乙" * 320 + fact),
        )) for i in range(4))
        replay = replay_delivery(rows, Q)
        self.assertIn(fact, replay["tool"])
        self.assertIn(fact, replay["inject"])
        self.assertEqual(len(replay["hits"]), 4)
        self.assertEqual(sum(h["injected"] for h in replay["hits"]), 2)
        for hit in replay["hits"]:
            msg = rows[int(hit["session"])].turns[hit["turn"]].text
            self.assertEqual(hit["turn"], 1)
            self.assertIn(fact, msg[hit["start"]:hit["end"]])
            self.assertIn(msg[hit["start"]:hit["end"]], replay["tool"])

    def test_crossed_window_plans_load_local_evidence_without_changing_rank(self):
        fact = "My otter adopted a red bicycle."
        row = replace(SOURCE, turns=(Turn("assistant", "intro " * 80),
                                     Turn("user", fact), Turn("assistant", "tail " * 80)))
        for n in (38, 39, 40, 41):
            with self.subTest(plan=n), LabEngine(PLANS[f"EXP-{n:04d}"]) as lab:
                lab.ingest(row)
                got = lab.retrieve(Request("What did the otter adopt?", NOW, budget=65))
                self.assertEqual(got.ranking.ids, ("a",))
                text = dict(got.context)["a"]
                self.assertEqual(fact in text, n in (40, 41))
                self.assertLessEqual(len(text), 65)
                self.assertIn(text, row.text)

    def test_chinese_combinations_trade_quota_without_leaking_other_roles(self):
        from memory_lab.matrix import SUITES

        combos = SUITES["zh-grid"]
        self.assertEqual(len(combos), 8)
        observed = set()
        for eid in combos:
            plan = PLANS[eid]
            strategy = plan.strategies
            observed.add((strategy["A3"], strategy["D5"]))
            with LabEngine(plan) as lab:
                for i in range(6):
                    lab.ingest(replace(SOURCE, id=str(i), persona="乙" if not i else "甲",
                                       turns=(Turn("user", "填" * 410 + "数据库计划调整到周一。"),)))
                for budget in (1, 4, 100, 1000):
                    got = lab.retrieve(replace(Q, budget=budget, persona="甲"))
                    self.assertNotIn("0", got.ranking.ids)
                    self.assertLessEqual(got.trace["context_chars"], budget)
                    if strategy["D5"].startswith("window") and budget >= 100:
                        self.assertIn("数据库计划调整到周一。", got.context[0][1])
        self.assertEqual(len(observed), 8)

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

    def test_paired_grid_definitions(self):
        directory = Path(__file__).resolve().parents[1] / "memory_lab" / "results"
        lock = json.loads((directory / "plans-0039-0049.json").read_bytes())
        self.assertEqual(set(lock), {f"EXP-{n:04d}" for n in range(39, 50)})
        for eid, expected in lock.items():
            self.assertEqual(hashlib.sha256(encode(asdict(PLANS[eid])).encode()).hexdigest(),
                             expected, eid)

    def test_long_chinese_stress_replays_without_private_sessions(self):
        from memory_lab.zh_stress import evaluate

        results = evaluate()
        self.assertTrue(all(row["forbidden"] == 0 for row in results.values()))
        self.assertEqual(results["2000/all/EXP-0042"]["n"], 24)
        self.assertEqual(results["2000/all/EXP-0044"]["facts"], 24)
        directory = Path(__file__).resolve().parents[1] / "memory_lab" / "results"
        self.assertEqual(results, json.loads((directory / "paired-20261221.json").read_bytes())
                         ["synthetic_zh"])
