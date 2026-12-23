"""MEM-05: versioned host receipts for one task attempt, never inferred from chat.

Each put is a complete snapshot. A retry/correction gets a new version and
must re-supply any still applicable receipts. Only trusted host code writes
this dedicated store. Do not derive outcomes from model text or stdout.
"""
from dataclasses import dataclass, replace
from datetime import datetime
from enum import Enum
import json

from .contracts import Ranking, Request
from .plugins import assemble, default_registry
from .provenance import Evidence, Record, Source, make_session


class Outcome(str, Enum):
    UNKNOWN = "unknown"
    NOT_RUN = "not_run"
    SUCCESS = "success"
    FAILURE = "failure"


def _require_text(*values):
    if not all(isinstance(v, str) and v.strip() for v in values):
        raise ValueError("nonempty task, plan and receipt fields required")


@dataclass(frozen=True)
class Receipt:
    """Use a skip reason with no tool call for an explicitly unrun step."""
    call_id: str | None
    command: str | None
    output: str
    outcome: Outcome

    def __post_init__(self):
        _require_text(self.output)
        if self.outcome is Outcome.NOT_RUN:
            if self.call_id is not None or self.command is not None:
                raise ValueError("unrun step cannot have a tool call")
        elif self.outcome is Outcome.SUCCESS or self.outcome is Outcome.FAILURE:
            _require_text(self.call_id, self.command)
        else:
            raise ValueError("omit the receipt when the outcome is unknown")


@dataclass(frozen=True)
class Answer:
    execution: Outcome = Outcome.UNKNOWN
    verification: Outcome = Outcome.UNKNOWN
    evidence: tuple[Evidence, ...] = ()

    @property
    def text(self):
        if not self.evidence:
            return "证据不足，执行和验证状态未知。"
        action = {Outcome.UNKNOWN: "仅有计划，执行情况未知", Outcome.NOT_RUN: "尚未执行",
                  Outcome.FAILURE: "执行失败", Outcome.SUCCESS: "执行成功"}[self.execution]
        check = {Outcome.UNKNOWN: "验证情况未知", Outcome.NOT_RUN: "未测试",
                 Outcome.FAILURE: "已测试，验证失败", Outcome.SUCCESS: "验证通过"}[self.verification]
        return f"{action}，{check}。"


def _identity(task, scope, persona):
    _require_text(task)
    return json.dumps([task, scope, persona], ensure_ascii=False, separators=(",", ":"))


def _lookup(index, query, k):
    matches = tuple(row.id for row in index.rows if row.key == query.text)
    if len(matches) > 1:
        raise ValueError("ambiguous task snapshot")
    return Ranking(matches)


class ExecutionMemory:
    def __init__(self, path=":memory:"):
        registry = default_registry()
        registry.register("D3", "task", _lookup, requires={"B3": ("scan",)})
        # A dedicated exact namespace prevents ambiguous task names and limits
        # consumption of the context budget to one authorized, current attempt.
        self._pipe = assemble(dict(B1="sqlite", B3="scan", C2="latest", E2="split",
                                   D3="task", D5="passthrough"), registry=registry, path=path)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self._pipe.close()

    def put(self, task: str, version: str, at: datetime, plan: str, *,
            execution: Receipt | None = None, verification: Receipt | None = None,
            scope="", persona="", expires=None):
        _require_text(plan)
        key = _identity(task, scope, persona)
        if any(x is not None and not isinstance(x, Receipt) for x in (execution, verification)):
            raise ValueError("only trusted structured receipts accepted")
        if verification and verification.outcome is not Outcome.NOT_RUN:
            if not execution or execution.outcome is not Outcome.SUCCESS:
                raise ValueError("verification requires a successful execution in this snapshot")
        if execution and verification and execution.call_id and execution.call_id == verification.call_id:
            raise ValueError("verification must have an independent call")
        records = [Record("plan", "message", plan)]
        for step, receipt in (("execution", execution), ("verification", verification)):
            if receipt is None:
                continue
            if receipt.outcome is Outcome.NOT_RUN:
                records.append(Record(step, "skipped", receipt.output, "plan"))
            else:
                call = step + ".call"
                records.extend((
                    Record(call, "tool_call", receipt.command, "plan", receipt.call_id),
                    Record(step, "tool_result", receipt.output, call, receipt.call_id),
                ))
            records.append(Record(step + ".status", "outcome", receipt.outcome.value, step))
        row = make_session(Source(key, "coding_session", version), records, at,
                           key=key, scope=scope, persona=persona, expires=expires)
        self._pipe.ingest(row)

    def resolve(self, evidence: Evidence, request: Request) -> str:
        return self._pipe.resolve(evidence, request)

    def answer(self, task: str, request: Request) -> Answer:
        key = _identity(task, request.scope, request.persona)
        result = self._pipe.retrieve(replace(request, text=key))
        if result.trace["delivery"]["status"] != "delivered":
            return Answer()
        records = {ev.record_id: self.resolve(ev, request) for ev in result.evidence}
        return Answer(Outcome(records.get("execution.status", "unknown")),
                      Outcome(records.get("verification.status", "unknown")), result.evidence)
