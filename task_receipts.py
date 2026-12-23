"""MEM-18：真实执行器回执接线（opt-in，宿主侧专用）。

把真实 `providers.ToolExecutor` 调用接到 G1 任务回执：包装器经真实工具循环
`providers.run_tool_loop` 驱动，每次真实调用写一条 `Memory.record_receipt`
（Host 必须 executor=True）。outcome 只取执行器对真实调用的结构化结果报告
（`last_outcome`），output 是字面输出（不截断），call_id 由宿主生成（uuid4，
独立于模型提供的任何 ID）。验证调用独立记 verification 回执。

默认关闭：没有任何生产模块 import 本模块；组合根必须显式用 executor=True
的 Memory 构造 `TaskReceipts` 才启用。隔离实验 + 合成数据，不出网；
生产侧不依赖 memory_lab（离线回执对照见 memory_lab/execution.py，仅契约参考）。

G1 约束原样传播，不绕过：一个 revision 每 phase 只收一条回执；验证要求本
attempt 内先有成功执行；重试开新 revision，封口只认本 attempt 的回执，
不得继承上次验证；新 revision 回执出现即遮蔽旧成功（get_attempt 语义）。
"""
from __future__ import annotations

import json
import uuid
from typing import Protocol

from providers import failure_content


class StepExecutor(Protocol):
    """ToolExecutor 扩展：报告最近一次真实调用的结构化结果。

    `last_outcome` 必须是执行器自身操作结果（"success"/"failure"），
    不得从 content 文本或模型自述解析。缺此报告的执行器不可接线。
    """

    @property
    def schemas(self) -> list[dict]: ...

    def execute(self, name: str, arguments: dict) -> tuple[str, list[dict]]: ...

    @property
    def last_outcome(self) -> str: ...


class ReceiptToolExecutor:
    """ToolExecutor 包装器：每次真实调用记一条 G1 回执，返回原样透传。

    一个 (task_id, revision, phase) 只允许一次真实调用（G1 UNIQUE 约束）；
    第二次调用的回执写入会被 G1 拒绝并原样抛出。重试须由宿主开新 revision。
    """

    def __init__(self, inner: StepExecutor, memory, task_id: str, revision: int, phase: str):
        if not hasattr(inner, "last_outcome"):
            raise TypeError("executor must report structured last_outcome for the real call")
        self._inner = inner
        self._memory = memory
        self._task_id = task_id
        self._revision = revision
        self._phase = phase
        self._receipts: dict[str, int] = {}

    @property
    def inner(self) -> StepExecutor:
        return self._inner

    @property
    def receipts(self) -> dict[str, int]:
        """本包装器已记录的回执：phase → 回执事件 ID（供封口引用）。"""
        return dict(self._receipts)

    @property
    def schemas(self) -> list[dict]:
        return self._inner.schemas

    def execute(self, name: str, arguments: dict) -> tuple[str, list[dict]]:
        call_id = uuid.uuid4().hex
        command = f"{name} {json.dumps(arguments, ensure_ascii=False, sort_keys=True)}"
        try:
            content, sources = self._inner.execute(name, arguments)
        except Exception as exc:
            # 真实调用失败：回执 output 用循环兜底的同一字面文本，异常原样
            # 抛回给 run_tool_loop 的既有兜底（整轮不打断，行为不变）。
            self._record(call_id, command, "failure", failure_content("工具执行异常", exc))
            raise
        self._record(call_id, command, self._inner.last_outcome, content)
        return content, sources

    def _record(self, call_id: str, command: str, outcome: str, output: str) -> None:
        event_id = self._memory.record_receipt(
            self._task_id, self._revision, self._phase,
            outcome=outcome, output=output, call_id=call_id, command=command,
            request_id=call_id)
        self._receipts[self._phase] = event_id


class TaskReceipts:
    """宿主侧协调器：包装真实执行器、封口 attempt、按回执查询任务状态。

    status 只认结构化回执：确定 task_id（本协调器登记过，或 G1 已有封口
    快照）→ get_attempt 分报执行/验证；其余参考文本只做歧义候选，绝不从
    相似文本推断完成，模型自述没有任何入口成为完成证据。
    """

    def __init__(self, memory):
        if memory.host.executor is not True:
            raise PermissionError("trusted executor required")
        self._memory = memory
        self._tasks: set[str] = set()
        self._sealed: dict[str, int] = {}

    def wrap(self, inner: StepExecutor, task_id: str, revision: int, *,
             phase: str = "execution") -> ReceiptToolExecutor:
        self._tasks.add(task_id)
        return ReceiptToolExecutor(inner, self._memory, task_id, revision, phase)

    def plan(self, task_id: str) -> int:
        """仅计划：revision 1 封口且无任何回执；执行/验证保持 unknown。"""
        event_id = self._memory.record_attempt(task_id, 1, {}, request_id=uuid.uuid4().hex)
        self._tasks.add(task_id)
        self._sealed[task_id] = event_id
        return event_id

    def seal(self, task_id: str, revision: int, receipts: dict, *,
             previous_event_id: int | None = None) -> int:
        """封口一个 attempt。前序快照默认接本协调器上次封口；G1 仍校验整条链。

        receipts 只认本 attempt 的回执事件 ID；引用旧 revision 的回执（如上次
        验证）会被 G1 拒绝——桥接不提供任何继承入口。
        """
        if previous_event_id is None:
            previous_event_id = self._sealed.get(task_id)
        event_id = self._memory.record_attempt(
            task_id, revision, receipts, request_id=uuid.uuid4().hex,
            previous_event_id=previous_event_id)
        self._tasks.add(task_id)
        self._sealed[task_id] = event_id
        return event_id

    def status(self, reference: str, as_of=None) -> dict:
        """按回执查询任务状态；歧义只返回澄清候选，不带任何执行/验证结论。

        确定 task_id（本协调器登记过，或 G1 已有封口快照）→ get_attempt 分报
        执行/验证。其余参考文本只做双向子串相似匹配生成候选：哪怕唯一匹配也
        返回 clarify（相似文本不是确定 ID，绝不据此推断完成）；零候选返回
        unknown。模型自述没有入口成为完成证据。
        """
        attempt = self._memory.get_attempt(reference, as_of)
        if reference in self._tasks or attempt["event_id"] is not None:
            return dict(resolution="exact", **attempt)
        candidates = sorted(t for t in self._tasks if reference in t or t in reference)
        if candidates:
            return {"resolution": "clarify", "candidates": candidates}
        return dict(resolution="unknown", **attempt)
