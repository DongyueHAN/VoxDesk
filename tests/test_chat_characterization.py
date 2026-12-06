"""voice_app.chat 的**临时特征化测试**（characterization tests，ticket 01 prefactor）。

目的：在分解 chat god-method 之前钉死当前外部行为（响应字段、rollback、
emotion 兜底、TTS 失败不丢文本、web/no-web 分叉、容量守卫 409/413），
重构前后必须同样绿。**ticket 05 会以 seam 测试取代本文件（replace-don't-layer）。**

手法：TTS 经 `TTSEngine` seam 注入 FakeTTS（ticket 02 起不再 monkeypatch
具体 PiperEngine）；ASR 经 `ASRProvider` seam 注入 FakeASR（ticket 03 起
不再 monkeypatch 具体 StreamingASR）；DeepSeekChat 仍 monkeypatch 为 fake
（LLM seam 属 ticket 04）。store 用临时目录（injectable paths，
仿 test_kb / test_memory prior art），不接真模型、不发网络请求。

跑法（仓库根）：
    & 'D:\\VoxDesk\\demo\\.venv\\Scripts\\python.exe' -m unittest discover -s tests -v
"""

from __future__ import annotations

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
import prompts  # noqa: E402
import store  # noqa: E402
import voice_app  # noqa: E402
from llm import AgentReply, ChatReply, DeepSeekError  # noqa: E402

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


class FakeLLM:
    """替身 DeepSeekChat：脚本化 chat / complete_with_tools，记录调用。"""

    def __init__(self) -> None:
        self.chat_calls: list[dict] = []
        self.tool_calls: list[dict] = []
        self.chat_script: list = []  # 每次 chat() 消费一项：ChatReply 或 Exception
        self.default_reply = ChatReply(text="默认回答", total_ms=12.3, model="fake-model")
        self.tool_reply: AgentReply | Exception = AgentReply(
            text="工具回答", model="fake-model"
        )

    def chat(self, messages, *, tools=None, max_tokens=900, temperature=0.7):
        self.chat_calls.append(
            {
                "messages": messages,
                "tools": tools,
                "max_tokens": max_tokens,
                "temperature": temperature,
            }
        )
        item = self.chat_script.pop(0) if self.chat_script else self.default_reply
        if isinstance(item, Exception):
            raise item
        return item

    def complete_with_tools(
        self, messages, *, tools=None, execute_tool=None, max_rounds=3, max_tokens=900
    ):
        self.tool_calls.append(
            {
                "messages": messages,
                "tools": tools,
                "execute_tool": execute_tool,
                "max_rounds": max_rounds,
                "max_tokens": max_tokens,
            }
        )
        if isinstance(self.tool_reply, Exception):
            raise self.tool_reply
        return self.tool_reply


class FakeTTS:
    """替身 TTSEngine（经 seam 注入）：synth 写一个假 WAV 文件；可注入异常。"""

    signature = "fake|chat-characterization|rate=0"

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
    """替身 ASRProvider（经 seam 注入）：chat 链路不用它，只保证不碰真模型。"""

    def transcribe(self, pcm16: bytes):  # pragma: no cover - chat 不触发
        raise AssertionError("chat 不应调用 ASR")


class RecordingSink:
    def __init__(self, frames: list) -> None:
        self.frames = frames

    def drive(self, frame) -> None:
        self.frames.append((frame.text, frame.emotion))


class RaisingSink:
    def drive(self, frame) -> None:
        raise RuntimeError("avatar down")


class ChatCase(unittest.TestCase):
    """每个用例：临时 store/out 目录 + fake 模型 + 记录型 avatar sink。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        self.out = base / "out"
        self.out.mkdir()
        self.llm = FakeLLM()
        self.tts = FakeTTS()
        self.asr = FakeASR()
        self._patches = [
            mock.patch.object(voice_app, "DeepSeekChat", lambda *a, **k: self.llm),
            mock.patch.object(voice_app.paths, "OUT_DIR", self.out),
            mock.patch.dict(os.environ, {}, clear=False),
        ]
        for p in self._patches:
            p.start()
        os.environ.pop("VOXDESK_AVATAR_DEBUG", None)
        # ticket 02：TTS 经 TTSEngine seam 注入，不再 patch 具体 PiperEngine。
        # ticket 03：ASR 经 ASRProvider seam 注入，不再 patch 具体 StreamingASR。
        self.app = voice_app.VoiceApp(tts_engine=self.tts, asr_provider=self.asr)
        self.app.store = store.ConversationStore(base / "chats", base / "archive")
        self.frames: list = []
        avatar.set_sink(RecordingSink(self.frames))

    def tearDown(self) -> None:
        avatar.set_sink(avatar.NullAvatar())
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


class ResponseShapeTests(ChatCase):
    def test_no_web_response_fields_and_values(self) -> None:
        self.llm.default_reply = ChatReply(
            text="你好！", total_ms=12.3, model="fake-model", usage={"total_tokens": 5}
        )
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
        self.assertEqual(result["emotion"], "neutral")
        self.assertEqual(result["emotion_ms"], 0.0)
        self.assertIs(result["web"], False)
        self.assertEqual(result["mode"], "general")
        self.assertEqual(result["conversation_id"], self.app.store.list()["items"][0]["id"])

    def test_no_web_sends_closed_web_system_notice(self) -> None:
        self.chat(web=False)
        msgs = self.llm.chat_calls[0]["messages"]
        self.assertEqual(msgs[0], {"role": "system", "content": prompts.system_prompt("general")})
        self.assertEqual(msgs[1]["role"], "system")
        self.assertIn("联网工具已关闭", msgs[1]["content"])
        self.assertEqual(msgs[2], {"role": "user", "content": "你好"})
        self.assertEqual(len(msgs), 3)
        self.assertEqual(self.llm.tool_calls, [])

    def test_web_uses_complete_with_tools_budget_3(self) -> None:
        sources = [{"title": "t", "url": "https://example.com", "snippet": "s", "date": ""}]
        self.llm.tool_reply = AgentReply(
            text="带来源",
            sources=sources,
            tool_rounds=2,
            first_token_ms=42.0,
            llm_ms=99.0,
            model="fake-model",
            usage={"total_tokens": 7},
        )
        result = self.chat(web=True)
        self.assertEqual(result["reply"], "带来源")
        self.assertEqual(result["sources"], sources)
        self.assertEqual(result["tool_rounds"], 2)
        self.assertEqual(result["first_token_ms"], 42.0)
        self.assertIs(result["web"], True)
        self.assertEqual(self.llm.chat_calls, [])
        call = self.llm.tool_calls[0]
        self.assertEqual(call["tools"], prompts.TOOLS)
        self.assertEqual(call["max_rounds"], 3)
        self.assertEqual(call["execute_tool"], self.app.search.execute_tool)
        msgs = call["messages"]
        self.assertEqual(msgs[0], {"role": "system", "content": prompts.system_prompt("general")})
        self.assertEqual(msgs[-1], {"role": "user", "content": "你好"})
        self.assertEqual(len(msgs), 2)  # web=True 不加“联网关闭”提示

    def test_persisted_turn_fields(self) -> None:
        self.llm.default_reply = ChatReply(text="回答", model="fake-model")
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
        self.assertEqual(self.llm.chat_calls, [])


class ConversationTests(ChatCase):
    def test_existing_conversation_mode_wins_and_history_reused(self) -> None:
        cid = self.app.store.create(mode="companion")["id"]
        first = self.chat(conversation_id=cid, mode="general", web=True, text="第一问")
        self.assertEqual(first["mode"], "companion")
        self.assertEqual(
            self.llm.tool_calls[0]["messages"][0]["content"],
            prompts.system_prompt("companion"),
        )
        self.chat(conversation_id=cid, web=True, text="第二问")
        msgs = self.llm.tool_calls[1]["messages"]
        self.assertEqual(
            [(m["role"], m.get("content")) for m in msgs],
            [
                ("system", prompts.system_prompt("companion")),
                ("user", "第一问"),
                ("assistant", "工具回答"),
                ("user", "第二问"),
            ],
        )

    def test_new_conversation_rollback_on_llm_error(self) -> None:
        self.llm.tool_reply = DeepSeekError("boom")
        with self.assertRaises(DeepSeekError):
            self.chat(web=True)
        self.assertEqual(self.active_files(), [])
        self.assertEqual(self.frames, [])

    def test_new_conversation_rollback_on_empty_no_web_reply(self) -> None:
        self.llm.chat_script = [ChatReply(text="")]
        with self.assertRaises(DeepSeekError):
            self.chat(web=False)
        self.assertEqual(self.active_files(), [])

    def test_existing_empty_conversation_also_rolled_back(self) -> None:
        cid = self.app.store.create()["id"]  # POST /api/chats 先建的空会话
        self.llm.tool_reply = DeepSeekError("boom")
        with self.assertRaises(DeepSeekError):
            self.chat(conversation_id=cid, web=True)
        self.assertEqual(self.active_files(), [])

    def test_existing_conversation_with_history_survives_llm_error(self) -> None:
        result = self.chat(text="第一问")
        cid = result["conversation_id"]
        self.llm.chat_script = [DeepSeekError("第二次失败")]
        with self.assertRaises(DeepSeekError):
            self.chat(conversation_id=cid, text="第二问")
        data = self.app.store.get(cid)
        self.assertEqual(len(data["messages"]), 2)
        self.assertEqual(data["messages"][0]["text"], "第一问")

    def test_unknown_conversation_raises_not_found(self) -> None:
        with self.assertRaises(store.ChatNotFound):
            self.chat(conversation_id="0" * 32)
        self.assertEqual(self.llm.chat_calls, [])


class CapacityGuardTests(ChatCase):
    def test_active_limit_409_before_model(self) -> None:
        for _ in range(store.MAX_ACTIVE):
            self.app.store.create()
        with self.assertRaises(store.ChatLimit) as ctx:
            self.chat()
        self.assertEqual(ctx.exception.status, 409)
        self.assertEqual(self.llm.chat_calls, [])
        self.assertEqual(self.llm.tool_calls, [])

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
        self.assertEqual(self.llm.chat_calls, [])
        self.assertEqual(len(self.app.store.get(cid)["messages"]), 2)


class EmotionTests(ChatCase):
    def test_companion_classifies_emotion_with_short_call(self) -> None:
        self.llm.chat_script = [ChatReply(text="回答"), ChatReply(text="positive")]
        result = self.chat(mode="companion")
        self.assertEqual(result["emotion"], "positive")
        self.assertGreaterEqual(result["emotion_ms"], 0.0)
        self.assertEqual(len(self.llm.chat_calls), 2)
        classify = self.llm.chat_calls[1]
        self.assertEqual(classify["max_tokens"], 8)
        self.assertEqual(classify["temperature"], 0.0)
        self.assertEqual(classify["messages"][-1], {"role": "user", "content": "回答"})
        # 现状quirk：avatar.emit 只认 EMOTIONS(neutral/happy/...)，"positive"
        # 不在其中 → 帧里被归一成 neutral；响应 dict 仍保留 "positive"。
        # （emotion 词表统一是加深候选 #5，本票不动。）
        self.assertEqual(self.frames, [("回答", "neutral")])

    def test_emotion_classifier_error_falls_back_neutral(self) -> None:
        self.llm.chat_script = [ChatReply(text="回答"), DeepSeekError("分类失败")]
        result = self.chat(mode="companion")
        self.assertEqual(result["reply"], "回答")
        self.assertEqual(result["emotion"], "neutral")
        self.assertEqual(self.frames, [("回答", "neutral")])

    def test_emotion_unrecognized_label_falls_back_neutral(self) -> None:
        self.llm.chat_script = [ChatReply(text="回答"), ChatReply(text="banana")]
        result = self.chat(mode="companion")
        self.assertEqual(result["emotion"], "neutral")

    def test_general_mode_skips_classifier(self) -> None:
        result = self.chat(mode="general")
        self.assertEqual(result["emotion"], "neutral")
        self.assertEqual(result["emotion_ms"], 0.0)
        self.assertEqual(len(self.llm.chat_calls), 1)

    def test_avatar_failure_does_not_break_chat(self) -> None:
        avatar.set_sink(RaisingSink())
        result = self.chat(mode="companion")
        self.assertEqual(result["reply"], "默认回答")


class SpeakTests(ChatCase):
    def test_speak_true_synthesizes_cleaned_text_to_wav(self) -> None:
        self.llm.default_reply = ChatReply(text="**你好**`世界`")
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
        self.llm.default_reply = ChatReply(text="```code only```")
        result = self.chat(speak=True)
        self.assertEqual(result["reply"], "```code only```")
        self.assertIsNone(result["audio"])
        self.assertEqual(result["tts_error"], "ValueError: 可朗读文本为空")
        self.assertEqual(self.tts.calls, [])


if __name__ == "__main__":
    unittest.main()