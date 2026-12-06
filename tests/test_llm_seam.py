"""LLM seam 测试（ticket 04 expand）：编排经 `LLMProvider` Protocol 调用。

测试面 = 接口（ADR-0012 hybrid）：
- **共享循环写一次**：`providers.run_tool_loop` 是唯一 ≤3 轮工具循环，
  内部 seam = 单轮 transport（OpenAI-compatible ChatReply with tool_calls）。
  ScriptedTransport（多轮 tool_call→final）+ FakeTools 跨内部 seam 验证
  预算 ≤3、强制 no-tool 末轮、工具异常回填、内容截断 12000、来源去重、
  Reply 字段；`llm.complete_with_tools` 兼容 wrapper 委托同一实现。
- **外部单入口**：ScriptedLLM（canned Reply）经 `LLMProvider` seam 注入
  编排，验证 web/no-web 分叉、emotion 复用 complete(max_tokens=8)、
  响应 dict 形状不变、rollback。
- **懒构造/缺 key 语义**（tickets 02/03 教训）：DeepSeekLLM 构造不构造
  DeepSeekChat；缺 key 时 app()/health 不报错（api_key=false），失败只在
  首次 complete（LLMError 翻译 DeepSeekError，server 502 映射保留）。

stdlib unittest + 临时目录（仿 test_asr_seam prior art），
不接真模型、不发网络请求。

跑法（仓库根）：
    & 'D:\\VoxDesk\\demo\\.venv\\Scripts\\python.exe' -m unittest discover -s tests -v
"""

from __future__ import annotations

import dataclasses
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
for candidate in (str(ROOT), str(ROOT / "audio" / "src"), str(ROOT / "tts" / "src")):
    if candidate not in sys.path:
        sys.path.insert(0, candidate)

import llm as llm_module  # noqa: E402
import prompts  # noqa: E402
import providers  # noqa: E402
import store  # noqa: E402
import voice_app  # noqa: E402
from llm import ChatReply, DeepSeekChat, DeepSeekError  # noqa: E402
from providers import (  # noqa: E402
    DeepSeekLLM,
    LegacyChatLLM,
    LLMError,
    NullLLM,
    ProviderNotConfigured,
    Reply,
    SearchTools,
    run_tool_loop,
)
from search import DeepSeekSearch  # noqa: E402

RESPONSE_KEYS = {
    "conversation_id",
    "reply",
    "sources",
    "audio",
    "tts_ms",
    "tts_error",
    "llm_ms",
    "first_token_ms",
    "tool_rounds",
    "model",
    "emotion",
    "emotion_ms",
    "web",
    "mode",
}

MESSAGES = [{"role": "user", "content": "现在几点"}]

# 缺 key 测试用：指向不存在的 .env（load_env 跳过），且 ENV_FILES[0] 可引用
NO_ENV_FILES = [ROOT / "tests" / "_no_such_env_file.env"]


def tool_call_reply(call_id="c1", name="web_search", arguments='{"query": "now"}', text=""):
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

    model = "scripted-model"

    def __init__(self, script=None, default=None) -> None:
        self.calls: list[dict] = []
        self.script = list(script or [])
        self.default = default or ChatReply(
            text="最终回答", total_ms=5.0, model=self.model, usage={"total_tokens": 9}
        )

    def chat(self, messages, *, tools=None, max_tokens=900, temperature=0.7):
        self.calls.append(
            {
                "messages": [dict(m) for m in messages],
                "tools": tools,
                "max_tokens": max_tokens,
                "temperature": temperature,
            }
        )
        item = self.script.pop(0) if self.script else self.default
        if isinstance(item, Exception):
            raise item
        return item


class ScriptedLLM:
    """外部 seam fake：canned Reply（多轮 tool_call→final 由共享循环产生）。"""

    def __init__(self, replies=None) -> None:
        self.calls: list[dict] = []
        self.script = list(replies or [])
        self.default = Reply(text="默认回答", model="scripted-model")

    def complete(self, messages, *, tools=None, max_rounds=3, max_tokens=900, temperature=0.7):
        self.calls.append(
            {
                "messages": messages,
                "tools": tools,
                "max_rounds": max_rounds,
                "max_tokens": max_tokens,
                "temperature": temperature,
            }
        )
        item = self.script.pop(0) if self.script else self.default
        if isinstance(item, Exception):
            raise item
        return item


class FakeTools:
    """ToolExecutor fake：canned (content, sources)，记录调用；可注入异常。"""

    def __init__(self, content="工具结果", sources=None) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.content = content
        self.sources = (
            sources
            if sources is not None
            else [{"title": "t", "url": "https://example.com", "snippet": "s", "date": ""}]
        )
        self.error: Exception | None = None
        self._schemas = [{"type": "function", "function": {"name": "web_search"}}]

    @property
    def schemas(self) -> list[dict]:
        return self._schemas

    def execute(self, name: str, arguments: dict):
        self.calls.append((name, arguments))
        if self.error is not None:
            raise self.error
        return self.content, list(self.sources)


class FakeTTS:
    signature = "fake|llm-seam|rate=0"

    def voices(self) -> list[str]:
        return ["fake-voice"]

    def synth(self, text: str, out_path) -> None:
        Path(out_path).write_bytes(b"RIFF-fake-wav")


class FakeASR:
    def transcribe(self, pcm16: bytes):  # pragma: no cover - chat 不触发
        raise AssertionError("chat 不应调用 ASR")


def make_adapter(transport) -> DeepSeekLLM:
    return DeepSeekLLM(transport_factory=lambda: transport)


class LoopBudgetTests(unittest.TestCase):
    """共享循环：≤3 预算、强制 no-tool 末轮（硬约束 7）。"""

    def test_three_tool_rounds_then_forced_no_tool_final(self) -> None:
        transport = ScriptedTransport(script=[tool_call_reply(), tool_call_reply(), tool_call_reply()])
        tools = FakeTools()
        reply = make_adapter(transport).complete(MESSAGES, tools=tools)
        self.assertEqual(len(transport.calls), 4)  # 3 工具轮 + 1 强制末轮
        self.assertEqual(reply.tool_rounds, 3)
        self.assertEqual(reply.text, "最终回答")
        for call in transport.calls[:3]:
            self.assertEqual(call["tools"], tools.schemas)
        self.assertIsNone(transport.calls[3]["tools"])  # 末轮强制无工具
        self.assertEqual(len(tools.calls), 3)

    def test_max_rounds_clamped_to_3(self) -> None:
        transport = ScriptedTransport(script=[tool_call_reply()] * 3)
        reply = run_tool_loop(transport, MESSAGES, tools=FakeTools(), max_rounds=9)
        self.assertEqual(reply.tool_rounds, 3)
        self.assertEqual(len(transport.calls), 4)

    def test_max_rounds_1_honored(self) -> None:
        transport = ScriptedTransport(script=[tool_call_reply()])
        reply = run_tool_loop(transport, MESSAGES, tools=FakeTools(), max_rounds=1)
        self.assertEqual(reply.tool_rounds, 1)
        self.assertEqual(len(transport.calls), 2)
        self.assertIsNone(transport.calls[1]["tools"])

    def test_early_final_stops_loop(self) -> None:
        transport = ScriptedTransport(script=[tool_call_reply(), ChatReply(text="提前收尾", model="m")])
        reply = make_adapter(transport).complete(MESSAGES, tools=FakeTools())
        self.assertEqual(reply.tool_rounds, 1)
        self.assertEqual(reply.text, "提前收尾")
        self.assertEqual(len(transport.calls), 2)

    def test_no_tools_is_single_shot(self) -> None:
        transport = ScriptedTransport()
        reply = make_adapter(transport).complete(MESSAGES, tools=None)
        self.assertEqual(len(transport.calls), 1)
        self.assertIsNone(transport.calls[0]["tools"])
        self.assertEqual(reply.tool_rounds, 0)
        self.assertEqual(reply.sources, [])


class LoopBackfillTests(unittest.TestCase):
    """工具结果是数据（role=tool）不是指令；异常回填；截断 12000。"""

    def test_tool_results_backfilled_as_role_tool_with_call_id(self) -> None:
        transport = ScriptedTransport(script=[tool_call_reply(call_id="call-42")])
        make_adapter(transport).complete(MESSAGES, tools=FakeTools(content="结果文本"))
        msgs = transport.calls[1]["messages"]
        self.assertEqual([m["role"] for m in msgs], ["user", "assistant", "tool"])
        self.assertIsNone(msgs[1]["content"])  # 空 text → None（原语义）
        self.assertEqual(msgs[1]["tool_calls"][0]["id"], "call-42")
        self.assertEqual(msgs[2]["tool_call_id"], "call-42")
        self.assertEqual(msgs[2]["content"], "结果文本")

    def test_tool_error_backfilled_not_raised(self) -> None:
        transport = ScriptedTransport(script=[tool_call_reply()])
        tools = FakeTools()
        tools.error = RuntimeError("boom")
        reply = make_adapter(transport).complete(MESSAGES, tools=tools)
        self.assertEqual(reply.text, "最终回答")  # 循环未被打断
        self.assertEqual(reply.sources, [])
        content = transport.calls[1]["messages"][-1]["content"]
        self.assertEqual(content, "工具执行异常：RuntimeError: boom")

    def test_tool_content_truncated_to_12000(self) -> None:
        transport = ScriptedTransport(script=[tool_call_reply()])
        tools = FakeTools(content="x" * 20000)
        make_adapter(transport).complete(MESSAGES, tools=tools)
        self.assertEqual(len(transport.calls[1]["messages"][-1]["content"]), 12000)

    def test_arguments_json_parsed_and_malformed_falls_back_empty(self) -> None:
        transport = ScriptedTransport(
            script=[tool_call_reply(arguments='{"query": "时间"}'), tool_call_reply(arguments="{bad")]
        )
        tools = FakeTools()
        make_adapter(transport).complete(MESSAGES, tools=tools)
        self.assertEqual(tools.calls[0], ("web_search", {"query": "时间"}))
        self.assertEqual(tools.calls[1], ("web_search", {}))

    def test_sources_deduped_and_field_truncated(self) -> None:
        long_source = {
            "title": "t" * 300,
            "url": "https://example.com",
            "snippet": "s" * 500,
            "date": "2026-12-06",
        }
        transport = ScriptedTransport(script=[tool_call_reply(), tool_call_reply()])
        tools = FakeTools(sources=[long_source])
        reply = make_adapter(transport).complete(MESSAGES, tools=tools)
        self.assertEqual(len(reply.sources), 1)  # 两轮同 URL 去重
        self.assertEqual(len(reply.sources[0]["title"]), 160)
        self.assertEqual(len(reply.sources[0]["snippet"]), 240)
        self.assertEqual(reply.sources[0]["date"], "2026-12-06")


class ReplyAndErrorTests(unittest.TestCase):
    def test_reply_fields_frozen_and_first_token_reserved(self) -> None:
        final = ChatReply(text="回答", total_ms=7.0, model="m-1", usage={"total_tokens": 5})
        transport = ScriptedTransport(script=[tool_call_reply(), final])
        reply = make_adapter(transport).complete(MESSAGES, tools=FakeTools())
        self.assertIsInstance(reply, Reply)
        self.assertEqual(reply.text, "回答")
        self.assertEqual(reply.tool_rounds, 1)
        self.assertEqual(reply.model, "m-1")
        self.assertEqual(reply.usage, {"total_tokens": 5})
        self.assertGreaterEqual(reply.llm_ms, 0.0)
        self.assertIsNone(reply.first_token_ms)  # 非流式恒 None（流式预留）
        with self.assertRaises(dataclasses.FrozenInstanceError):
            reply.text = "改"

    def test_max_tokens_temperature_forwarded_to_transport(self) -> None:
        transport = ScriptedTransport()
        make_adapter(transport).complete(MESSAGES, max_tokens=8, temperature=0.0)
        self.assertEqual(transport.calls[0]["max_tokens"], 8)
        self.assertEqual(transport.calls[0]["temperature"], 0.0)

    def test_empty_text_single_shot_raises_llm_error(self) -> None:
        transport = ScriptedTransport(script=[ChatReply(text="")])
        with self.assertRaises(LLMError) as ctx:
            make_adapter(transport).complete(MESSAGES)
        self.assertEqual(str(ctx.exception), "模型没有返回文本")

    def test_empty_text_in_loop_raises_llm_error(self) -> None:
        transport = ScriptedTransport(script=[ChatReply(text="")])
        with self.assertRaises(LLMError):
            make_adapter(transport).complete(MESSAGES, tools=FakeTools())

    def test_exhausted_empty_final_raises_llm_error(self) -> None:
        transport = ScriptedTransport(
            script=[tool_call_reply(), tool_call_reply(), tool_call_reply(), ChatReply(text="")]
        )
        with self.assertRaises(LLMError) as ctx:
            make_adapter(transport).complete(MESSAGES, tools=FakeTools())
        self.assertEqual(str(ctx.exception), "工具调用后模型仍未返回文本")

    def test_deepseek_error_translated_to_llm_error_with_cause(self) -> None:
        original = DeepSeekError("DeepSeek 网络错误：timeout")
        transport = ScriptedTransport(script=[original])
        with self.assertRaises(LLMError) as ctx:
            make_adapter(transport).complete(MESSAGES)
        self.assertEqual(str(ctx.exception), str(original))
        self.assertIs(ctx.exception.__cause__, original)


class LegacyWrapperTests(unittest.TestCase):
    """llm.complete_with_tools 兼容 wrapper 委托**同一**共享循环（写一次）。"""

    def setUp(self) -> None:
        self.chat = DeepSeekChat(api_key="sk-test-dummy")  # 构造不发网络
        self.transport = ScriptedTransport()
        self.chat.chat = self.transport.chat

    def test_wrapper_delegates_to_shared_run_tool_loop(self) -> None:
        self.transport.script = [tool_call_reply(), tool_call_reply(), tool_call_reply()]
        tools = FakeTools()
        with mock.patch.object(providers, "run_tool_loop", wraps=providers.run_tool_loop) as loop:
            agent = self.chat.complete_with_tools(
                MESSAGES, tools=tools.schemas, execute_tool=tools.execute, max_rounds=3
            )
        loop.assert_called_once()  # 循环体只有一份：wrapper 委托共享实现
        self.assertEqual(agent.tool_rounds, 3)
        self.assertEqual(agent.text, "最终回答")
        self.assertEqual(len(self.transport.calls), 4)
        self.assertIsNone(self.transport.calls[3]["tools"])

    def test_wrapper_empty_reply_keeps_deepseek_error_contract(self) -> None:
        self.transport.script = [ChatReply(text="")]
        with self.assertRaises(DeepSeekError) as ctx:
            self.chat.complete_with_tools(MESSAGES, execute_tool=FakeTools().execute)
        self.assertEqual(str(ctx.exception), "模型没有返回文本")

    def test_wrapper_transport_error_stays_deepseek_error(self) -> None:
        self.transport.script = [DeepSeekError("net down")]
        with self.assertRaises(DeepSeekError):
            self.chat.complete_with_tools(MESSAGES, execute_tool=FakeTools().execute)

    def test_wrapper_requires_execute_tool(self) -> None:
        with self.assertRaises(ValueError):
            self.chat.complete_with_tools(MESSAGES)

    def test_wrapper_without_schemas_passes_none_to_transport(self) -> None:
        agent = self.chat.complete_with_tools(MESSAGES, tools=None, execute_tool=FakeTools().execute)
        self.assertEqual(agent.text, "最终回答")
        self.assertIsNone(self.transport.calls[0]["tools"])


class LazyConstructionTests(unittest.TestCase):
    """懒构造时序 = 原 voice_app.llm() 懒工厂（tickets 02/03 教训）。"""

    def test_construction_without_key_ok_and_model_none(self) -> None:
        with mock.patch.object(llm_module, "ENV_FILES", NO_ENV_FILES), mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(llm_module.KEY_ENV, None)
            adapter = DeepSeekLLM()  # 缺 key：构造不 raise
            self.assertIsNone(adapter.model)

    def test_missing_key_fails_only_at_first_complete(self) -> None:
        with mock.patch.object(llm_module, "ENV_FILES", NO_ENV_FILES), mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(llm_module.KEY_ENV, None)
            adapter = DeepSeekLLM()
            with self.assertRaises(LLMError) as ctx:
                adapter.complete(MESSAGES)
            self.assertIn("没有 API key", str(ctx.exception))
            self.assertIsInstance(ctx.exception.__cause__, DeepSeekError)

    def test_transport_constructed_once_and_reused(self) -> None:
        constructions = 0
        transport = ScriptedTransport()

        def factory():
            nonlocal constructions
            constructions += 1
            return transport

        adapter = DeepSeekLLM(transport_factory=factory)
        adapter.complete(MESSAGES)
        adapter.complete(MESSAGES)
        self.assertEqual(constructions, 1)
        self.assertEqual(len(transport.calls), 2)

    def test_model_none_until_first_complete_then_transport_model(self) -> None:
        adapter = make_adapter(ScriptedTransport())
        self.assertIsNone(adapter.model)  # health 原语义：首次对话前 None
        adapter.complete(MESSAGES)
        self.assertEqual(adapter.model, "scripted-model")


class SearchToolsAdapterTests(unittest.TestCase):
    def test_schemas_are_prompts_tools_and_execute_identity_preserved(self) -> None:
        search = DeepSeekSearch(api_key="")
        tools = SearchTools(search)
        self.assertIs(tools.schemas, prompts.TOOLS)
        self.assertEqual(tools.execute, search.execute_tool)  # bound-method 同一性

    def test_execute_is_total_function_without_key(self) -> None:
        with mock.patch.object(llm_module, "ENV_FILES", NO_ENV_FILES), mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(llm_module.KEY_ENV, None)
            tools = SearchTools(DeepSeekSearch(api_key=""))  # "" 兜底 get_api_key 也为空
            content, sources = tools.execute("web_search", {"query": "x"})
        self.assertIn("工具调用失败", content)  # 缺 key → 错误文本，不 raise、不发网络
        self.assertEqual(sources, [])


class OrchestrationSeamTests(unittest.TestCase):
    """编排经 LLMProvider seam：ScriptedLLM + FakeTools 注入，响应契约不变。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        self.out = base / "out"
        self.out.mkdir()
        self.llm = ScriptedLLM()
        self.tools = FakeTools()
        self._patch = mock.patch.object(voice_app.paths, "OUT_DIR", self.out)
        self._patch.start()
        self.app = voice_app.VoiceApp(
            tts_engine=FakeTTS(), asr_provider=FakeASR(), llm_provider=self.llm, tools=self.tools
        )
        self.app.store = store.ConversationStore(base / "chats", base / "archive")

    def tearDown(self) -> None:
        self._patch.stop()
        self._tmp.cleanup()

    def chat(self, **kw):
        kw.setdefault("web", False)
        kw.setdefault("speak", False)
        kw.setdefault("text", "你好")
        return self.app.chat(**kw)

    def test_web_true_passes_tool_executor_and_budget_3(self) -> None:
        self.chat(web=True)
        call = self.llm.calls[0]
        self.assertIs(call["tools"], self.tools)
        self.assertEqual(call["max_rounds"], 3)
        self.assertEqual(call["messages"][-1], {"role": "user", "content": "你好"})

    def test_web_false_tools_none_single_shot(self) -> None:
        self.chat(web=False)
        call = self.llm.calls[0]
        self.assertIsNone(call["tools"])
        self.assertEqual(call["max_tokens"], 900)
        self.assertEqual(call["temperature"], 0.7)
        self.assertIn("联网工具已关闭", call["messages"][1]["content"])

    def test_response_shape_and_reply_mapping_unchanged(self) -> None:
        sources = [{"title": "t", "url": "https://example.com", "snippet": "s", "date": ""}]
        self.llm.script = [
            Reply(
                text="带来源",
                sources=sources,
                tool_rounds=2,
                model="m-1",
                usage={"total_tokens": 7},
                llm_ms=99.0,
                first_token_ms=42.0,
            )
        ]
        result = self.chat(web=True)
        self.assertEqual(set(result), RESPONSE_KEYS)
        self.assertEqual(result["reply"], "带来源")
        self.assertEqual(result["sources"], sources)
        self.assertEqual(result["tool_rounds"], 2)
        self.assertEqual(result["model"], "m-1")
        self.assertEqual(result["first_token_ms"], 42.0)
        self.assertIsInstance(result["llm_ms"], int)
        self.assertIs(result["web"], True)

    def test_persisted_turn_fields_unchanged(self) -> None:
        self.llm.script = [Reply(text="回答", tool_rounds=1, model="m-1", first_token_ms=None)]
        result = self.chat(web=True)
        assistant = self.app.store.get(result["conversation_id"])["messages"][1]
        self.assertEqual(assistant["text"], "回答")
        self.assertEqual(assistant["tool_rounds"], 1)
        self.assertEqual(assistant["model"], "m-1")
        self.assertIsNone(assistant["first_token_ms"])
        self.assertEqual(assistant["emotion"], "neutral")

    def test_companion_emotion_reuses_complete_max_tokens_8(self) -> None:
        self.llm.script = [Reply(text="回答"), Reply(text="positive")]
        result = self.chat(mode="companion")
        self.assertEqual(result["emotion"], "positive")
        self.assertEqual(len(self.llm.calls), 2)  # 无第二方法：同一 complete 入口
        classify = self.llm.calls[1]
        self.assertEqual(classify["max_tokens"], 8)
        self.assertEqual(classify["temperature"], 0.0)
        self.assertIsNone(classify["tools"])
        self.assertEqual(classify["messages"][-1], {"role": "user", "content": "回答"})

    def test_emotion_error_falls_back_neutral(self) -> None:
        self.llm.script = [Reply(text="回答"), LLMError("分类失败")]
        result = self.chat(mode="companion")
        self.assertEqual(result["reply"], "回答")
        self.assertEqual(result["emotion"], "neutral")

    def test_llm_error_rolls_back_new_conversation(self) -> None:
        self.llm.script = [LLMError("boom")]
        with self.assertRaises(LLMError):
            self.chat(web=True)
        self.assertEqual(list(self.app.store.active_dir.glob("*.json")), [])

    def test_injected_provider_never_constructs_legacy_deepseek_chat(self) -> None:
        def _no_chat(*a, **k):  # pragma: no cover - 触发即失败
            raise AssertionError("注入后不应再构造具体 DeepSeekChat")

        with mock.patch.object(voice_app, "DeepSeekChat", _no_chat):
            result = self.chat(web=True)
        self.assertEqual(result["reply"], "默认回答")
        self.assertIs(self.app.llm_provider(), self.llm)
        self.assertIs(self.app.tools(), self.tools)


class LegacyFallbackTests(unittest.TestCase):
    """expand–contract 兼容期：不注入时 LegacyChatLLM 懒包旧 llm()（ticket 05 删）。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        self.out = base / "out"
        self.out.mkdir()
        self.transport = ScriptedTransport()
        # 真 DeepSeekChat（显式 dummy key，构造不发网络）+ chat 换成脚本 transport：
        # 兜底 web 路径走真 complete_with_tools wrapper → 同一共享循环。
        self.chat_client = DeepSeekChat(api_key="sk-test-dummy")
        self.chat_client.chat = self.transport.chat
        self._patches = [
            mock.patch.object(voice_app, "DeepSeekChat", lambda *a, **k: self.chat_client),
            mock.patch.object(voice_app.paths, "OUT_DIR", self.out),
        ]
        for p in self._patches:
            p.start()
        self.app = voice_app.VoiceApp(tts_engine=FakeTTS(), asr_provider=FakeASR())
        self.app.store = store.ConversationStore(base / "chats", base / "archive")
        # 兜底 SearchTools 包 app.search：置成无 key，工具执行只回填错误文本，
        # 绝不发真实网络请求。
        with mock.patch.object(llm_module, "ENV_FILES", NO_ENV_FILES), mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(llm_module.KEY_ENV, None)
            self.app.search = DeepSeekSearch(api_key="")

    def tearDown(self) -> None:
        for p in reversed(self._patches):
            p.stop()
        self._tmp.cleanup()

    def test_fallback_wraps_legacy_chat_lazily(self) -> None:
        self.assertIsInstance(self.app.llm_provider(), LegacyChatLLM)
        result = self.app.chat(text="你好", web=False, speak=False)
        self.assertEqual(result["reply"], "最终回答")
        self.assertEqual(len(self.transport.calls), 1)

    def test_fallback_web_path_uses_shared_loop_via_wrapper(self) -> None:
        self.transport.script = [tool_call_reply()]
        with mock.patch.object(providers, "run_tool_loop", wraps=providers.run_tool_loop) as loop:
            result = self.app.chat(text="你好", web=True, speak=False)
        loop.assert_called_once()  # 兜底路径也走同一共享循环
        self.assertEqual(result["tool_rounds"], 1)
        self.assertEqual(result["reply"], "最终回答")


class NullAndModuleSetterTests(unittest.TestCase):
    def test_null_llm_fails_fast(self) -> None:
        with self.assertRaises(ProviderNotConfigured):
            NullLLM().complete(MESSAGES)

    def test_module_setter_follows_avatar_sink_pattern(self) -> None:
        original = providers.get_llm()
        self.assertIsInstance(original, NullLLM)
        fake = ScriptedLLM()
        try:
            providers.set_llm(fake)
            self.assertIs(providers.get_llm(), fake)
        finally:
            providers.set_llm(original)


class CompositionRootTests(unittest.TestCase):
    """组合根契约：构造 adapter 不构造 DeepSeekChat（缺 key 语义保持）。"""

    def test_app_injects_deepseek_llm_and_search_tools_without_eager_transport(self) -> None:
        import server

        with mock.patch.object(server, "APP", None), mock.patch.object(
            server, "make_engine", return_value=FakeTTS()
        ), mock.patch.object(server, "SherpaASR", return_value=FakeASR()):
            app = server.app()
            self.assertIsInstance(app.llm_provider(), DeepSeekLLM)
            self.assertIsInstance(app.tools(), SearchTools)
            self.assertIsNone(app.llm_provider().model)  # transport 未构造
            status = app.status()
            self.assertTrue(status["ok"])
            self.assertIsNone(status["model"])

    def test_missing_key_app_and_health_ok_failure_only_at_chat(self) -> None:
        import server

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            with mock.patch.object(server, "APP", None), mock.patch.object(
                server, "make_engine", return_value=FakeTTS()
            ), mock.patch.object(server, "SherpaASR", return_value=FakeASR()), mock.patch.object(
                llm_module, "ENV_FILES", NO_ENV_FILES
            ), mock.patch.dict(os.environ, {}, clear=False), mock.patch.object(
                voice_app.paths, "OUT_DIR", base / "out"
            ):
                os.environ.pop(llm_module.KEY_ENV, None)
                app = server.app()  # 缺 key：组合根不 raise
                app.store = store.ConversationStore(base / "chats", base / "archive")
                status = app.status()
                self.assertTrue(status["ok"])
                self.assertFalse(status["api_key"])
                self.assertIsNone(status["model"])
                with self.assertRaises(LLMError):
                    app.chat(text="你好", web=False, speak=False)  # 失败只在首次对话
                self.assertEqual(list(app.store.active_dir.glob("*.json")), [])  # rollback


if __name__ == "__main__":
    unittest.main()
