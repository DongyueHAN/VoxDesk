"""One local VoxDesk turn. stdin/stdout are private JSON lines to the DSH host."""
import json
import os
import sys
import time
from contextlib import redirect_stdout
from dataclasses import replace

if __name__ == "__main__":
    # 先于绑定路径的 import 设置隔离测试态（与 dsh-integration 桥接一致）：
    # 插件 env 白名单不传 VOXDESK_DSH_TEST，桥接必须自设。
    os.environ["VOXDESK_DSH_TEST"] = "1"

import providers
from events import EventStore
from g1 import Host, Memory
from llm import ChatReply
from promote import PromotionStore
from recall import INJECT_CHARS, RECALL_CONTENT_CHARS, RecallToolExecutor, recall_mode
from recall_gateway import JsonlTraceSink, RecallGateway
from skills import SkillStore, SkillsToolExecutor
from voice_app import VoiceApp


class LocalToolsOnly:
    """Recall and skills wrap this empty base. No API key or search client."""
    schemas = []

    def execute(self, name, arguments):
        raise ValueError("未知本地工具")


def aggregate(samples):
    """Do not claim complete token accounting if a provider omitted a sample."""
    if not samples or not all(samples):
        return None
    keys = set.intersection(*(set(item) for item in samples))
    return {key: sum(item[key] for item in samples) for key in keys}


class DshProvider:
    def __init__(self, exchange):
        self.exchange = exchange
        self.turn_usage = []

    def complete(self, messages, **options):
        self.usage = []
        reply = providers.run_tool_loop(self, messages, **options)
        return replace(reply, usage=aggregate(self.usage))

    def chat(self, messages, *, tools, max_tokens, temperature):
        started = time.monotonic()
        response = self.exchange(dict(kind="model", messages=messages, tools=tools or [],
                                      maxTokens=max_tokens, temperature=temperature))
        if response.get("kind") != "completion":
            raise providers.LLMError("DSH 模型请求未完成")
        self.usage.append(response.get("usage"))
        self.turn_usage.append(response.get("usage"))
        return ChatReply(text=response["text"], tool_calls=response["calls"],
                         model=response["model"], usage=response.get("usage"),
                         total_ms=(time.monotonic() - started) * 1000)


def turn(request, exchange):
    events = EventStore()
    mode = recall_mode()
    tools = LocalToolsOnly()
    # G1 is the only memory backend. The isolated host keeps the DSH lab separate
    # from the desktop app's local principal.
    memory = Memory(events, Host("isolated-user", "dsh-lab", "companion"))
    memory.import_legacy_messages()
    trace_path = os.environ.get("VOXDESK_RECALL_TRACE")
    gateway = RecallGateway(
        memory, mode=mode,
        budget_chars=INJECT_CHARS if mode == "inject" else RECALL_CONTENT_CHARS,
        trace=JsonlTraceSink(trace_path) if trace_path else None)
    if mode == "tool":
        tools = RecallToolExecutor(tools, gateway=gateway)
    skills = SkillStore()
    provider = DshProvider(exchange)
    app = VoiceApp(llm_provider=provider, event_store=events,
                   recall_mode=mode, promotion=PromotionStore(events.db_path),
                   skills=skills, tools=SkillsToolExecutor(tools, skills),
                   memory=memory, recall_gateway=gateway)
    result = app.chat(text=request["text"], conversation_id=request.get("conversation", ""),
                      source=request["source"], speak=False, web=False, mode="companion")
    return dict(kind="reply", text=result["reply"], conversation=result["conversation_id"],
                usage=aggregate(provider.turn_usage), calls=len(provider.turn_usage),
                toolRounds=result["tool_rounds"])


def main():
    def send(value):
        print(json.dumps(value, ensure_ascii=False), file=sys.__stdout__, flush=True)

    def receive():
        return json.loads(sys.stdin.readline())

    def exchange(call):
        send(call)
        return receive()

    with redirect_stdout(sys.stderr):
        send(turn(receive(), exchange))


if __name__ == "__main__":
    main()
