from datetime import datetime, timedelta
from unittest import TestCase

from events import EventStore, TZ
from g1 import Host, Memory


class TaskTests(TestCase):
    def setUp(self):
        self.store = self.enterContext(EventStore(":memory:"))
        self.db = Memory(self.store, Host("u", "s", "c", executor=True))

    def execute(self, revision=1, call="install"):
        return self.db.record_receipt("银杏", revision, "execution", call_id=call,
                                      command="setup", request_id=f"exec-{revision}",
                                      outcome="success", output="安装成功")

    def test_exact_replay_and_independent_verification(self):
        act = self.execute()
        self.assertEqual(self.execute(), act)
        check = self.db.record_receipt("银杏", 1, "verification", outcome="failure",
                                       call_id="check", command="cast", output="超时",
                                       request_id="check")
        self.assertEqual(self.db.get_attempt("银杏")["execution"], "unknown")
        ids = {"execution": act, "verification": check}
        event = self.db.record_attempt("银杏", 1, ids, request_id="one")
        self.assertEqual(self.db.record_attempt("银杏", 1, ids, request_id="one"), event)
        result = self.db.get_attempt("银杏")
        self.assertEqual((result["execution"], result["verification"]), ("success", "failure"))
        self.assertEqual((result["call_event_id"], result["check_event_id"]), (act, check))
        self.assertEqual(result["receipts"]["verification"]["output"], "超时")
        self.assertEqual(result["receipts"]["execution"]["call_id"], "install")
        self.assertEqual(self.db.get_attempt("银杏", datetime.now(TZ) - timedelta(days=1))
                         ["receipts"], {})

    def test_retry_cannot_reuse_prior_receipts_or_omit_a_failure(self):
        act = self.execute()
        check = self.db.record_receipt("银杏", 1, "verification", outcome="failure",
                                       call_id="check", command="cast", output="超时",
                                       request_id="check")
        with self.assertRaises(ValueError):
            self.db.record_attempt("银杏", 1, {"execution": act}, request_id="hide")
        event = self.db.record_attempt("银杏", 1, {"execution": act, "verification": check},
                                       request_id="seal")
        with self.assertRaises(ValueError):
            self.execute(2, "install")
        second = self.execute(2, "retry")
        with self.assertRaises(ValueError):
            self.db.record_attempt("银杏", 2, {"execution": second, "verification": check},
                                   request_id="old", previous_event_id=event)
        self.db.record_attempt("银杏", 2, {"execution": second},
                               request_id="fresh", previous_event_id=event)
        current = self.db.get_attempt("银杏")
        self.assertEqual(current["verification"], "unknown")
        self.assertIsNone(current["check_event_id"])

    def test_untrusted_and_cross_namespace(self):
        actor = Memory(self.store, Host("u", "s", "c"))
        with self.assertRaises(PermissionError):
            actor.record_attempt("银杏", 1, {}, request_id="no")
        with self.assertRaises(PermissionError):
            actor.record_receipt("银杏", 1, "execution", outcome="success", output="yes",
                                 command="go", call_id="c", request_id="no")
        act = self.execute()
        self.db.record_attempt("银杏", 1, {"execution": act}, request_id="one")
        for namespace in (("u2", "s", "c"), ("u", "s2", "c"), ("u", "s", "c2")):
            other = Memory(self.store, Host(*namespace, executor=True))
            self.assertEqual(other.get_attempt("银杏")["receipts"], {})
            with self.assertRaises((ValueError, PermissionError)):
                other.record_attempt("银杏", 1, {"execution": act}, request_id="foreign")

    def test_plan_and_skipped_steps_are_distinct(self):
        plan = self.db.record_attempt("银杏", 1, {}, request_id="plan")
        status = self.db.get_attempt("银杏")
        self.assertEqual(status["event_id"], plan)
        self.assertEqual(status["execution"], "unknown")
        ids = {phase: self.db.record_receipt("银杏", 2, phase, outcome="not_run",
                                             output="等待设备", request_id=phase)
               for phase in ("execution", "verification")}
        self.db.record_attempt("银杏", 2, ids, request_id="skip", previous_event_id=plan)
        status = self.db.get_attempt("银杏")
        self.assertEqual((status["execution"], status["verification"]), ("not_run", "not_run"))
        self.assertIsNone(status["receipts"]["execution"]["call_id"])

    def test_invalid_receipts(self):
        for phase, outcome, call in (("execution", "success", None),
                                     ("execution", "not_run", "unexpected"),
                                     ("verification", "success", "prior"),
                                     ("plan", "success", "claimed")):
            with self.assertRaises(ValueError):
                self.db.record_receipt("银杏", 1, phase, outcome=outcome,
                                       call_id=call, command="cmd", output="声称通过",
                                       request_id="invalid")
        act = self.execute()
        with self.assertRaises(ValueError):
            self.db.record_receipt("银杏", 1, "verification", outcome="success",
                                   command="check", call_id="install", output="ok",
                                   request_id="duplicate")
        for ids in ({"execution": True}, {"verification": act},
                    {"execution": act, "verification": act}):
            with self.assertRaises(ValueError):
                self.db.record_attempt("银杏", 1, ids, request_id="bad")

    def test_pending_retry_shadows_previous_success_and_rebuild_preserves_history(self):
        start = datetime(2026, 1, 1, tzinfo=TZ)
        now = start
        self.db = Memory(self.store, self.db.host, clock=lambda: now)
        first = self.execute()
        check = self.db.record_receipt("银杏", 1, "verification", outcome="success",
                                       call_id="check", command="cast", output="画面同步",
                                       request_id="ok")
        event = self.db.record_attempt("银杏", 1, {"execution": first, "verification": check},
                                       request_id="one")
        old = self.db.get_attempt("银杏")
        self.assertEqual(old["verification"], "success")
        now += timedelta(seconds=1)
        retry = self.execute(2, "retry")
        self.assertEqual(self.db.get_attempt("银杏")["verification"], "unknown")
        now += timedelta(seconds=1)
        self.db.record_attempt("银杏", 2, {"execution": retry}, request_id="two",
                               previous_event_id=event)
        new = self.db.get_attempt("银杏")
        self.assertEqual(new["revision"], 2)
        self.assertEqual(new["verification"], "unknown")
        self.assertEqual(self.db.rebuild(), 5)
        self.assertEqual(self.db.get_attempt("银杏", start), old)
        self.assertEqual(self.db.get_attempt("银杏"), new)
        self.assertEqual(self.db.get_attempt("银杏", start + timedelta(seconds=1))["receipts"], {})
