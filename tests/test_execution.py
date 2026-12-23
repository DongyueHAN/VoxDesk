from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from memory_lab.contracts import Request
from memory_lab.execution import Answer, ExecutionMemory, Outcome, Receipt

NOW = datetime(2026, 12, 22, tzinfo=timezone.utc)
LATER = NOW + timedelta(hours=1)
REQ = Request("银杏的投屏验证过了吗？", LATER, scope="desk", persona="work")
ACT = Receipt("run", "install", "已安装", Outcome.SUCCESS)
FAIL = Receipt("check", "cast", "连接超时", Outcome.FAILURE)
PASS = replace(FAIL, output="画面同步", outcome=Outcome.SUCCESS)
SKIP = Receipt(None, None, "等待设备", Outcome.NOT_RUN)


class ExecutionTests(TestCase):
    def setUp(self):
        self.memory = self.enterContext(ExecutionMemory())

    def write(self, version="1", at=NOW, **kwargs):
        self.memory.put("银杏", version, at, "模型说已通过，准备投屏", scope="desk",
                        persona="work", **kwargs)

    def test_plan_is_not_an_attempt_and_no_receipt_is_not_a_skip(self):
        self.write()
        answer = self.memory.answer("银杏", REQ)
        self.assertEqual(answer.text, "仅有计划，执行情况未知，验证情况未知。")
        self.assertEqual(len(answer.evidence), 1)
        self.write("2", LATER, execution=SKIP)
        self.assertEqual(self.memory.answer("银杏", REQ).text, "尚未执行，验证情况未知。")

    def test_failed_verification_has_its_own_traceable_tool_chain(self):
        self.write(execution=ACT, verification=FAIL)
        answer = self.memory.answer("银杏", REQ)
        self.assertEqual(answer.text, "执行成功，已测试，验证失败。")
        evidence = {ev.record_id: ev for ev in answer.evidence}
        result = evidence["verification"]
        call = evidence[result.parent_id]
        self.assertEqual((call.parent_id, call.locator, result.locator), ("plan", "check", "check"))
        self.assertEqual(self.memory.resolve(call, REQ), "cast")
        self.assertEqual(self.memory.resolve(result, REQ), "连接超时")
        with self.assertRaises(ValueError):
            self.memory.resolve(replace(result, locator="run"), REQ)
        with self.assertRaises(ValueError):
            self.memory.resolve(replace(result, parent_id="execution.call"), REQ)

    def test_correction_and_retry_never_inherit_old_success(self):
        self.write(execution=ACT, verification=PASS)
        old = self.memory.answer("银杏", REQ)
        self.assertEqual(old.text, "执行成功，验证通过。")
        self.write("2", LATER, execution=ACT, verification=SKIP)
        current = self.memory.answer("银杏", REQ)
        self.assertEqual(current.text, "执行成功，未测试。")
        self.assertEqual({e.source.version for e in current.evidence}, {"2"})
        with self.assertRaises(ValueError):
            self.memory.resolve(old.evidence[-1], REQ)
        self.assertEqual(self.memory.answer("银杏", replace(REQ, as_of=NOW)), old)

    def test_execution_failure_and_unknown_check(self):
        self.write(execution=replace(ACT, outcome=Outcome.FAILURE, output="出错"))
        self.assertEqual(self.memory.answer("银杏", REQ).text, "执行失败，验证情况未知。")
        self.write("2", LATER, execution=ACT)
        self.assertEqual(self.memory.answer("银杏", REQ).text, "执行成功，验证情况未知。")

    def test_visibility_and_no_partial_answer_under_budget(self):
        self.write(execution=ACT, verification=PASS)
        before = self.memory.answer("银杏", REQ)
        for change in (dict(scope="home"), dict(persona="guest"),
                       dict(as_of=NOW - timedelta(seconds=1))):
            req = replace(REQ, **change)
            self.assertEqual(self.memory.answer("银杏", req), Answer())
            with self.assertRaises(ValueError):
                self.memory.resolve(before.evidence[-1], req)
        self.assertEqual(self.memory.answer("银杏", replace(REQ, budget=2)), Answer())
        self.assertEqual(self.memory.answer("其他", REQ), Answer())
        self.write("2", NOW + timedelta(minutes=5), execution=ACT, verification=FAIL, expires=LATER)
        self.assertEqual(self.memory.answer("银杏", REQ), Answer())

    def test_reject_unbacked_pass_and_invalid_receipts(self):
        with self.assertRaises(ValueError):
            self.write(verification=PASS)
        with self.assertRaises(ValueError):
            self.write(execution=SKIP, verification=PASS)
        with self.assertRaises(ValueError):
            self.write(execution=ACT, verification=ACT)
        with self.assertRaises(ValueError):
            self.write(execution="模型报告验证通过")
        for fields in (dict(call_id=""), dict(command=None), dict(outcome="success"),
                       dict(output=""), dict(outcome=Outcome.NOT_RUN)):
            with self.assertRaises(ValueError):
                replace(ACT, **fields)

    def test_local_file_operation_reopens_with_separate_verification(self):
        with TemporaryDirectory() as directory:
            file = Path(directory) / "item.txt"
            db = Path(directory) / "execution.db"
            written = file.write_bytes(b"abc")
            observed = file.read_bytes()
            with ExecutionMemory(db) as memory:
                memory.put("create", "v1", NOW, "write abc",
                           execution=Receipt("w1", "write item.txt", str(written),
                                             Outcome.SUCCESS if written == 3 else Outcome.FAILURE),
                           verification=Receipt("r1", "read item.txt", observed.decode(),
                                                Outcome.SUCCESS if observed == b"abc" else Outcome.FAILURE))
            with ExecutionMemory(db) as memory:
                req = Request("写入验证通过了吗？", NOW)
                answer = memory.answer("create", req)
                self.assertEqual(answer.text, "执行成功，验证通过。")
                self.assertEqual({e.locator: memory.resolve(e, req) for e in answer.evidence
                                  if e.record_kind == "tool_result"}, {"w1": "3", "r1": "abc"})
