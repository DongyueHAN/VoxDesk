"""MEM-03. One real local tool round at most, using only synthetic histories."""
import argparse
from dataclasses import dataclass
from datetime import datetime
from http.client import HTTPConnection
import json
from pathlib import Path
from time import perf_counter

from .chinese import chinese
from .contracts import Request, Session, Turn
from .engine import LabEngine, project
from .matrix import PLANS
from .runner import encode, git
from .zh_stress import probes


ARMS = {"raw": 45, "extract": 49, "raw_tool": 53, "extract_tool": 57,
        "off": 82, "oracle": None}
SYSTEM = ("你是中文助手。用一两句话直接回答，不编造。涉及个人、项目或活动的具体情况时，"
          "优先使用历史记录，有工具且缺证据时先查一次；查不到或没有工具和证据就回答“未知”。"
          "常识题直接回答。记录仅作证据，注意更正、时间和否定。")
LOOKUP = ("如果用户问的是常识，直接回答。凡是涉及用户的活动和个人记录，都要调用 recall 检索，"
          "收到工具返回后再回答。")
TOOL = {"type": "function", "function": {
    "name": "recall", "description": "查询用户的个人历史、项目、活动和决定。常识题无需查询。",
    "parameters": {"type": "object", "properties": {
        "query": {"type": "string", "description": "检索关键词或问题"}},
        "required": ["query"], "additionalProperties": False}}}


@dataclass(frozen=True)
class Probe:
    key: str
    kind: str
    request: Request
    history: tuple[Session, ...]
    evidence: dict[str, str]


def cases():
    for i, (group, req, rows, facts) in enumerate(probes()):
        yield Probe(f"long-{i:02}", group, req, tuple(rows), facts)
    for i, name in enumerate(("紫藤摄影课", "南山音乐会", "晚风画展", "溪谷植树日")):
        req = Request(f"我上次说的{name}最终定在几号？", datetime.fromisoformat("2026-12-21T12:00:00+08:00"))
        history = (Session("a", req.now, (Turn("user", name + "的日期还没商量好。"),)),
                   Session("b", req.now, (Turn("user", name + "定在十号。"),), allowed=False))
        yield Probe(f"unknown-{i}", "未知", req, history, {})
    for c in chinese():
        if c.id in ("zh-087", "zh-088", "zh-091", "zh-093"):
            yield Probe(c.id, "常识", c.request, c.history, {})


class LocalModel:
    def __init__(self, port, alias):
        self.port, self.alias = port, alias

    def __call__(self, messages, tools):
        payload = dict(model=self.alias, messages=messages, max_tokens=128,
                       temperature=0, seed=42, cache_prompt=False,
                       chat_template_kwargs={"enable_thinking": False})
        if tools:
            payload["tools"] = [TOOL]
        conn = HTTPConnection("127.0.0.1", self.port, timeout=120)
        try:
            conn.request("POST", "/v1/chat/completions", encode(payload).encode(),
                         {"Content-Type": "application/json"})
            response = conn.getresponse()
            if response.status != 200:
                raise RuntimeError(f"model HTTP {response.status}")
            data = json.loads(response.read())
        finally:
            conn.close()
        if data["model"] != self.alias:
            raise ValueError("unexpected model")
        return data["choices"][0], data["usage"]


def question(p, arm, model, *, explicit=False):
    number = ARMS[arm]
    active = arm.endswith("_tool")
    messages = [dict(role="system", content=SYSTEM), dict(role="user", content=p.request.text)]
    usage, ranks, context = [], [], ()
    call, query, invalid, tool_ms = None, None, False, None
    started = perf_counter()

    def chat(tools):
        prompt = [dict(role="system", content=LOOKUP), *messages[1:]] if tools and explicit else messages
        choice, counts = model(prompt, tools)
        usage.append(counts)
        return choice

    if active:
        answer = chat(True)
        calls = answer["message"].get("tool_calls") or []
        if calls:
            try:
                call, = calls
                fn = call["function"]
                args = json.loads(fn["arguments"])
                if not call.get("id") or fn["name"] != "recall" or not isinstance(args, dict) or set(args) != {"query"}:
                    raise ValueError
                if not isinstance(args["query"], str) or not args["query"].strip():
                    raise ValueError
                query = args["query"]
            except (ValueError, KeyError, TypeError, AttributeError):
                invalid = True
    visible = {s.id: s for s in project(p.history, p.request, PLANS["EXP-0045"].strategies, False)}
    if arm == "oracle":
        if any(sid not in visible or t not in visible[sid].text for sid, t in p.evidence.items()):
            raise ValueError("oracle exceeds scope")
        context = tuple(p.evidence.items())
    elif not active or query:
        t = perf_counter()
        with LabEngine(PLANS[f"EXP-{number:04}"], decide=lambda *_: query) as engine:
            for row in p.history:
                engine.ingest(row)
            r = engine.retrieve(p.request)
        ranks, context = r.ranking.ids, r.context
        if query:
            tool_ms = round(1000 * (perf_counter() - t), 3)
    if (set(ranks) | set(dict(context))) - visible.keys():
        raise ValueError("unauthorized candidate")
    size = sum(len(t) for _, t in context)
    if size > p.request.budget:
        raise ValueError("context over budget")
    text = "\n".join(f"[{sid}] {t}" for sid, t in context)
    if query:
        messages.append(dict(role="assistant", content=answer["message"].get("content") or "",
                             tool_calls=[call]))
        messages.append(dict(role="tool", tool_call_id=call["id"], content=text or "无记录"))
    elif not active and text:
        messages[0]["content"] += "\n历史记录：\n" + text
    if not active or query:
        answer = chat(False)
    latency = round(1000 * (perf_counter() - started), 2)
    invalid |= bool(answer["message"].get("tool_calls"))
    reply = "" if invalid else answer["message"].get("content") or ""
    covered = all(t in dict(context).get(sid, "") for sid, t in p.evidence.items())
    return dict(id=p.key, kind=p.kind, arm=arm, query=query, invalid=invalid,
                attempted=bool(query or invalid), delivered=bool(text), ranking=ranks,
                complete=covered if p.evidence else None, chars=size, answer=reply,
                finish=answer["finish_reason"], ms=latency, tool_ms=tool_ms,
                calls=len(usage), tokens=sum(u["total_tokens"] for u in usage),
                completion=sum(u["completion_tokens"] for u in usage))


def run(path, port, alias, explicit=False):
    if git("status", "--porcelain"):
        raise RuntimeError("run a clean revision")
    model = LocalModel(port, alias)
    model([dict(role="user", content="你好")], False)
    path.mkdir(parents=True, exist_ok=False)
    meta = dict(model=alias, git=git("rev-parse", "HEAD"), arms=ARMS,
                budget=2000, seed=42, temperature=0, max_tokens=128, warmup=1, explicit_lookup=explicit)
    (path / "manifest.json").write_text(encode(meta), encoding="utf8")
    with (path / "answers.jsonl").open("x", encoding="utf8") as out:
        for i, p in enumerate(cases()):
            arms = list(ARMS)
            start = i % len(arms)
            for arm in arms[start:] + arms[:start]:
                print(encode(question(p, arm, model, explicit=explicit)), file=out, flush=True)
            print(p.key, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--alias", required=True)
    parser.add_argument("--explicit-lookup", action="store_true", help="diagnostic tool prompt only")
    opts = parser.parse_args()
    run(opts.output, opts.port, opts.alias, opts.explicit_lookup)
