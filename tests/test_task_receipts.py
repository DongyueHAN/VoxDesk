"""MEM-18：真实执行器回执接线（task_receipts）测试。

被测 seam（票面约定）：
- `TaskReceipts(memory)` opt-in 门禁：只接受 Host(executor=True) 的 Memory。
- `bridge.wrap(inner, task_id, revision, phase=...)` → 满足真实
  `providers.ToolExecutor` port 的包装器，经真实 `providers.run_tool_loop`
  驱动；每次真实调用 → G1 回执（outcome 来自执行器结构化结果报告，
  output 是字面输出，call_id 宿主生成且唯一）。
- `bridge.plan / bridge.seal` → record_attempt 封口；G1 约束原样传播，不绕过。
- `bridge.status(reference)` → 确定 task_id 用 get_attempt 分报执行/验证；
  歧义返回「需澄清」；绝不从相似文本或模型自述推断完成。

隔离实验：EventStore(":memory:") + 合成数据 + 仓内假 transport/本地合成
执行器（走真实 ToolExecutor 契约与工具循环）；不出网，不 import memory_lab。
断言全部用独立期望值（字面量/规格），不复算实现逻辑。

跑法（组合工作树根）：
    $env:TMP = $env:TEMP = (Resolve-Path ../../memory-lab/tmp).Path
    $env:PYTHONUTF8 = '1'
    .venv/Scripts/python.exe -m pytest tests/test_task_receipts.py -q
"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest import TestCase

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from events import EventStore  # noqa: E402
from g1 import Host, Memory  # noqa: E402
from llm import ChatReply  # noqa: E402
from providers import run_tool_loop  # noqa: E402
from task_receipts import TaskReceipts  # noqa: E402

MESSAGES = [{"role": "user", "content": "给银杏装好"}]


def tool_call_reply(call_id="c1", name="install", arguments='{"target": "银杏"}', text=""):
    """单轮 transport 返回的 tool_calls ChatReply（OpenAI-compatible）。"""
    return ChatReply(
        text=text,
        tool_calls=[
            {"id": call_id, "type": "function", "function": {"name": name, "arguments": arguments}}
        ],
        model="scripted-model",
    )


class ScriptedTransport:
    """内部 seam fake：单轮 chat 脚本（ChatReply 或 Exception），记录调用。"""

    def __init__(self, script=None, default=None):
        self.calls: list[dict] = []
        self.script = list(script or [])
        self.default = default or ChatReply(text="脚本最终回答", model="scripted-model")

    def chat(self, messages, *, tools=None, max_tokens=900, temperature=0.7):
        self.calls.append(
            {"messages": [dict(m) for m in messages], "tools": tools,
             "max_tokens": max_tokens, "temperature": temperature}
        )
        item = self.script.pop(0) if self.script else self.default
        if isinstance(item, Exception):
            raise item
        return item


class SyntheticInstaller:
    """本地合成执行器：真实 ToolExecutor 契约 + 最近一次真实调用的结构化结果。

    `last_outcome` 是执行器对自身合成操作结果的结构化报告（不是从文本解析，
    也不是模型自述）；offline 时真实调用返回失败内容并报 failure。
    """

    def __init__(self, *, online=True):
        self.online = online
        self.last_outcome: str | None = None
        self.calls: list[tuple[str, dict]] = []
        self.error: Exception | None = None

    @property
    def schemas(self) -> list[dict]:
        return [{"type": "function", "function": {
            "name": "install", "description": "合成安装步骤",
            "parameters": {"type": "object", "properties": {"target": {"type": "string"}}},
        }}]

    def execute(self, name: str, arguments: dict):
        self.calls.append((name, dict(arguments)))
        if self.error is not None:
            raise self.error
        if name != "install":
            self.last_outcome = "failure"
            return f"未知工具：{name}", []
        if not self.online:
            self.last_outcome = "failure"
            return "安装失败：设备离线", []
        self.last_outcome = "success"
        return f"安装成功：{arguments.get('target', '')}", []


class PlainTools:
    """无结构化结果报告的 ToolExecutor：不可接线（不得伪造 outcome）。"""

    @property
    def schemas(self) -> list[dict]:
        return [{"type": "function", "function": {"name": "install"}}]

    def execute(self, name: str, arguments: dict):
        return "工具结果", []


class OptInGateTests(TestCase):
    """片2：默认关闭/opt-in——非可信宿主与无结构化报告的执行器都拒绝。"""

    def test_non_executor_host_is_refused(self):
        store = self.enterContext(EventStore(":memory:"))
        memory = Memory(store, Host("u", "s", "c"))  # executor 默认 False
        with self.assertRaises(PermissionError):
            TaskReceipts(memory)

    def test_executor_without_structured_report_is_refused(self):
        store = self.enterContext(EventStore(":memory:"))
        memory = Memory(store, Host("u", "s", "c", executor=True))
        bridge = TaskReceipts(memory)
        with self.assertRaises(TypeError):
            bridge.wrap(PlainTools(), "银杏", 1)


class SyntheticChecker:
    """本地合成验证执行器：独立验证调用，真实 ToolExecutor 契约。"""

    def __init__(self, *, passed=True):
        self.passed = passed
        self.last_outcome: str | None = None
        self.calls: list[tuple[str, dict]] = []

    @property
    def schemas(self) -> list[dict]:
        return [{"type": "function", "function": {
            "name": "check", "description": "合成验证步骤",
            "parameters": {"type": "object", "properties": {"target": {"type": "string"}}},
        }}]

    def execute(self, name: str, arguments: dict):
        self.calls.append((name, dict(arguments)))
        if not self.passed:
            self.last_outcome = "failure"
            return "验证失败：画面不同步", []
        self.last_outcome = "success"
        return "验证通过：画面同步", []


class IndependentVerificationTests(TestCase):
    """片5：验证调用独立记 verification 回执（独立 call_id/命令/字面输出）。"""

    def test_verification_call_records_independent_receipt(self):
        store = self.enterContext(EventStore(":memory:"))
        memory = Memory(store, Host("u", "s", "c", executor=True))
        bridge = TaskReceipts(memory)
        installer = SyntheticInstaller()
        checker = SyntheticChecker()
        exec_tools = bridge.wrap(installer, "银杏", 1)
        run_tool_loop(ScriptedTransport(script=[tool_call_reply()]), MESSAGES, tools=exec_tools)
        check_tools = bridge.wrap(checker, "银杏", 1, phase="verification")
        check_transport = ScriptedTransport(
            script=[tool_call_reply(call_id="c2", name="check", arguments='{"target": "银杏"}')])
        run_tool_loop(check_transport, MESSAGES, tools=check_tools)

        # 两次独立真实调用：执行器与验证器各被调一次。
        self.assertEqual(installer.calls, [("install", {"target": "银杏"})])
        self.assertEqual(checker.calls, [("check", {"target": "银杏"})])
        bridge.seal("银杏", 1, {**exec_tools.receipts, **check_tools.receipts})
        status = bridge.status("银杏")
        self.assertEqual((status["execution"], status["verification"]), ("success", "success"))
        execution = status["receipts"]["execution"]
        verification = status["receipts"]["verification"]
        self.assertNotEqual(execution["call_id"], verification["call_id"])
        self.assertTrue(verification["call_id"].strip())
        self.assertEqual(verification["outcome"], "success")
        self.assertEqual(verification["output"], "验证通过：画面同步")
        self.assertEqual(verification["command"], 'check {"target": "银杏"}')
        self.assertEqual(status["call_event_id"], exec_tools.receipts["execution"])
        self.assertEqual(status["check_event_id"], check_tools.receipts["verification"])
        self.assertNotEqual(status["call_event_id"], status["check_event_id"])


class RetryShadowTests(TestCase):
    """片6：重试未封口——新 revision 回执即遮蔽旧成功；不得继承上次验证。"""

    def test_unsealed_retry_shadows_success_and_cannot_inherit_verification(self):
        store = self.enterContext(EventStore(":memory:"))
        memory = Memory(store, Host("u", "s", "c", executor=True))
        bridge = TaskReceipts(memory)
        installer = SyntheticInstaller()
        checker = SyntheticChecker()
        exec1 = bridge.wrap(installer, "银杏", 1)
        run_tool_loop(ScriptedTransport(script=[tool_call_reply()]), MESSAGES, tools=exec1)
        check1 = bridge.wrap(checker, "银杏", 1, phase="verification")
        run_tool_loop(ScriptedTransport(script=[tool_call_reply(call_id="c2", name="check")]),
                      MESSAGES, tools=check1)
        bridge.seal("银杏", 1, {**exec1.receipts, **check1.receipts})
        old = bridge.status("银杏")
        self.assertEqual((old["execution"], old["verification"]), ("success", "success"))

        # 重试：新 revision 的真实执行调用发生、尚未封口 → 旧成功立即被遮蔽。
        exec2 = bridge.wrap(installer, "银杏", 2)
        run_tool_loop(ScriptedTransport(script=[tool_call_reply(call_id="c3")]),
                      MESSAGES, tools=exec2)
        shadowed = bridge.status("银杏")
        self.assertEqual((shadowed["execution"], shadowed["verification"]), ("unknown", "unknown"))
        self.assertEqual(shadowed["receipts"], {})

        # 封口不得继承上次验证：引用旧 verification 回执 → G1 快照规则拒绝。
        with self.assertRaisesRegex(ValueError, "snapshot must reference"):
            bridge.seal("银杏", 2, {**exec2.receipts,
                                   "verification": check1.receipts["verification"]})
        bridge.seal("银杏", 2, exec2.receipts)
        current = bridge.status("银杏")
        self.assertEqual(current["revision"], 2)
        self.assertEqual((current["execution"], current["verification"]), ("success", "unknown"))
        self.assertIsNone(current["check_event_id"])
        self.assertNotIn("verification", current["receipts"])
        # 重试是新的真实调用：call_id 不得复用旧的。
        self.assertNotEqual(current["receipts"]["execution"]["call_id"],
                            old["receipts"]["execution"]["call_id"])


class SameNameTests(TestCase):
    """片7：同名任务——跨主体同名隔离；同主体同名即同 ID。"""

    def test_same_name_isolated_across_principals(self):
        store = self.enterContext(EventStore(":memory:"))
        mem1 = Memory(store, Host("u1", "s", "c", executor=True))
        mem2 = Memory(store, Host("u2", "s", "c", executor=True))
        bridge1, bridge2 = TaskReceipts(mem1), TaskReceipts(mem2)
        for bridge, target in ((bridge1, "u1 设备"), (bridge2, "u2 设备")):
            tools = bridge.wrap(SyntheticInstaller(), "银杏", 1)
            transport = ScriptedTransport(
                script=[tool_call_reply(arguments='{"target": "%s"}' % target)])
            run_tool_loop(transport, MESSAGES, tools=tools)
            bridge.seal("银杏", 1, tools.receipts)
        status1, status2 = bridge1.status("银杏"), bridge2.status("银杏")
        self.assertEqual(status1["receipts"]["execution"]["output"], "安装成功：u1 设备")
        self.assertEqual(status2["receipts"]["execution"]["output"], "安装成功：u2 设备")
        self.assertNotEqual(status1["event_id"], status2["event_id"])
        self.assertNotEqual(status1["receipts"]["execution"]["call_id"],
                            status2["receipts"]["execution"]["call_id"])

    def test_same_principal_same_name_is_same_task_id(self):
        store = self.enterContext(EventStore(":memory:"))
        memory = Memory(store, Host("u", "s", "c", executor=True))
        bridge = TaskReceipts(memory)
        tools = bridge.wrap(SyntheticInstaller(), "银杏", 1)
        run_tool_loop(ScriptedTransport(script=[tool_call_reply()]), MESSAGES, tools=tools)
        snapshot = bridge.seal("银杏", 1, tools.receipts)

        # 同主体新协调器实例：同名即同 ID——看得到已封口的 attempt。
        other = TaskReceipts(memory)
        status = other.status("银杏")
        self.assertEqual(status["resolution"], "exact")
        self.assertEqual(status["event_id"], snapshot)
        self.assertEqual(status["execution"], "success")
        # 同 ID 的 revision 1 已封口：再计划同名任务被 G1 拒绝（不是新任务）。
        with self.assertRaises(ValueError):
            other.plan("银杏")


class AmbiguityTests(TestCase):
    """片8：任务名歧义 → 需澄清；绝不从相似文本推断完成。"""

    def setUp(self):
        self.store = self.enterContext(EventStore(":memory:"))
        self.memory = Memory(self.store, Host("u", "s", "c", executor=True))
        self.bridge = TaskReceipts(self.memory)
        self.bridge.plan("安装银杏")
        self.bridge.plan("安装水杉")

    def test_ambiguous_reference_asks_clarification_without_outcomes(self):
        status = self.bridge.status("安装")
        self.assertEqual(status["resolution"], "clarify")
        self.assertEqual(set(status["candidates"]), {"安装银杏", "安装水杉"})
        self.assertNotIn("execution", status)
        self.assertNotIn("verification", status)

    def test_unique_substring_still_needs_clarification(self):
        # 唯一相似匹配也不是确定 task_id：仍澄清，不推断。
        status = self.bridge.status("水杉")
        self.assertEqual(status["resolution"], "clarify")
        self.assertEqual(status["candidates"], ["安装水杉"])
        self.assertNotIn("execution", status)

    def test_exact_id_reports_receipts(self):
        status = self.bridge.status("安装银杏")
        self.assertEqual(status["resolution"], "exact")
        self.assertEqual((status["execution"], status["verification"]), ("unknown", "unknown"))

    def test_model_claim_reference_never_proves_completion(self):
        status = self.bridge.status("安装银杏已经完成了")
        self.assertEqual(status["resolution"], "clarify")
        self.assertEqual(status["candidates"], ["安装银杏"])
        self.assertNotIn("execution", status)
        self.assertNotIn("verification", status)


class NoBypassTests(TestCase):
    """片9：同 revision 第二次执行调用——G1 拒绝原样传播，不静默绕过。"""

    def test_second_execution_call_same_revision_is_rejected(self):
        store = self.enterContext(EventStore(":memory:"))
        memory = Memory(store, Host("u", "s", "c", executor=True))
        bridge = TaskReceipts(memory)
        installer = SyntheticInstaller()
        tools = bridge.wrap(installer, "银杏", 1)
        two_calls = ChatReply(text="", model="scripted-model", tool_calls=[
            {"id": "c1", "type": "function",
             "function": {"name": "install", "arguments": '{"target": "银杏"}'}},
            {"id": "c2", "type": "function",
             "function": {"name": "install", "arguments": '{"target": "银杏"}'}},
        ])
        transport = ScriptedTransport(script=[two_calls])
        reply = run_tool_loop(transport, MESSAGES, tools=tools)

        # 两次真实调用都发生；第二次回执被 G1 拒绝 → 循环兜底，整轮不打断。
        self.assertEqual(len(installer.calls), 2)
        self.assertEqual(reply.tool_rounds, 1)
        self.assertEqual(reply.text, "脚本最终回答")
        self.assertTrue(transport.calls[1]["messages"][-1]["content"].startswith("工具执行异常："))
        self.assertEqual(set(tools.receipts), {"execution"})
        bridge.seal("银杏", 1, tools.receipts)
        status = bridge.status("银杏")
        self.assertEqual(status["execution"], "success")
        self.assertEqual(len(status["receipts"]), 1)

    def test_verification_after_failed_execution_is_rejected(self):
        store = self.enterContext(EventStore(":memory:"))
        memory = Memory(store, Host("u", "s", "c", executor=True))
        bridge = TaskReceipts(memory)
        installer = SyntheticInstaller(online=False)
        exec_tools = bridge.wrap(installer, "银杏", 1)
        run_tool_loop(ScriptedTransport(script=[tool_call_reply()]), MESSAGES, tools=exec_tools)
        checker = SyntheticChecker()  # 验证调用本身会成功
        check_tools = bridge.wrap(checker, "银杏", 1, phase="verification")
        transport = ScriptedTransport(script=[tool_call_reply(call_id="c2", name="check")])
        reply = run_tool_loop(transport, MESSAGES, tools=check_tools)

        # 真实验证调用发生了，但本 attempt 无成功执行 → G1 拒记 verification。
        self.assertEqual(checker.calls, [("check", {"target": "银杏"})])
        self.assertEqual(check_tools.receipts, {})
        self.assertTrue(transport.calls[1]["messages"][-1]["content"].startswith("工具执行异常："))
        self.assertEqual(reply.text, "脚本最终回答")
        bridge.seal("银杏", 1, exec_tools.receipts)
        status = bridge.status("银杏")
        self.assertEqual((status["execution"], status["verification"]), ("failure", "unknown"))
        self.assertNotIn("verification", status["receipts"])


class PlanOnlyTests(TestCase):
    """片3：仅计划（无回执）→ 执行/验证都 unknown，不得推定完成。"""

    def test_plan_without_receipts_reports_unknown(self):
        store = self.enterContext(EventStore(":memory:"))
        memory = Memory(store, Host("u", "s", "c", executor=True))
        bridge = TaskReceipts(memory)
        snapshot = bridge.plan("银杏")
        status = bridge.status("银杏")
        self.assertEqual(status["resolution"], "exact")
        self.assertEqual(status["event_id"], snapshot)
        self.assertEqual((status["execution"], status["verification"]), ("unknown", "unknown"))
        self.assertEqual(status["receipts"], {})
        self.assertIsNone(status["call_event_id"])
        self.assertIsNone(status["check_event_id"])


class ExecutionFailureTests(TestCase):
    """片4：执行失败——真实失败调用记 failure 回执；模型自述不是完成证据。"""

    def test_failed_real_call_records_failure_and_model_claim_is_not_evidence(self):
        store = self.enterContext(EventStore(":memory:"))
        memory = Memory(store, Host("u", "s", "c", executor=True))
        bridge = TaskReceipts(memory)
        installer = SyntheticInstaller(online=False)
        tools = bridge.wrap(installer, "银杏", 1)
        # 模型最终自述「装好了、验证通过」——只是 chat 文本，不是证据。
        transport = ScriptedTransport(
            script=[tool_call_reply()],
            default=ChatReply(text="银杏已经装好了，验证也通过了。", model="scripted-model"))
        reply = run_tool_loop(transport, MESSAGES, tools=tools)
        self.assertEqual(reply.text, "银杏已经装好了，验证也通过了。")
        self.assertEqual(installer.calls, [("install", {"target": "银杏"})])

        bridge.seal("银杏", 1, tools.receipts)
        status = bridge.status("银杏")
        self.assertEqual((status["execution"], status["verification"]), ("failure", "unknown"))
        receipt = status["receipts"]["execution"]
        self.assertEqual(receipt["outcome"], "failure")
        self.assertEqual(receipt["output"], "安装失败：设备离线")
        self.assertNotIn("verification", status["receipts"])


class RaisingExecutorTests(TestCase):
    """片4b：执行器抛异常——真实失败调用仍记 failure 回执，循环兜底不变。"""

    def test_raising_executor_records_failure_receipt_and_loop_fallback_unchanged(self):
        store = self.enterContext(EventStore(":memory:"))
        memory = Memory(store, Host("u", "s", "c", executor=True))
        bridge = TaskReceipts(memory)
        installer = SyntheticInstaller()
        installer.error = RuntimeError("设备冒烟")
        tools = bridge.wrap(installer, "银杏", 1)
        transport = ScriptedTransport(script=[tool_call_reply()])
        reply = run_tool_loop(transport, MESSAGES, tools=tools)

        # 循环兜底形状不变：<中文前缀>：<异常类型>: <消息>，整轮不打断。
        self.assertEqual(reply.tool_rounds, 1)
        self.assertEqual(reply.text, "脚本最终回答")
        self.assertEqual(transport.calls[1]["messages"][-1]["content"],
                         "工具执行异常：RuntimeError: 设备冒烟")
        # 真实调用失败了，就必须留下失败回执（不得无证据）。
        self.assertEqual(set(tools.receipts), {"execution"})
        bridge.seal("银杏", 1, tools.receipts)
        status = bridge.status("银杏")
        self.assertEqual((status["execution"], status["verification"]), ("failure", "unknown"))
        receipt = status["receipts"]["execution"]
        self.assertEqual(receipt["outcome"], "failure")
        self.assertEqual(receipt["output"], "工具执行异常：RuntimeError: 设备冒烟")


class RealExecutionWiringTests(TestCase):
    """片1 tracer：真实执行调用 → 回执 → 封口 → 未验证状态。"""

    def setUp(self):
        self.store = self.enterContext(EventStore(":memory:"))
        self.memory = Memory(self.store, Host("u", "s", "c", executor=True))
        self.bridge = TaskReceipts(self.memory)

    def test_real_execution_call_records_receipt_and_unverified_status(self):
        installer = SyntheticInstaller()
        tools = self.bridge.wrap(installer, "银杏", 1)
        transport = ScriptedTransport(script=[tool_call_reply()])
        reply = run_tool_loop(transport, MESSAGES, tools=tools)

        # 真实调用确实发生，且循环行为不变（轮数/最终文本/工具内容原样回填）。
        self.assertEqual(installer.calls, [("install", {"target": "银杏"})])
        self.assertEqual(reply.tool_rounds, 1)
        self.assertEqual(reply.text, "脚本最终回答")
        self.assertEqual(transport.calls[1]["messages"][-1],
                         {"role": "tool", "tool_call_id": "c1", "content": "安装成功：银杏"})

        # 只用执行回执封口：验证缺记录 → unknown（未验证场景）。
        snapshot = self.bridge.seal("银杏", 1, tools.receipts)
        status = self.bridge.status("银杏")
        self.assertEqual(status["resolution"], "exact")
        self.assertEqual(status["event_id"], snapshot)
        self.assertEqual((status["execution"], status["verification"]), ("success", "unknown"))
        receipt = status["receipts"]["execution"]
        self.assertEqual(receipt["outcome"], "success")
        self.assertEqual(receipt["output"], "安装成功：银杏")
        self.assertEqual(receipt["command"], 'install {"target": "银杏"}')
        self.assertIsInstance(receipt["call_id"], str)
        self.assertTrue(receipt["call_id"].strip())
        self.assertEqual(status["call_event_id"], tools.receipts["execution"])
        self.assertIsNone(status["check_event_id"])
        self.assertNotIn("verification", status["receipts"])
