from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from memory_lab.contracts import Ranking, Request, Session, Turn
from memory_lab.engine import LabEngine
from memory_lab.matrix import AXES, PLANS

NOW = datetime(2026, 12, 19, tzinfo=timezone.utc)
ASK = Request("我的计划", NOW, scope="lab", persona="A")


def session(sid, **changes):
    return replace(Session(sid, NOW, (Turn("user", "a"*200), Turn("assistant", "b"))), **changes)


def open_engine(n, **kwargs):
    def all_ids(rows, req, cfg):
        return Ranking(tuple(s.id for s in rows[:req.k]))
    kwargs.setdefault("ranker", all_ids)
    return LabEngine(PLANS[f"EXP-{n:04d}"], **kwargs)


class ContractTests(unittest.TestCase):
    def test_matrix(self):
        seen = set()
        for axis, (_, deps, _) in AXES.items():
            self.assertLessEqual(set(deps.split()), seen)
            seen.add(axis)
        self.assertEqual(len(seen), 18)
        for eid, plan in PLANS.items():
            self.assertEqual(set(plan.strategies), seen)
            if plan.parent:
                self.assertLess(plan.parent, eid)
                self.assertNotEqual(PLANS[plan.parent].strategies, plan.strategies)
            if plan.status != "ready":
                with self.assertRaises(ValueError):
                    open_engine(int(eid[-4:]))

    def test_namespace_guard_before_rank(self):
        for exp, expected in [(11, ("shared",)), (12, ("shared", "a"))]:
            with open_engine(exp) as engine:
                engine.ingest(session("shared"))
                engine.ingest(session("a", persona="A", scope="lab"))
                engine.ingest(session("private", persona="B"))
                engine.ingest(session("other", scope="other"))
                engine.ingest(session("future", at=NOW+timedelta(hours=1)))
                self.assertEqual(engine.retrieve(ASK).ranking.ids, expected)

    def test_expired_replacement_does_not_revive_old_fact(self):
        old = NOW-timedelta(days=3)
        with open_engine(11) as engine:
            engine.ingest(session("new", key="TTS", at=NOW-timedelta(days=2), expires=NOW))
            engine.ingest(session("old", key="TTS", at=old))
            self.assertFalse(engine.retrieve(ASK).ranking.ids)
            self.assertEqual(engine.retrieve(replace(ASK, as_of=old)).ranking.ids, ("old",))
            with self.assertRaises(ValueError):
                engine.retrieve(replace(ASK, as_of=NOW+timedelta(days=1)))

    def test_sqlite_reopen_forget_and_latest(self):
        with tempfile.TemporaryDirectory() as d:
            file = Path(d)/"test.db"
            with open_engine(7, path=file) as engine:
                engine.ingest(session("a"))
                with self.assertRaises(ValueError):
                    engine.ingest(session("a"))
            with open_engine(7, path=file) as engine:
                self.assertEqual(engine.store.all(), (session("a"),))
                engine.forget("a")
            with open_engine(7, path=file) as engine:
                self.assertEqual(engine.retrieve(ASK).context, ())

    def test_skip_has_no_read(self):
        store = Mock()
        with open_engine(16, store=store) as engine:
            self.assertFalse(engine.retrieve(ASK).triggered)
        store.all.assert_not_called()

    def test_host_and_skill_switch(self):
        for n, expected in [(18,False),(19,True),(21,False),(22,True)]:
            decider = Mock(return_value=None)
            with open_engine(n, decide=decider) as engine:
                self.assertFalse(engine.retrieve(replace(ASK, text="你好")).triggered)
                self.assertEqual(bool(decider.call_args.args[1]), expected)
        decide = Mock(return_value="关键词")
        with open_engine(20, decide=decide) as engine:
            self.assertTrue(engine.retrieve(ASK).triggered)
            decide.assert_not_called()
            self.assertTrue(engine.retrieve(replace(ASK, text="你好")).triggered)
            decide.assert_called_once()

    def test_projections_and_no_stale_context(self):
        for exp, expected in [(8, ("a","b")), (9, ("b",)), (13, ("b",)), (25, ("a","b"))]:
            with open_engine(exp) as engine:
                for sid in "ab":
                    engine.ingest(session(sid, pinned=sid=="b", key=sid if exp==25 else ""))
                result = engine.retrieve(ASK)
                self.assertEqual(result.ranking.ids,expected)
                if exp==8:
                    self.assertNotIn("b", result.context[0][1])
                if exp==25:
                    self.assertTrue(result.context[0][1].startswith("a "))
                engine.forget("b")
                self.assertNotIn("b", engine.retrieve(ASK).ranking.ids)

    def test_budget_and_layering(self):
        for exp, lengths in [(6,[190]),(14,[160,30]),(15,[110,80])]:
            with open_engine(exp) as engine:
                for sid in "ab":
                    engine.ingest(session(sid))
                result = engine.retrieve(replace(ASK,budget=190))
                self.assertEqual([len(t) for _,t in result.context], lengths)

    def test_invalid_rank_rejected(self):
        with open_engine(1, ranker=lambda *_: Ranking(("private",))) as engine:
            with self.assertRaises(ValueError):
                engine.retrieve(ASK)
