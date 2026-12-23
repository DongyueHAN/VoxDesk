"""voice_app.chat 的 **seam 编排测试**（ticket 05 contract）。

取代临时特征化测试 `test_chat_characterization.py`（replace-don't-layer）：
不再 monkeypatch 任何具体模型类，全部依赖经 **Provider 接口**注入——
`ScriptedLLM`（LLMProvider）、`FakeTools`（ToolExecutor）、`FakeTTS`
（TTSEngine）、`FakeASR`（ASRProvider）。**接口即测试面**（ADR-0012）：
只断言可观察行为——响应 dict、存储落盘、rollback、emotion 兜底、
TTS 失败不丢文本、web/no-web 分叉、409/413、avatar 旁路。

contract 新增面：未注入 → Null fail-fast（ProviderNotConfigured）；
模块级 setter（AvatarSink 范式）；voice_app 无具体模型 import；
web=True 经真共享循环（DeepSeekLLM + ScriptedTransport + FakeTools）。

A5（编译注入）**计划内契约变更**：首条 system 不再直接等于
`prompts.system_prompt(mode)`，而是 `promotion.compile_current(mode)` 的稳定
前缀（默认状态 = `【Persona】\n` + 原基线）。SetUp 注入临时 `PromotionStore`
（同一临时 SQLite），系统断言随之改为编译文本。

store 用临时目录（injectable paths，仿 test_kb / test_memory prior art），
不接真模型、不发网络请求。

跑法（仓库根）：
    & 'D:\\VoxDesk\\demo\\.venv\\Scripts\\python.exe' -m unittest discover -s tests -v
"""

from __future__ import annotations

import json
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

import avatar  # noqa: E402
import events  # noqa: E402
import paths  # noqa: E402
import promote  # noqa: E402
import providers  # noqa: E402
import store  # noqa: E402
import voice_app  # noqa: E402
from llm import ChatReply  # noqa: E402
from providers import (  # noqa: E402
    DeepSeekLLM,
    LLMError,
    ProviderNotConfigured,
    Reply,
    Transcript,
)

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
    "usage",
    "emotion",
    "emotion_ms",
    "web",
    "mode",
}

PCM_1S = b"\x00\x00" * 1600  # 1s 16k 单声道 PCM16 静音


class ScriptedLLM:
    """LLMProvider fake：canned Reply（或 Exception），记录 complete 调用。"""

    def __init__(self, script=None) -> None:
        self.calls: list[dict] = []
        self.script = list(script or [])
        self.default = Reply(text="默认回答", model="fake-model")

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
    """ToolExecutor fake：canned (content, sources)，记录调用。"""

    def __init__(self, content="工具结果", sources=None) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.content = content
        self.sources = (
            sources
            if sources is not None
            else [{"title": "t", "url": "https://example.com", "snippet": "s", "date": ""}]
        )
        self._schemas = [{"type": "function", "function": {"name": "web_search"}}]

    @property
    def schemas(self) -> list[dict]:
        return self._schemas

    def execute(self, name: str, arguments: dict):
        self.calls.append((name, arguments))
        return self.content, list(self.sources)


class FakeTTS:
    """TTSEngine fake：synth 写假 WAV 文件，记录调用；可注入异常。"""

    signature = "fake|chat-orchestration|rate=0"

    def __init__(self) -> None:
        self.calls: list[tuple[str, Path]] = []
        self.error: Exception | None = None

    def voices(self) -> list[str]:
        return ["fake-voice"]

    def synth(self, text: str, out_path) -> None:
        self.calls.append((text, Path(out_path)))
        if self.error is not None:
            raise self.error
        Path(out_path).write_bytes(b"RIFF-fake-wav")


class FakeASR:
    """ASRProvider fake：scripted Transcript；chat 链路不应触发。"""

    def __init__(self) -> None:
        self.calls: list[bytes] = []
        self.transcript = Transcript(text="你好", audio_s=1.0, first_char_ms=42.0, total_ms=123.4)

    def transcribe(self, pcm16: bytes) -> Transcript:
        self.calls.append(bytes(pcm16))
        return self.transcript


class ScriptedTransport:
    """内部 seam fake（单轮 chat 脚本）：只给"真共享循环"编排用例用。"""

    model = "scripted-model"

    def __init__(self, script=None) -> None:
        self.calls: list[dict] = []
        self.script = list(script or [])
        self.default = ChatReply(text="最终回答", model=self.model)

    def chat(self, messages, *, tools=None, max_tokens=900, temperature=0.7):
        self.calls.append({"messages": messages, "tools": tools})
        item = self.script.pop(0) if self.script else self.default
        if isinstance(item, Exception):
            raise item
        return item


def tool_call_reply(call_id="c1", name="web_search", arguments='{"query": "now"}'):
    return ChatReply(
        text="",
        tool_calls=[
            {"id": call_id, "type": "function", "function": {"name": name, "arguments": arguments}}
        ],
        model="scripted-model",
    )


class RecordingSink:
    def __init__(self, frames: list) -> None:
        self.frames = frames

    def drive(self, frame) -> None:
        self.frames.append((frame.text, frame.emotion))


class RaisingSink:
    def drive(self, frame) -> None:
        raise RuntimeError("avatar down")


class OrchestrationCase(unittest.TestCase):
    """每个用例：临时 store/out 目录 + 四个 fake 经 Provider seam 注入。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        self.out = base / "out"
        self.out.mkdir()
        self.llm = ScriptedLLM()
        self.tools = FakeTools()
        self.tts = FakeTTS()
        self.asr = FakeASR()
        self._patches = [
            mock.patch.object(voice_app.paths, "OUT_DIR", self.out),
            # A5：system 首条是编译前缀；默认 path 落到临时库，避免懒建仓库 data/events.db。
            mock.patch.object(paths, "EVENTS_DB", base / "events.db"),
            mock.patch.dict(os.environ, {}, clear=False),
        ]
        for p in self._patches:
            p.start()
        os.environ.pop("VOXDESK_AVATAR_DEBUG", None)
        # A1：事件库是聊天旁路，注入临时库 → 既有用例也不碰仓库 data/。
        self.event_store = events.EventStore(base / "events.db")
        # A5：晋升库与事件库同一 SQLite 文件（ADR-0001）；默认状态编译文本 =
        # `【Persona】\n + prompts 基线`，行为基线不漂。
        self.promotion = promote.PromotionStore(base / "events.db")
        self.app = voice_app.VoiceApp(
            tts_engine=self.tts,
            asr_provider=self.asr,
            llm_provider=self.llm,
            tools=self.tools,
            event_store=self.event_store,
            promotion=self.promotion,
        )
        self.app.store = store.ConversationStore(base / "chats", base / "archive")
        self.frames: list = []
        avatar.set_sink(RecordingSink(self.frames))

    def tearDown(self) -> None:
        avatar.set_sink(avatar.NullAvatar())
        self.promotion.close()
        self.event_store.close()
        for p in reversed(self._patches):
            p.stop()
        self._tmp.cleanup()

    def chat(self, **kw):
        kw.setdefault("web", False)
        kw.setdefault("speak", False)
        kw.setdefault("text", "你好")
        return self.app.chat(**kw)

    def active_files(self) -> list[Path]:
        return list(self.app.store.active_dir.glob("*.json"))


class ResponseShapeTests(OrchestrationCase):
    def test_no_web_response_fields_and_values(self) -> None:
        self.llm.script = [Reply(text="你好！", model="fake-model", usage={"total_tokens": 5})]
        result = self.chat(text="你好", web=False, speak=False, mode="general")
        self.assertEqual(set(result), RESPONSE_KEYS)
        self.assertEqual(result["reply"], "你好！")
        self.assertEqual(result["sources"], [])
        self.assertIsNone(result["audio"])
        self.assertEqual(result["tts_ms"], 0.0)
        self.assertIsNone(result["tts_error"])
        self.assertIsInstance(result["llm_ms"], int)
        self.assertGreaterEqual(result["llm_ms"], 0)
        self.assertIsNone(result["first_token_ms"])
        self.assertEqual(result["tool_rounds"], 0)
        self.assertEqual(result["model"], "fake-model")
        self.assertEqual(result["usage"], {"total_tokens": 5})  # C2：归一化 usage 透出
        self.assertEqual(result["emotion"], "neutral")
        self.assertEqual(result["emotion_ms"], 0.0)
        self.assertIs(result["web"], False)
        self.assertEqual(result["mode"], "general")
        self.assertEqual(result["conversation_id"], self.app.store.list()["items"][0]["id"])

    def test_no_web_sends_closed_web_system_notice(self) -> None:
        self.chat(web=False)
        msgs = self.llm.calls[0]["messages"]
        self.assertEqual(
            msgs[0], {"role": "system", "content": self.promotion.compile_current("general")}
        )
        self.assertEqual(msgs[1]["role"], "system")
        self.assertIn("联网工具已关闭", msgs[1]["content"])
        self.assertEqual(msgs[2], {"role": "user", "content": "你好"})
        self.assertEqual(len(msgs), 3)
        # 契约变更（code-review 修复）：web=False 不再传 tools=None，而是过滤视图——
        # 本地工具（recall/read_skill）恒在，web 工具被过滤；FakeTools 只有 web_search，
        # 所以过滤后 schemas 为空。
        tools = self.llm.calls[0]["tools"]
        self.assertIsInstance(tools, providers.FilteredToolExecutor)
        self.assertEqual(tools.schemas, [])

    def test_web_passes_injected_tool_executor_with_budget_3(self) -> None:
        sources = [{"title": "t", "url": "https://example.com", "snippet": "s", "date": ""}]
        self.llm.script = [
            Reply(text="带来源", sources=sources, tool_rounds=2, first_token_ms=42.0, model="fake-model")
        ]
        result = self.chat(web=True)
        self.assertEqual(result["reply"], "带来源")
        self.assertEqual(result["sources"], sources)
        self.assertEqual(result["tool_rounds"], 2)
        self.assertEqual(result["first_token_ms"], 42.0)
        self.assertIs(result["web"], True)
        call = self.llm.calls[0]
        self.assertIs(call["tools"], self.tools)  # 注入的 ToolExecutor 原样过 seam
        self.assertEqual(call["max_rounds"], 3)
        msgs = call["messages"]
        self.assertEqual(
            msgs[0], {"role": "system", "content": self.promotion.compile_current("general")}
        )
        self.assertEqual(msgs[-1], {"role": "user", "content": "你好"})
        self.assertEqual(len(msgs), 2)  # web=True 不加“联网关闭”提示

    def test_persisted_turn_fields(self) -> None:
        self.llm.script = [Reply(text="回答", model="fake-model")]
        result = self.chat(text="  你好  ", source="mic", asr_ms=12.6, speak=True)
        data = self.app.store.get(result["conversation_id"])
        self.assertEqual(data["title"], "你好")
        user, assistant = data["messages"]
        self.assertEqual(user["role"], "user")
        self.assertEqual(user["text"], "你好")  # strip 后存储
        self.assertEqual(user["source"], "mic")
        self.assertEqual(user["asr_ms"], 13)  # round(asr_ms)
        self.assertIn("created_at", user)
        self.assertEqual(assistant["role"], "assistant")
        self.assertEqual(assistant["text"], "回答")
        self.assertEqual(assistant["sources"], [])
        self.assertEqual(assistant["tool_rounds"], 0)
        self.assertIs(assistant["tts"], True)
        self.assertEqual(assistant["model"], "fake-model")
        self.assertIsNone(assistant["first_token_ms"])
        self.assertIsInstance(assistant["llm_ms"], int)
        self.assertEqual(assistant["emotion"], "neutral")
        self.assertEqual(assistant["created_at"], user["created_at"])

    def test_invalid_source_and_mode_fall_back(self) -> None:
        result = self.chat(source="bogus", mode="weird", asr_ms=None)
        self.assertEqual(result["mode"], "general")
        user = self.app.store.get(result["conversation_id"])["messages"][0]
        self.assertEqual(user["source"], "text")
        self.assertEqual(user["asr_ms"], 0)

    def test_empty_or_overlong_text_rejected_before_create(self) -> None:
        with self.assertRaises(ValueError):
            self.chat(text="   ")
        with self.assertRaises(ValueError):
            self.chat(text="字" * (voice_app.MAX_TEXT_CHARS + 1))
        self.assertEqual(self.active_files(), [])
        self.assertEqual(self.llm.calls, [])


class ConversationTests(OrchestrationCase):
    def test_existing_conversation_mode_wins_and_history_reused(self) -> None:
        cid = self.app.store.create(mode="companion")["id"]
        first = self.chat(conversation_id=cid, mode="general", web=True, text="第一问")
        self.assertEqual(first["mode"], "companion")
        self.assertEqual(
            self.llm.calls[0]["messages"][0]["content"],
            self.promotion.compile_current("companion"),
        )
        self.chat(conversation_id=cid, web=True, text="第二问")
        # 陪伴模式的 emotion 分类复用同一 complete 入口（tools=None），
        # 与回答调用交错；按 tools 过滤出 web 回答调用。
        answer_calls = [c for c in self.llm.calls if c["tools"] is not None]
        msgs = answer_calls[1]["messages"]
        self.assertEqual(
            [(m["role"], m.get("content")) for m in msgs],
            [
                ("system", self.promotion.compile_current("companion")),
                ("user", "第一问"),
                ("assistant", "默认回答"),
                ("user", "第二问"),
            ],
        )

    def test_new_conversation_rollback_on_llm_error(self) -> None:
        self.llm.script = [LLMError("boom")]
        with self.assertRaises(LLMError):
            self.chat(web=True)
        self.assertEqual(self.active_files(), [])
        self.assertEqual(self.frames, [])

    def test_new_conversation_rollback_on_empty_reply_via_shared_loop(self) -> None:
        # 真 DeepSeekLLM adapter + 脚本 transport（仍经 LLMProvider seam 注入）：
        # 空回复由共享循环抛 LLMError，编排 rollback。
        transport = ScriptedTransport(script=[ChatReply(text="")])
        self.app._llm_provider = DeepSeekLLM(transport_factory=lambda: transport)
        with self.assertRaises(LLMError):
            self.chat(web=False)
        self.assertEqual(self.active_files(), [])

    def test_existing_empty_conversation_also_rolled_back(self) -> None:
        cid = self.app.store.create()["id"]  # POST /api/chats 先建的空会话
        self.llm.script = [LLMError("boom")]
        with self.assertRaises(LLMError):
            self.chat(conversation_id=cid, web=True)
        self.assertEqual(self.active_files(), [])

    def test_existing_conversation_with_history_survives_llm_error(self) -> None:
        result = self.chat(text="第一问")
        cid = result["conversation_id"]
        self.llm.script = [LLMError("第二次失败")]
        with self.assertRaises(LLMError):
            self.chat(conversation_id=cid, text="第二问")
        data = self.app.store.get(cid)
        self.assertEqual(len(data["messages"]), 2)
        self.assertEqual(data["messages"][0]["text"], "第一问")

    def test_unknown_conversation_raises_not_found(self) -> None:
        with self.assertRaises(store.ChatNotFound):
            self.chat(conversation_id="0" * 32)
        self.assertEqual(self.llm.calls, [])


class CapacityGuardTests(OrchestrationCase):
    def test_active_limit_409_before_model(self) -> None:
        for _ in range(store.MAX_ACTIVE):
            self.app.store.create()
        with self.assertRaises(store.ChatLimit) as ctx:
            self.chat()
        self.assertEqual(ctx.exception.status, 409)
        self.assertEqual(self.llm.calls, [])

    def test_chat_full_413_before_model_and_no_append(self) -> None:
        cid = self.app.store.create()["id"]
        padding = "x" * 1_030_000  # 文件 ~1.03MB；+24000 守卫余量后超 1MB
        self.app.store.append_turns(
            cid,
            {"role": "user", "text": padding},
            {"role": "assistant", "text": "ok"},
        )
        with self.assertRaises(store.ChatFull) as ctx:
            self.chat(conversation_id=cid)
        self.assertEqual(ctx.exception.status, 413)
        self.assertEqual(self.llm.calls, [])
        self.assertEqual(len(self.app.store.get(cid)["messages"]), 2)


class EmotionTests(OrchestrationCase):
    def test_companion_classifies_emotion_and_avatar_frame_normalized(self) -> None:
        self.llm.script = [Reply(text="回答"), Reply(text="positive")]
        result = self.chat(mode="companion")
        self.assertEqual(result["emotion"], "positive")
        self.assertGreaterEqual(result["emotion_ms"], 0.0)
        self.assertEqual(len(self.llm.calls), 2)
        classify = self.llm.calls[1]
        self.assertEqual(classify["max_tokens"], 8)
        self.assertEqual(classify["temperature"], 0.0)
        self.assertIsNone(classify["tools"])
        self.assertEqual(classify["messages"][-1], {"role": "user", "content": "回答"})
        # 现状 quirk：avatar.emit 只认 EMOTIONS(neutral/happy/...)，"positive"
        # 不在其中 → 帧里被归一成 neutral；响应 dict 仍保留 "positive"。
        # （emotion 词表统一是加深候选 #5，本票不动。）
        self.assertEqual(self.frames, [("回答", "neutral")])

    def test_emotion_classifier_error_falls_back_neutral(self) -> None:
        self.llm.script = [Reply(text="回答"), LLMError("分类失败")]
        result = self.chat(mode="companion")
        self.assertEqual(result["reply"], "回答")
        self.assertEqual(result["emotion"], "neutral")
        self.assertEqual(self.frames, [("回答", "neutral")])

    def test_emotion_unrecognized_label_falls_back_neutral(self) -> None:
        self.llm.script = [Reply(text="回答"), Reply(text="banana")]
        result = self.chat(mode="companion")
        self.assertEqual(result["emotion"], "neutral")

    def test_general_mode_skips_classifier(self) -> None:
        result = self.chat(mode="general")
        self.assertEqual(result["emotion"], "neutral")
        self.assertEqual(result["emotion_ms"], 0.0)
        self.assertEqual(len(self.llm.calls), 1)

    def test_avatar_failure_does_not_break_chat(self) -> None:
        avatar.set_sink(RaisingSink())
        result = self.chat(mode="companion")
        self.assertEqual(result["reply"], "默认回答")


class SpeakTests(OrchestrationCase):
    def test_speak_true_synthesizes_cleaned_text_to_wav(self) -> None:
        self.llm.script = [Reply(text="**你好**`世界`")]
        result = self.chat(speak=True)
        self.assertEqual(len(self.tts.calls), 1)
        spoken, path = self.tts.calls[0]
        self.assertEqual(spoken, "你好世界")  # clean_for_tts 去 Markdown
        self.assertEqual(result["audio"], path.name)
        self.assertTrue(path.name.endswith(".wav"))
        self.assertTrue(path.exists())
        self.assertEqual(path.parent, self.out)
        self.assertIsNone(result["tts_error"])
        self.assertGreaterEqual(result["tts_ms"], 0.0)
        assistant = self.app.store.get(result["conversation_id"])["messages"][1]
        self.assertIs(assistant["tts"], True)

    def test_tts_failure_keeps_text_and_persists_turn(self) -> None:
        self.tts.error = RuntimeError("engine down")
        result = self.chat(speak=True)
        self.assertEqual(result["reply"], "默认回答")
        self.assertIsNone(result["audio"])
        self.assertEqual(result["tts_error"], "RuntimeError: engine down")
        self.assertEqual(result["tts_ms"], 0.0)
        data = self.app.store.get(result["conversation_id"])
        self.assertEqual(len(data["messages"]), 2)
        self.assertEqual(data["messages"][1]["text"], "默认回答")

    def test_speak_false_skips_tts(self) -> None:
        result = self.chat(speak=False)
        self.assertEqual(self.tts.calls, [])
        self.assertIsNone(result["audio"])
        self.assertEqual(result["tts_ms"], 0.0)
        self.assertIsNone(result["tts_error"])

    def test_unspeakable_text_reports_tts_error_not_crash(self) -> None:
        self.llm.script = [Reply(text="```code only```")]
        result = self.chat(speak=True)
        self.assertEqual(result["reply"], "```code only```")
        self.assertIsNone(result["audio"])
        self.assertEqual(result["tts_error"], "ValueError: 可朗读文本为空")
        self.assertEqual(self.tts.calls, [])


class ImplicitCorrectionTests(OrchestrationCase):
    """M1 用户故事 1：聊天消息里的隐式纠正 → learning 信号（不改本轮回复）。"""

    def test_correction_message_records_learning_signal_after_persist(self):
        first = self.chat(text="给我三个提高睡眠质量的建议", web=False)
        conversation_id = first["conversation_id"]
        second = self.chat(
            conversation_id=conversation_id,
            text="别用列表。再给我三个提高睡眠质量的建议。",
            web=False,
        )
        # 隐式信号不改变本轮回复内容：仍是 fake LLM 的默认回答。
        self.assertEqual(second["reply"], "默认回答")

        signals = self.event_store.list_events("signal")
        self.assertEqual(len(signals), 1)
        event = signals[0]
        self.assertEqual(event["conversation_id"], conversation_id)
        payload = event["payload"]
        self.assertEqual(payload["signal_type"], "implicit_correction")
        self.assertEqual(payload["text"], "别用列表")
        self.assertTrue(payload["learning"])
        self.assertTrue(payload["needs_classification"])
        self.assertTrue(payload["implicit"])
        self.assertEqual(payload["facets"], [])
        # 回答定位指向**前一条** assistant 回答（本轮回复落库后记录）。
        self.assertEqual(payload["answer"]["response_index"], 1)
        messages = self.app.store.get(conversation_id)["messages"]
        self.assertEqual(messages[1]["role"], "assistant")
        self.assertEqual(payload["answer"]["created_at"], messages[1]["created_at"])

    def test_first_round_correction_records_signal_without_locator(self):
        result = self.chat(text="别用列表，给我三个建议", web=False)
        self.assertEqual(result["reply"], "默认回答")
        signals = self.event_store.list_events("signal")
        self.assertEqual(len(signals), 1)
        self.assertIsNone(signals[0]["payload"]["answer"])

    def test_non_correction_message_records_no_signal(self):
        self.chat(text="你好", web=False)
        self.chat(text="给我三个建议", web=False)
        self.assertEqual(self.event_store.list_events("signal"), [])

    def test_signal_failure_does_not_break_chat(self):
        # 事件库坏掉时隐式信号是旁路：聊天照常，只打印告警。
        from contextlib import redirect_stdout
        from io import StringIO

        class BrokenEvents:
            def append_event(self, *args, **kwargs):
                raise RuntimeError("事件库坏了")

            def list_events(self, *args, **kwargs):
                return []

            def append_message(self, *args, **kwargs):
                raise RuntimeError("事件库坏了")

        out = StringIO()
        self.app._event_store = BrokenEvents()  # noqa: SLF001 - 模拟旁路失败
        with redirect_stdout(out):
            result = self.chat(text="别用列表", web=False)
        self.assertEqual(result["reply"], "默认回答")
        self.assertIn("隐式纠正信号记录失败", out.getvalue())


class ImplicitThresholdTurnTests(OrchestrationCase):
    """M1 用户故事 1 的轮次行为：轮 1/2 记信号，轮 3 起 system 前缀含新规则。

    fake LLM 驱动（分类调用与回答调用共用一个 ScriptedLLM，分类调用是
    max_tokens=400 的窄调用）；真实模型链路由 golden 证据覆盖。阈值与晋升语义
    在 tests/test_promote.py::ImplicitThresholdTests 单测，这里只钉「轮次 + 前缀
    注入 + 重启持久」的编排行为。
    """

    FORMAT_JSON = json.dumps(
        [{"facet": "format",
          "suggested_text": "回答不要使用列表、编号或分条，改用连贯的自然段落。",
          "confidence": 0.9}],
        ensure_ascii=False,
    )

    def answer_call(self) -> dict:
        """最近一次回答调用（分类窄调用 max_tokens=400，回答调用是默认 900）。"""
        answers = [call for call in self.llm.calls if call["max_tokens"] == 900]
        return answers[-1]

    def system_prefix(self, call: dict) -> str:
        return call["messages"][0]["content"]

    def test_rule_applied_from_third_round_and_survives_restart(self):
        # 轮 1：「别用列表」但还没有上一条回答 → 记信号 1（answer=null）。
        first = self.chat(text="别用列表，给我三个建议", web=False)
        cid = first["conversation_id"]
        self.assertNotIn("【规约】", self.system_prefix(self.llm.calls[0]))
        self.assertEqual(len(self.event_store.list_events("signal")), 1)

        # 轮 2：分类信号 1（1 条 < 阈值 2）→ 本轮回复**仍无规则**；记信号 2。
        self.llm.script = [
            Reply(text=self.FORMAT_JSON, model="fake-model"),
            Reply(text="1. 第一点\n2. 第二点", model="fake-model"),
        ]
        self.chat(conversation_id=cid, text="别用列表，再给我三个建议", web=False)
        self.assertNotIn("【规约】", self.system_prefix(self.answer_call()))
        self.assertEqual(len(self.event_store.list_events("signal")), 2)

        # 轮 3：开头晋升（信号 1+2 同 facet 达阈值）→ 本轮 system 前缀含新规则。
        self.llm.script = [
            Reply(text=self.FORMAT_JSON, model="fake-model"),
            Reply(text="建议固定作息，白天多运动，睡前少看手机。", model="fake-model"),
        ]
        third = self.chat(conversation_id=cid, text="再给我三个建议", web=False)
        prefix = self.system_prefix(self.answer_call())
        self.assertIn("【规约】", prefix)
        self.assertIn("不要使用列表", prefix)
        self.assertIn("行内序号", prefix)  # 可执行规则兜底：也禁止行内序号枚举
        self.assertNotIn("【规约】", third["reply"])  # 规则只进 system，不进回答正文
        self.assertEqual(len(self.promotion.list_versions()), 2)  # initial + 阈值晋升

        # 模拟重启：同一条 SQLite 重新打开 + 新 VoiceApp（同一会话存储）。
        db = Path(self._tmp.name) / "events.db"
        self.promotion.close()
        self.event_store.close()
        event_store2 = events.EventStore(db)
        promotion2 = promote.PromotionStore(db)
        try:
            llm2 = ScriptedLLM(script=[Reply(text="简短回答。", model="fake-model")])
            app2 = voice_app.VoiceApp(
                llm_provider=llm2,
                event_store=event_store2,
                promotion=promotion2,
            )
            app2.store = self.app.store
            app2.chat(conversation_id=cid, text="再给我一个建议", web=False, speak=False)
        finally:
            promotion2.close()
            event_store2.close()
        self.assertEqual(len(llm2.calls), 1)  # 无 pending：不调分类模型
        self.assertIn("【规约】", llm2.calls[0]["messages"][0]["content"])
        self.assertIn("不要使用列表", llm2.calls[0]["messages"][0]["content"])

    def test_no_pending_implicit_signals_does_not_call_the_model_extra(self):
        self.chat(text="你好", web=False)
        self.assertEqual(len(self.llm.calls), 1)  # 只有回答调用，无分类调用
        self.assertEqual(self.event_store.list_events("signal"), [])

    def test_implicit_promotion_failure_does_not_break_chat(self):
        class BrokenPromotion:
            def promote(self, *args, **kwargs):
                raise RuntimeError("晋升库坏了")

        app = voice_app.VoiceApp(
            llm_provider=ScriptedLLM(script=[Reply(text="照常回答")]),
            event_store=self.event_store,
            promotion=BrokenPromotion(),
        )
        app.store = self.app.store
        from contextlib import redirect_stdout
        from io import StringIO

        out = StringIO()
        with redirect_stdout(out):
            result = app.chat(text="别用列表", web=False, speak=False)
        self.assertEqual(result["reply"], "照常回答")
        self.assertIn("隐式阈值晋升失败", out.getvalue())


class ToolBoundaryTests(OrchestrationCase):
    """工具可用性边界（code-review 修复）：web 开关只过滤联网工具。

    M1 验收 3 / A7：关掉联网（web=False）后 `recall` 与 `read_skill` 仍可用；
    `web_search` / `web_fetch` 随 web 开关过滤。工具链用真实组合器
    （RecallToolExecutor + SkillsToolExecutor）+ fake 内层（不出网）。
    """

    def build_chain(self, *, with_recall: bool = True):
        from recall import RecallToolExecutor
        from recall_gateway import RecallGateway
        from skills import SkillStore, SkillsToolExecutor

        inner = FakeTools()  # schemas 只有 web_search（模拟组合根里的 SearchTools）
        chain = inner
        if with_recall:
            chain = RecallToolExecutor(chain, gateway=RecallGateway(self.app.memory(), mode="tool"))
        return SkillsToolExecutor(chain, SkillStore(Path(self._tmp.name) / "skills"))

    @staticmethod
    def tool_names(executor) -> list[str]:
        return [schema["function"]["name"] for schema in executor.schemas]

    def test_web_false_keeps_local_tools_and_filters_web_tools(self) -> None:
        self.app._tools = self.build_chain()  # noqa: SLF001 - 测试注入
        self.chat(web=False)
        tools = self.llm.calls[0]["tools"]
        self.assertIsInstance(tools, providers.FilteredToolExecutor)
        self.assertEqual(self.tool_names(tools), ["recall", "read_skill"])

    def test_web_true_keeps_all_tools(self) -> None:
        chain = self.build_chain()
        self.app._tools = chain  # noqa: SLF001
        self.chat(web=True)
        tools = self.llm.calls[0]["tools"]
        self.assertIs(tools, chain)  # web=True 原样过 seam（既有注入契约不变）
        self.assertEqual(self.tool_names(tools), ["web_search", "recall", "read_skill"])

    def test_recall_off_has_only_local_skill_tool(self) -> None:
        self.app._tools = self.build_chain(with_recall=False)  # noqa: SLF001
        self.chat(web=False)
        self.assertEqual(self.tool_names(self.llm.calls[0]["tools"]), ["read_skill"])

    def test_filtered_view_does_not_forward_web_tool_calls(self) -> None:
        view = providers.filter_tools_for_web(self.build_chain(), web=False)
        content, sources = view.execute("web_search", {"query": "now"})
        self.assertEqual(sources, [])
        self.assertIn("不可用", content)
        self.assertIn("联网工具已关闭", content)
        # 本地工具照常委托：未知技能是 read_skill 自己的诚实文案。
        content, _ = view.execute("read_skill", {"name": "不存在"})
        self.assertIn("没有找到技能", content)

    def test_filtered_view_schemas_do_not_mutate_inner(self) -> None:
        chain = self.build_chain()
        before = [schema["function"]["name"] for schema in chain.schemas]
        providers.filter_tools_for_web(chain, web=False).schemas
        self.assertEqual([schema["function"]["name"] for schema in chain.schemas], before)


class ClaudeTemplateDegradeTests(OrchestrationCase):
    """code-review D：claude 模板下 web=True 也能聊（工具轮降级单轮 + 告警）。"""

    def test_web_chat_with_claude_transport_returns_text_without_tools(self) -> None:
        class ClaudeLikeTransport:
            supports_tools = False
            model = "claude-like"

            def __init__(self) -> None:
                self.calls: list[dict] = []

            def chat(self, messages, *, tools=None, max_tokens=900, temperature=0.7):
                self.calls.append({"tools": tools, "messages": messages})
                if tools:
                    raise AssertionError("claude 模板不应带工具请求")
                return ChatReply(text="Claude 回答", model="claude-like")

        transport = ClaudeLikeTransport()
        self.app._llm_provider = DeepSeekLLM(transport_factory=lambda: transport)  # noqa: SLF001
        from contextlib import redirect_stdout
        from io import StringIO

        out = StringIO()
        with redirect_stdout(out):
            result = self.chat(web=True)
        self.assertEqual(result["reply"], "Claude 回答")
        self.assertEqual(result["sources"], [])
        self.assertEqual(result["tool_rounds"], 0)
        self.assertIn("claude 模板 v1 不支持工具调用", out.getvalue())
        self.assertEqual(len(transport.calls), 1)
        self.assertIsNone(transport.calls[0]["tools"])


class ContractTests(OrchestrationCase):
    """ticket 05 contract：只依赖抽象；未注入 → Null fail-fast。"""

    def test_voice_app_has_no_concrete_model_imports(self) -> None:
        for name in ("PiperEngine", "StreamingASR", "DeepSeekChat"):
            self.assertFalse(hasattr(voice_app, name), f"voice_app 不应再 import {name}")
        # code-review 修复：llm_provider() 更名 llm()（与 asr()/tts()/tools()
        # 命名一致）。llm() 现在是 seam 访问器而非旧懒工厂——未注入返回
        # 模块 Null 默认，不自建任何具体模型。
        self.assertFalse(
            hasattr(voice_app.VoiceApp, "llm_provider"), "llm_provider() 应已更名 llm()"
        )
        app = voice_app.VoiceApp()
        self.assertIsInstance(app.llm(), providers.NullLLM)

    def test_uninjected_providers_fail_fast_and_roll_back(self) -> None:
        # A5：system 前缀来自注入的晋升库；这里只测 provider 注入面，
        # 晋升/事件库仍用临时实例（不写仓库 data/、不泄漏 SQLite 连接）。
        app = voice_app.VoiceApp(event_store=self.event_store, promotion=self.promotion)
        app.store = self.app.store
        with self.assertRaises(ProviderNotConfigured):
            app.chat(text="你好", web=False, speak=False)
        self.assertEqual(self.active_files(), [])  # 新会话 rollback
        with self.assertRaises(ProviderNotConfigured):
            app.transcribe(PCM_1S)
        with self.assertRaises(ProviderNotConfigured):
            app.synth_wav("你好")

    def test_module_setter_injection_used_when_not_constructor_injected(self) -> None:
        scripted = ScriptedLLM(script=[Reply(text="模块注入回答", model="m-set")])
        original = providers.get_llm()
        try:
            providers.set_llm(scripted)
            app = voice_app.VoiceApp(  # 构造器不注入 LLM → 走模块 getter
                event_store=self.event_store, promotion=self.promotion
            )
            app.store = self.app.store
            result = app.chat(text="你好", web=False, speak=False)
            self.assertEqual(result["reply"], "模块注入回答")
            self.assertEqual(result["model"], "m-set")
        finally:
            providers.set_llm(original)

    def test_web_true_end_to_end_through_shared_loop(self) -> None:
        # LLMProvider seam 注入真 DeepSeekLLM adapter（脚本 transport），
        # ToolExecutor seam 注入 FakeTools：共享 ≤3 轮循环产生可观察响应。
        transport = ScriptedTransport(script=[tool_call_reply(), tool_call_reply()])
        self.app._llm_provider = DeepSeekLLM(transport_factory=lambda: transport)
        result = self.chat(web=True)
        self.assertEqual(result["reply"], "最终回答")
        self.assertEqual(result["tool_rounds"], 2)
        self.assertEqual(len(result["sources"]), 1)  # 两轮同 URL 去重
        self.assertEqual(result["sources"][0]["url"], "https://example.com")
        self.assertEqual(len(self.tools.calls), 2)
        self.assertEqual(self.tools.calls[0], ("web_search", {"query": "now"}))
        self.assertEqual(len(transport.calls), 3)  # 2 工具轮 + 1 收尾（提前收尾仍带 schema）
        for call in transport.calls:
            self.assertEqual(call["tools"], self.tools.schemas)
        assistant = self.app.store.get(result["conversation_id"])["messages"][1]
        self.assertEqual(assistant["tool_rounds"], 2)
        self.assertEqual(assistant["sources"], result["sources"])


if __name__ == "__main__":
    unittest.main()
