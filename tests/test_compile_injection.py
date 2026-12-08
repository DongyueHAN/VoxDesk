"""A5 编译注入的接缝测试：聊天路径的 system 前缀必须来自 `compile_current(mode)`。

接缝（票面 A5）：`VoiceApp.chat` → `_build_messages` 的**首条 system 消息**。
断言可观察行为（provider seam 的 messages），不碰实现细节：

- 首条 system 逐字等于 `promotion().compile_current(会话 mode)`（稳定前缀）；
- mode 映射到 Persona 卡：general / companion 的首条 system 不同；
- web=False 的「联网已关闭」说明在稳定前缀**之后**（第二条 system），
  历史与本轮 user 消息顺序不变；
- 有 Policy 时「规约」段在「Persona」前；无 Policy 时不含空段；
- 同一状态两次调用首条 system 逐字一致（前缀缓存的软目标；无日期/随机）；
- 编译失败回退基线（`【Persona】\n` + `prompts.system_prompt(mode)`）并告警，
  聊天主链路不因读不到定制状态而整轮失败；
- 聊天全链路既有行为不变（非 companion 不触发情绪分类等）。

纪律：临时 SQLite 注入（不写仓库 data/）、fake LLM/TTS、零网络。
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
for candidate in (str(ROOT), str(ROOT / "audio" / "src"), str(ROOT / "tts" / "src")):
    if candidate not in sys.path:
        sys.path.insert(0, candidate)

import events  # noqa: E402
import promote  # noqa: E402
import providers  # noqa: E402
import prompts  # noqa: E402
import signals  # noqa: E402
import store  # noqa: E402
import voice_app  # noqa: E402
from providers import Reply  # noqa: E402

STAMP = "2026-12-01T10:00:00+0800"


class FakeLLM:
    """LLMProvider fake：canned Reply，记录 complete 调用；绝不出网。"""

    def __init__(self, script=None) -> None:
        self.calls: list[dict] = []
        self.script = list(script or [])
        self.default = Reply(text="默认回答", model="fake-model")

    def complete(self, messages, *, tools=None, max_rounds=3, max_tokens=900, temperature=0.7):
        self.calls.append(
            {
                "messages": messages,
                "tools": tools,
                "max_tokens": max_tokens,
                "temperature": temperature,
            }
        )
        item = self.script.pop(0) if self.script else self.default
        if isinstance(item, Exception):
            raise item
        return item


class FakeTTS:
    """TTSEngine fake：只写假 WAV，记录调用。"""

    signature = "fake|compile-injection|rate=0"

    def __init__(self) -> None:
        self.calls: list[tuple[str, Path]] = []

    def voices(self) -> list[str]:
        return ["fake-voice"]

    def synth(self, text: str, out_path) -> None:
        self.calls.append((text, Path(out_path)))
        Path(out_path).write_bytes(b"RIFF-fake-wav")


def default_prefix(mode: str) -> str:
    """默认状态的编译文本（A4 种子 = prompts 基线；不依赖 A4 实现也能独立表达）。"""
    return "【Persona】\n" + prompts.system_prompt(mode)


class CompileInjectionCase(unittest.TestCase):
    """每个用例：临时事件/晋升库（同一 SQLite）+ 临时会话存储 + fake providers。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name)
        self.db = base / "events.db"
        self.event_store = events.EventStore(self.db)
        self.addCleanup(self.event_store.close)
        self.promotion = promote.PromotionStore(self.db)
        self.addCleanup(self.promotion.close)
        self.chats = store.ConversationStore(base / "chats", base / "archive")
        self.llm = FakeLLM()
        self.app = self._make_app(promotion=self.promotion)
        self.out = base / "out"
        self.out.mkdir()
        patch = mock.patch.object(voice_app.paths, "OUT_DIR", self.out)
        patch.start()
        self.addCleanup(patch.stop)

    def _make_app(self, *, promotion):
        app = voice_app.VoiceApp(
            tts_engine=FakeTTS(),
            llm_provider=self.llm,
            event_store=self.event_store,
            promotion=promotion,
        )
        app.store = self.chats
        return app

    def chat(self, **kwargs) -> dict:
        kwargs.setdefault("web", False)
        kwargs.setdefault("speak", False)
        kwargs.setdefault("text", "你好")
        return self.app.chat(**kwargs)

    def first_system(self, call_index: int = 0) -> str:
        return self.llm.calls[call_index]["messages"][0]["content"]

    def conversation_with_turns(self, *, mode: str = "general") -> str:
        conversation = self.chats.create(mode=mode)
        conversation_id = conversation["id"]
        self.chats.append_turns(
            conversation_id,
            {"role": "user", "text": "旧问题", "source": "text", "created_at": STAMP},
            {"role": "assistant", "text": "旧回答", "sources": [], "tool_rounds": 0,
             "model": "fake-model", "llm_ms": 1, "created_at": STAMP},
        )
        return conversation_id

    def promote_format_policy(self, *, text: str = "别用列表") -> str:
        """走 A2 显式信号 → A4 归档晋升（显式 facet 不调分类 LLM）→ 返回会话 id。"""
        conversation_id = self.conversation_with_turns()
        signals.record_signal(
            self.event_store,
            self.chats,
            signal_type="dislike",
            conversation_id=conversation_id,
            response_index=1,
            facets=["format"],
            text=text,
        )
        self.promotion.promote(
            "archive", conversation_id=conversation_id, store=self.event_store, llm=None
        )
        return conversation_id


# --------------------------------------------------------------- 首条 system = 编译文本


class PrefixTests(CompileInjectionCase):
    def test_first_system_is_the_compiled_prefix(self) -> None:
        self.chat(mode="general")
        self.assertEqual(
            self.llm.calls[0]["messages"][0],
            {"role": "system", "content": self.promotion.compile_current("general")},
        )
        # 计划内契约变更：不再直接等于 prompts 基线，而是【Persona】段 + 基线。
        self.assertEqual(default_prefix("general"), self.promotion.compile_current("general"))
        self.assertIn(prompts.GENERAL_PROMPT, self.first_system())

    def test_mode_maps_to_its_persona_card(self) -> None:
        self.chat(mode="general")
        general_prefix = self.first_system(0)
        self.chat(mode="companion")
        companion_prefix = self.first_system(1)  # companion 的第二个 complete 是情绪分类
        self.assertEqual(general_prefix, self.promotion.compile_current("general"))
        self.assertEqual(companion_prefix, self.promotion.compile_current("companion"))
        self.assertNotEqual(general_prefix, companion_prefix)
        self.assertIn(prompts.COMPANION_PROMPT, companion_prefix)

    def test_prefix_is_verbatim_stable_within_and_across_a_reopen(self) -> None:
        self.chat()
        first = self.first_system()
        self.chat()  # 同一状态第二次构造
        second = self.first_system(1)
        self.assertEqual(first, second)
        self.assertNotRegex(first, r"\d{4}-\d{2}-\d{2}")
        self.assertNotRegex(first, r"\d{2}:\d{2}:\d{2}")
        other = promote.PromotionStore(self.db)
        self.addCleanup(other.close)
        self.assertEqual(other.compile_current("general"), first)


# ------------------------------------------------- web=False 第二条 system / 历史顺序


class MessageLayoutTests(CompileInjectionCase):
    def test_web_false_notice_is_second_system_after_stable_prefix(self) -> None:
        self.chat(web=False)
        messages = self.llm.calls[0]["messages"]
        self.assertEqual(
            messages[0],
            {"role": "system", "content": self.promotion.compile_current("general")},
        )
        self.assertEqual(messages[1]["role"], "system")
        self.assertIn("联网工具已关闭", messages[1]["content"])
        self.assertEqual(messages[2], {"role": "user", "content": "你好"})
        self.assertEqual(len(messages), 3)
        # 该用例未注入工具 seam（NullTools）：web=False 没有本地工具可挂，退化为
        # 单轮 tools=None；注入工具时 web=False 的工具过滤视图见
        # test_chat_orchestration.ToolBoundaryTests。
        self.assertIsNone(self.llm.calls[0]["tools"])

    def test_web_true_keeps_prefix_then_history_then_current_user(self) -> None:
        conversation_id = self.conversation_with_turns()
        self.chat(conversation_id=conversation_id, text="新问题", web=True)
        messages = self.llm.calls[0]["messages"]
        self.assertEqual(
            messages[0],
            {"role": "system", "content": self.promotion.compile_current("general")},
        )
        self.assertEqual(
            [(message["role"], message["content"]) for message in messages[1:]],
            [("user", "旧问题"), ("assistant", "旧回答"), ("user", "新问题")],
        )


# ------------------------------------------------------ Policy 段（顺序 / 空段 / 回退）


class PolicySectionTests(CompileInjectionCase):
    def test_no_policy_means_no_empty_sections(self) -> None:
        self.chat()
        content = self.first_system()
        self.assertNotIn("【规约】", content)
        self.assertNotIn("【技能索引】", content)
        self.assertTrue(content.startswith("【Persona】\n"))

    def test_policy_section_precedes_persona_and_carries_the_rule(self) -> None:
        self.promote_format_policy(text="别用列表")
        expected = self.promotion.compile_current("general")
        self.chat()
        content = self.first_system()
        self.assertEqual(content, expected)
        self.assertIn("【规约】", content)
        self.assertIn("别用列表", content)
        self.assertLess(content.index("【规约】"), content.index("【Persona】"))
        self.assertNotIn("【技能索引】", content)  # A7 未接入时省略技能段

    def test_compile_failure_falls_back_to_baseline_and_keeps_chat_alive(self) -> None:
        class BrokenPromotion:
            def compile_current(self, mode: str = "general") -> str:
                raise RuntimeError("晋升库坏了")

            def promote(self, *args, **kwargs):
                return {"changed": False}

        app = self._make_app(promotion=BrokenPromotion())
        out = StringIO()
        with redirect_stdout(out):
            result = app.chat(text="你好", web=False, speak=False)
        self.assertEqual(result["reply"], "默认回答")
        self.assertEqual(self.llm.calls[0]["messages"][0]["content"], default_prefix("general"))
        self.assertIn("编译注入失败", out.getvalue())


# ------------------------------------------------------------- 全链路既有行为不漂


class FullChainBehaviourTests(CompileInjectionCase):
    def test_general_mode_does_not_trigger_emotion_classifier(self) -> None:
        result = self.chat(mode="general")
        self.assertEqual(result["emotion"], "neutral")
        self.assertEqual(result["emotion_ms"], 0.0)
        self.assertEqual(len(self.llm.calls), 1)
        # 该用例未注入工具 seam（NullTools）：web=False 没有本地工具可挂，退化为
        # 单轮 tools=None；注入工具时 web=False 的工具过滤视图见
        # test_chat_orchestration.ToolBoundaryTests。
        self.assertIsNone(self.llm.calls[0]["tools"])

    def test_companion_mode_still_classifies_emotion_through_same_seam(self) -> None:
        self.llm.script = [Reply(text="回答"), Reply(text="positive")]
        result = self.chat(mode="companion")
        self.assertEqual(result["emotion"], "positive")
        self.assertEqual(len(self.llm.calls), 2)
        classify = self.llm.calls[1]
        self.assertEqual(classify["max_tokens"], 8)
        self.assertEqual(classify["temperature"], 0.0)
        self.assertIsNone(classify["tools"])
        self.assertEqual(classify["messages"][-1], {"role": "user", "content": "回答"})

    def test_turn_persisted_unchanged(self) -> None:
        result = self.chat(text="  你好  ", source="mic", asr_ms=12.6, speak=True)
        data = self.app.store.get(result["conversation_id"])
        user, assistant = data["messages"]
        self.assertEqual((user["role"], user["text"], user["source"]), ("user", "你好", "mic"))
        self.assertEqual((assistant["role"], assistant["text"]), ("assistant", "默认回答"))
        self.assertEqual(user["asr_ms"], 13)
        self.assertEqual(len(self.app.tts().calls), 1)
        self.assertIsInstance(result["llm_ms"], int)


if __name__ == "__main__":
    unittest.main()
