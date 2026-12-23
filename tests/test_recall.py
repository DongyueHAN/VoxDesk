"""recall.py / recall 工具 / 回忆注入的测试（A6，stdlib unittest）。

覆盖三件事：
1. **Recall 读侧**：从 A1 事件投影按关键词 + 时间范围检索历史消息。
   时间字段是**事件发生日**（`created_at`），不是写入时间（docs/spec/
   conditioning.md）；无命中返回空，绝不编造。
2. **Recall 工具**：`RecallToolExecutor` 在既有 ToolExecutor 上组合出
   `recall(query)`，工具结果是事实数据（role=tool），异常回填 content。
3. **每轮注入开关**：`VOXDESK_RECALL_MODE` 的 tool / inject / off 三态，
   inject 只改 `_build_messages` 的 system 消息，不动 web/TTS/存储。

跑法（仓库根）：
    & 'D:\\VoxDesk\\.agents\\impl-venv\\Scripts\\python.exe' -m pytest tests/test_recall.py -q

全部用临时 EventStore / 假 LLM / 脚本 transport：不接真模型、不发网络。
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
for candidate in (str(ROOT), str(ROOT / "audio" / "src"), str(ROOT / "tts" / "src")):
    if candidate not in sys.path:
        sys.path.insert(0, candidate)

import prompts  # noqa: E402
import providers  # noqa: E402
import recall  # noqa: E402
from events import EventStore  # noqa: E402
from g1 import Host, Memory  # noqa: E402
from llm import ChatReply  # noqa: E402
from recall import parse_time_window, recall as recall_query  # noqa: E402
from recall_gateway import RecallGateway  # noqa: E402

TZ = timezone(timedelta(hours=8))
NOW = datetime(2026, 12, 8, 15, 30, tzinfo=TZ)  # 周二；基于它的相对日期见测试注释


def stamp(year: int, month: int, day: int, hour: int = 12, minute: int = 0) -> str:
    """ISO8601 +08:00 时间戳（与 store.py 落库形状一致）。"""
    return datetime(year, month, day, hour, minute, tzinfo=TZ).isoformat(timespec="seconds")


def message(text: str, *, role: str = "user", created_at: str) -> dict:
    return {"role": role, "text": text, "created_at": created_at}


class StoreCase(unittest.TestCase):
    """每个用例一个临时事件库；只经构造器注入路径，不碰仓库 data/。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.db_path = self.base / "events.db"
        self.events = EventStore(self.db_path)
        self.memory = Memory(self.events, Host("test", "test", "test"))

    def tearDown(self) -> None:
        self.events.close()
        self._tmp.cleanup()

    def add(
        self,
        conversation_id: str,
        text: str,
        *,
        role: str = "user",
        created_at: str,
    ) -> int:
        event_id = self.events.append_message(
            conversation_id, message(text, role=role, created_at=created_at)
        )
        self.memory.record_message(
            conversation_id, role, text, request_id=f"test:{event_id}",
            occurred_at=created_at,
        )
        return event_id

    @staticmethod
    def texts(result: dict) -> list[str]:
        return [hit["text"] for hit in result["hits"]]


class TimeWindowTests(unittest.TestCase):
    """查询里的时间表达 → since/until（事件发生日，闭区间）。"""

    def window(self, query: str) -> tuple[str | None, str | None]:
        window, _rest = parse_time_window(query, now=NOW)
        return window.since, window.until

    def test_no_time_expression_keeps_full_range_and_query(self) -> None:
        window, rest = parse_time_window("红烧肉怎么做", now=NOW)
        self.assertIsNone(window.since)
        self.assertIsNone(window.until)
        self.assertEqual(rest, "红烧肉怎么做")

    def test_today_yesterday_and_day_before(self) -> None:
        self.assertEqual(self.window("今天说过什么"), ("2026-12-08", "2026-12-08"))
        self.assertEqual(self.window("昨天说过什么"), ("2026-12-07", "2026-12-07"))
        self.assertEqual(self.window("前天说过什么"), ("2026-12-06", "2026-12-06"))

    def test_last_week_is_previous_calendar_week(self) -> None:
        # 2026-12-08 是周二 → 上周 = 2026-11-30（周一）..2026-12-06（周日）
        self.assertEqual(self.window("上周说过什么"), ("2026-11-30", "2026-12-06"))

    def test_last_month_is_previous_calendar_month(self) -> None:
        self.assertEqual(self.window("上个月说过什么"), ("2026-11-01", "2026-11-30"))

    def test_last_time_is_recent_30_days(self) -> None:
        # 「上次」不知道确切是哪次 → 按最近 30 个日历日（含今天）理解
        self.assertEqual(self.window("我上次说过什么"), ("2026-11-09", "2026-12-08"))

    def test_recent_defaults_to_last_7_days_and_accepts_count(self) -> None:
        self.assertEqual(self.window("最近说过什么"), ("2026-12-02", "2026-12-08"))
        self.assertEqual(self.window("最近3天说过什么"), ("2026-12-06", "2026-12-08"))

    def test_explicit_date_is_single_day(self) -> None:
        self.assertEqual(self.window("2026-12-01 说过什么"), ("2026-12-01", "2026-12-01"))
        self.assertEqual(self.window("2026/12/03 开过会"), ("2026-12-03", "2026-12-03"))

    def test_invalid_date_is_not_parsed(self) -> None:
        window, rest = parse_time_window("2026-02-30 说过什么", now=NOW)
        self.assertIsNone(window.since)
        self.assertIsNone(window.until)
        self.assertIn("2026-02-30", rest)

    def test_time_expression_is_removed_from_remainder(self) -> None:
        _window, rest = parse_time_window("昨天的火锅", now=NOW)
        self.assertNotIn("昨天", rest)
        self.assertIn("火锅", rest)


class RecallSearchTests(StoreCase):
    """Recall 读侧：关键词 + 时间范围 + 事件发生日 + 无命中诚实返回空。"""

    def setUp(self) -> None:
        super().setUp()
        self.add("c1", "明天要交周报，记得提醒我", created_at=stamp(2026, 12, 7, 20, 0))
        self.add(
            "c1", "好的，明天提醒你交周报", role="assistant", created_at=stamp(2026, 12, 7, 20, 0)
        )
        self.add("c2", "我最近在学做红烧肉", created_at=stamp(2026, 12, 1, 12, 0))
        self.add("c3", "上周四开会讨论了预算", created_at=stamp(2026, 12, 3, 9, 0))
        self.add("c4", "去年的今天去了杭州", created_at=stamp(2025, 12, 8, 9, 0))
        self.add("c2", "今天天气不错", created_at=stamp(2026, 12, 8, 8, 0))

    def recall(self, query: str, **kwargs) -> dict:
        kwargs.setdefault("store", self.events)
        kwargs.setdefault("now", NOW)
        return recall_query(query, **kwargs)

    def test_two_char_chinese_keyword_hit(self) -> None:
        result = self.recall("预算")
        self.assertEqual(self.texts(result), ["上周四开会讨论了预算"])
        hit = result["hits"][0]
        self.assertEqual(hit["conversation_id"], "c3")
        self.assertEqual(hit["role"], "user")
        self.assertEqual(hit["event_date"], "2026-12-03")
        self.assertIsInstance(hit["event_id"], int)
        self.assertEqual(self.events.get_event(hit["event_id"])["payload"]["text"], hit["text"])

    def test_three_char_chinese_keyword_hit(self) -> None:
        result = self.recall("红烧肉")
        self.assertEqual(self.texts(result), ["我最近在学做红烧肉"])
        self.assertEqual(result["hits"][0]["event_date"], "2026-12-01")

    def test_keyword_matches_both_roles(self) -> None:
        result = self.recall("周报")
        self.assertEqual(
            sorted(hit["role"] for hit in result["hits"]), ["assistant", "user"]
        )

    def test_no_hit_returns_empty_hits_and_keyword(self) -> None:
        result = self.recall("香菜")
        self.assertEqual(result["hits"], [])
        self.assertEqual(result["keyword"], "香菜")
        self.assertIsNone(result["since"])
        self.assertIsNone(result["until"])

    def test_event_date_not_insert_time_decides_window(self) -> None:
        # 现在插入一条「发生日」是 2025 年的消息：它不属于「昨天」。
        self.add("c5", "出差安排：下周三去上海", created_at=stamp(2025, 11, 20, 9, 0))
        result = self.recall("昨天说过什么")
        self.assertNotIn("出差安排：下周三去上海", self.texts(result))
        # 不带时间表达时能查到，且 event_date 是发生日。
        all_time = self.recall("出差")
        self.assertEqual(all_time["hits"][0]["event_date"], "2025-11-20")

    def test_yesterday_filter_uses_previous_day_only(self) -> None:
        result = self.recall("昨天说过什么")
        self.assertEqual((result["since"], result["until"]), ("2026-12-07", "2026-12-07"))
        self.assertEqual(result["keyword"], "")
        self.assertEqual(
            set(self.texts(result)), {"明天要交周报，记得提醒我", "好的，明天提醒你交周报"}
        )
        self.assertTrue(all(hit["event_date"] == "2026-12-07" for hit in result["hits"]))

    def test_last_week_filter_excludes_this_week_and_today(self) -> None:
        result = self.recall("上周说过什么")
        self.assertEqual((result["since"], result["until"]), ("2026-11-30", "2026-12-06"))
        # 2026-12-01（周一）在上一自然周里；12-03（周四）也在。
        self.assertEqual(
            set(self.texts(result)),
            {"我最近在学做红烧肉", "上周四开会讨论了预算"},
        )
        # 昨天的周报（本周一）与今天的天气都不在「上周」
        joined = " ".join(self.texts(result))
        self.assertNotIn("周报", joined)
        self.assertNotIn("天气", joined)

    def test_last_time_filter_recency_and_excludes_old_messages(self) -> None:
        result = self.recall("我上次说过什么")
        self.assertEqual((result["since"], result["until"]), ("2026-11-09", "2026-12-08"))
        self.assertNotIn("去年的今天去了杭州", self.texts(result))
        # 最近优先：命中按事件发生日倒序。
        dates = [hit["event_date"] for hit in result["hits"]]
        self.assertEqual(dates, sorted(dates, reverse=True))
        self.assertEqual(dates[0], "2026-12-08")

    def test_explicit_date_in_query_limits_to_that_day(self) -> None:
        result = self.recall("2026-12-03 开过什么会")
        self.assertEqual((result["since"], result["until"]), ("2026-12-03", "2026-12-03"))
        self.assertEqual(self.texts(result), ["上周四开会讨论了预算"])

    def test_explicit_since_until_arguments_override_query(self) -> None:
        result = self.recall("", since="2026-12-01", until="2026-12-07")
        dates = {hit["event_date"] for hit in result["hits"]}
        self.assertEqual(dates, {"2026-12-01", "2026-12-03", "2026-12-07"})

    def test_default_limit_caps_and_limit_argument_respected(self) -> None:
        result = self.recall("", limit=2)
        self.assertEqual(len(result["hits"]), 2)
        self.assertEqual(result["hits"][0]["event_date"], "2026-12-08")
        for index in range(10):
            self.add("c9", f"补充记录 {index}", created_at=stamp(2026, 12, 8, 9, index))
        capped = self.recall("", limit=99)
        self.assertGreaterEqual(len(capped["hits"]), 5)
        self.assertLessEqual(len(capped["hits"]), 8)
        self.assertEqual(len(capped["hits"]), recall.MAX_HITS)

    def test_total_length_budget_truncates(self) -> None:
        for index in range(8):
            self.add(
                "c8",
                f"长文本{index}：" + "很长的内容" * 80,
                created_at=stamp(2026, 12, 6, 10, index),
            )
        result = self.recall("长文本", limit=8)
        self.assertTrue(result["truncated"])
        self.assertGreaterEqual(len(result["hits"]), 1)
        self.assertLess(len(result["hits"]), 8)
        self.assertLessEqual(
            sum(len(hit["text"]) for hit in result["hits"]), recall.RECALL_CONTENT_CHARS
        )

    def test_long_single_hit_text_is_truncated(self) -> None:
        self.add("c7", "超长内容：" + "字" * 2000, created_at=stamp(2026, 12, 5, 10, 0))
        result = self.recall("超长内容")
        self.assertEqual(len(result["hits"]), 1)
        self.assertLessEqual(len(result["hits"][0]["text"]), recall.HIT_TEXT_CHARS)

    def test_correction_survives_both_delivery_modes(self):
        fact = "紫藤计划改为周五，周三已取消。"
        for turns in [(fact + "甲" * 320,), ("甲" * 320 + fact,),
                      ("甲" * 2100, fact), ("甲" * 800 + fact + "乙" * 800,)]:
            with self.subTest(count=len(turns)), EventStore(":memory:") as db:
                for text in turns:
                    db.append_message("s", {"role": "user", "text": text})
                result = recall.recall("紫藤计划", store=db)
                self.assertIn(fact, recall.format_injection(result))
                self.assertLessEqual(len(result["hits"][0]["text"]), 300)

    def test_result_shape_is_structured(self) -> None:
        result = self.recall("预算")
        self.assertEqual(
            set(result),
            {"query", "keyword", "since", "until", "hits", "truncated"},
        )
        self.assertEqual(
            set(result["hits"][0]),
            {"event_id", "conversation_id", "role", "text", "event_date", "occurred_at"},
        )


class FakeTools:
    """内层 ToolExecutor fake：canned (content, sources)，记录调用。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.content = "工具结果"
        self.sources = [{"title": "t", "url": "https://example.com", "snippet": "s", "date": ""}]
        self.error: Exception | None = None
        self._schemas = [
            {"type": "function", "function": {"name": "web_search"}},
            {"type": "function", "function": {"name": "web_fetch"}},
        ]

    @property
    def schemas(self) -> list[dict]:
        return self._schemas

    def execute(self, name: str, arguments: dict):
        self.calls.append((name, arguments))
        if self.error is not None:
            raise self.error
        return self.content, list(self.sources)


class BrokenStore:
    """search_messages 必炸的事件库：验证工具层把异常回填成 content。"""

    def search_messages(self, *args, **kwargs):
        raise RuntimeError("events db down")


class RecallToolSchemaTests(unittest.TestCase):
    def test_recall_tool_is_openai_function_tool(self) -> None:
        tool = prompts.RECALL_TOOL
        self.assertEqual(tool["type"], "function")
        function = tool["function"]
        self.assertEqual(function["name"], "recall")
        self.assertEqual(function["parameters"]["required"], ["query"])
        properties = function["parameters"]["properties"]
        self.assertEqual(set(properties), {"query", "since", "until"})
        self.assertIn("回忆", function["description"])
        self.assertIn("过去", function["description"])

    def test_web_tools_unchanged(self) -> None:
        # 票面约束：prompts.TOOLS 里的 web 工具定义不改，只新增常量。
        self.assertEqual(
            [tool["function"]["name"] for tool in prompts.TOOLS], ["web_search", "web_fetch"]
        )


class RecallToolExecutorTests(StoreCase):
    """RecallToolExecutor：组合 schemas、recall 自处理、其余原样委托。"""

    def setUp(self) -> None:
        super().setUp()
        self.add("c1", "上周四开会讨论了预算", created_at=stamp(2026, 12, 3, 9, 0))
        self.add("c2", "我最近在学做红烧肉", created_at=stamp(2026, 12, 1, 12, 0))
        self.inner = FakeTools()
        self.executor = recall.RecallToolExecutor(
            self.inner, gateway=RecallGateway(self.memory, mode="tool")
        )

    def test_schemas_combine_inner_web_tools_and_recall(self) -> None:
        names = [tool["function"]["name"] for tool in self.executor.schemas]
        self.assertEqual(names, ["web_search", "web_fetch", "recall"])
        self.assertIn(prompts.RECALL_TOOL, self.executor.schemas)
        # 不原地改内层 schema 列表
        self.assertEqual(len(self.inner.schemas), 2)

    def test_execute_recall_returns_hit_text_and_event_date(self) -> None:
        content, sources = self.executor.execute("recall", {"query": "预算"})
        self.assertEqual(sources, [])
        self.assertIn("上周四开会讨论了预算", content)
        self.assertIn("2026-12-03", content)
        self.assertIn("用户", content)
        self.assertEqual(self.inner.calls, [])  # recall 不委托内层

    def test_execute_recall_honest_when_no_hit(self) -> None:
        content, sources = self.executor.execute("recall", {"query": "香菜"})
        self.assertIn("没有找到相关记录", content)
        self.assertEqual(sources, [])

    def test_execute_recall_honors_explicit_since_until_arguments(self) -> None:
        content, _sources = self.executor.execute(
            "recall",
            {"query": "我上周说过什么", "since": "2026-12-01", "until": "2026-12-01"},
        )
        self.assertIn("红烧肉", content)
        self.assertNotIn("预算", content)

    def test_missing_query_returns_guidance_not_crash(self) -> None:
        content, sources = self.executor.execute("recall", {})
        self.assertIn("query", content)
        self.assertEqual(sources, [])

    def test_unknown_tool_delegates_to_inner(self) -> None:
        result = self.executor.execute("web_search", {"query": "now"})
        self.assertEqual(self.inner.calls, [("web_search", {"query": "now"})])
        self.assertEqual(result, (self.inner.content, self.inner.sources))

    def test_inner_exception_becomes_content_not_raise(self) -> None:
        self.inner.error = RuntimeError("search down")
        content, sources = self.executor.execute("web_search", {"query": "now"})
        self.assertIn("工具执行异常", content)
        self.assertIn("search down", content)
        self.assertEqual(sources, [])

    def test_recall_exception_becomes_content_not_raise(self) -> None:
        class BrokenGateway:
            def query(self, *args, **kwargs):
                raise RuntimeError("events db down")

        executor = recall.RecallToolExecutor(self.inner, gateway=BrokenGateway())
        content, sources = executor.execute("recall", {"query": "预算"})
        self.assertIn("回忆检索失败", content)
        self.assertIn("events db down", content)
        self.assertEqual(sources, [])


class ScriptedLLM:
    """LLMProvider fake：canned Reply，记录 complete 调用（inject 测试用）。"""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    def complete(self, messages, *, tools=None, max_rounds=3, max_tokens=900, temperature=0.7):
        self.calls.append({"messages": messages, "tools": tools})
        return providers.Reply(text="默认回答", model="fake-model")


class InjectionTests(unittest.TestCase):
    """VOXDESK_RECALL_MODE=inject：每轮在 system 后、历史前插一条回忆系统消息。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        self.events = EventStore(base / "events.db")
        self.memory = Memory(self.events, Host("test", "test", "test"))
        self.memory.record_message(
            "c-old", "user", "我喜欢吃火锅，不吃香菜", request_id="seed",
            occurred_at=stamp(2026, 12, 7, 20, 0),
        )
        self.llm = ScriptedLLM()
        self.tools = FakeTools()
        self.app = self._make_app("inject", event_store=self.events)
        self.app.store = self._make_store(base)
        self.base = base

    def _make_store(self, base: Path):
        import store

        return store.ConversationStore(base / "chats", base / "archive")

    def _make_app(self, mode: str, *, event_store=None):
        import voice_app

        return voice_app.VoiceApp(
            llm_provider=self.llm,
            tools=self.tools,
            event_store=event_store if event_store is not None else self.events,
            memory=self.memory,
            recall_mode=mode,
        )

    def tearDown(self) -> None:
        self.events.close()
        self._tmp.cleanup()

    def chat(self, text: str, **kwargs) -> dict:
        kwargs.setdefault("web", True)
        kwargs.setdefault("speak", False)
        return self.app.chat(text=text, **kwargs)

    def system_messages(self, call: int = 0) -> list[str]:
        return [
            msg["content"]
            for msg in self.llm.calls[call]["messages"]
            if msg["role"] == "system"
        ]

    def test_inject_mode_inserts_recall_system_message_before_history(self) -> None:
        first = self.chat("第一轮对话")
        self.chat("我上次说过喜欢吃什么", conversation_id=first["conversation_id"])
        messages = self.llm.calls[1]["messages"]
        # A5 计划内契约变更：首条 system 是编译前缀，默认状态 = 【Persona】+ 行为基线。
        self.assertEqual(
            messages[0],
            {"role": "system", "content": "【Persona】\n" + prompts.system_prompt("general")},
        )
        self.assertEqual(messages[1]["role"], "system")
        self.assertIn("相关回忆", messages[1]["content"])
        self.assertIn("火锅", messages[1]["content"])
        self.assertEqual(
            messages[2:],
            [
                {"role": "user", "content": "第一轮对话"},
                {"role": "assistant", "content": "默认回答"},
                {"role": "user", "content": "我上次说过喜欢吃什么"},
            ],
        )
        # inject 模式不改工具注入（web=True 仍传注入的 ToolExecutor）。
        self.assertIs(self.llm.calls[1]["tools"], self.tools)

    def test_inject_mode_no_hit_inserts_nothing(self) -> None:
        self.chat("今天天气如何")
        self.assertEqual(len(self.system_messages()), 1)
        self.assertEqual(len(self.llm.calls[0]["messages"]), 2)

    def test_tool_mode_does_not_inject(self) -> None:
        app = self._make_app("tool")
        app.store = self.app.store
        app.chat(text="我上次说过喜欢吃什么", web=True, speak=False)
        self.assertEqual(len(self.system_messages()), 1)

    def test_off_mode_does_not_inject(self) -> None:
        app = self._make_app("off")
        app.store = self.app.store
        app.chat(text="我上次说过喜欢吃什么", web=True, speak=False)
        self.assertEqual(len(self.system_messages()), 1)

    def test_inject_store_failure_keeps_chat_working(self) -> None:
        class BrokenGateway:
            def prefetch(self, *args, **kwargs):
                raise RuntimeError("events db down")

        app = self._make_app("inject")
        app._recall_gateway = BrokenGateway()  # noqa: SLF001 - failure injection
        app.store = self.app.store
        result = app.chat(text="我上次说过喜欢吃什么", web=True, speak=False)
        self.assertEqual(result["reply"], "默认回答")
        self.assertEqual(len(self.system_messages()), 1)

    def test_inject_message_can_be_disabled_via_empty_result(self) -> None:
        # 无命中不插：空结果不产生「没有找到」之类的 system 消息（诚实 = 不编造）。
        self.chat("香菜这个词我从没说过")
        joined = "\n".join(self.system_messages())
        self.assertNotIn("没有找到相关记录", joined)
        self.assertNotIn("相关回忆", joined)


class InjectFormatTests(StoreCase):
    def test_format_injection_returns_empty_without_hits(self) -> None:
        result = recall_query("香菜", store=self.events, now=NOW)
        self.assertEqual(recall.format_injection(result), "")

    def test_format_injection_caps_total_length(self) -> None:
        for index in range(8):
            self.add(
                "c-inject",
                f"长文本{index}：" + "很长的内容" * 80,
                created_at=stamp(2026, 12, 7, 10, index),
            )
        result = recall_query("长文本", store=self.events, now=NOW, limit=8)
        injection = recall.format_injection(result, max_chars=500)
        self.assertLessEqual(len(injection), 500)
        self.assertIn("相关回忆", injection)

    def test_format_hits_marks_role_and_event_date(self) -> None:
        self.add("c-fmt", "开会讨论了预算", role="assistant", created_at=stamp(2026, 12, 3, 9, 0))
        result = recall_query("预算", store=self.events, now=NOW)
        content = recall.format_hits(result)
        self.assertIn("2026-12-03", content)
        self.assertIn("助手", content)
        self.assertIn("开会讨论了预算", content)


class RecallModeTests(unittest.TestCase):
    def test_explicit_value_wins_over_env(self) -> None:
        with mock.patch.dict(os.environ, {recall.RECALL_MODE_ENV: "off"}):
            self.assertEqual(recall.recall_mode("inject"), "inject")

    def test_env_value_is_normalized(self) -> None:
        with mock.patch.dict(os.environ, {recall.RECALL_MODE_ENV: " Inject "}):
            self.assertEqual(recall.recall_mode(), "inject")

    def test_default_is_tool_when_unset(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(recall.RECALL_MODE_ENV, None)
            self.assertEqual(recall.recall_mode(), "tool")

    def test_unknown_value_falls_back_to_tool(self) -> None:
        with mock.patch.dict(os.environ, {recall.RECALL_MODE_ENV: "bogus"}):
            self.assertEqual(recall.recall_mode(), "tool")


class ScriptedTransport:
    """内部 seam fake：ChatTransport 脚本（recall 工具轮 → 最终回答）。"""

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


def recall_tool_call(call_id: str = "c-recall", query: str = "预算") -> ChatReply:
    return ChatReply(
        text="",
        tool_calls=[
            {
                "id": call_id,
                "type": "function",
                "function": {
                    "name": "recall",
                    "arguments": json.dumps({"query": query}, ensure_ascii=False),
                },
            }
        ],
        model="scripted-model",
    )


class ToolLoopEndToEndTests(StoreCase):
    """端到端：run_tool_loop 下模型先调 recall，工具结果回填，再给最终回答。"""

    def setUp(self) -> None:
        super().setUp()
        self.add("c1", "上周四开会讨论了预算", created_at=stamp(2026, 12, 3, 9, 0))
        self.inner = FakeTools()
        self.executor = recall.RecallToolExecutor(
            self.inner, gateway=RecallGateway(self.memory, mode="tool")
        )

    def test_run_tool_loop_executes_recall_and_feeds_result_back(self) -> None:
        transport = ScriptedTransport(
            script=[
                recall_tool_call(),
                ChatReply(text="你上周四开会讨论了预算。", model="scripted-model"),
            ]
        )
        reply = providers.run_tool_loop(
            transport,
            [{"role": "user", "content": "我上次说过什么"}],
            tools=self.executor,
        )
        self.assertEqual(reply.text, "你上周四开会讨论了预算。")
        self.assertEqual(reply.tool_rounds, 1)
        # 第一次请求带 recall schema；recall 未委托内层。
        names = [tool["function"]["name"] for tool in transport.calls[0]["tools"]]
        self.assertIn("recall", names)
        self.assertEqual(self.inner.calls, [])
        # 工具结果作为 role=tool 数据回填给模型（不是指令），含事件发生日。
        tool_messages = [m for m in transport.calls[1]["messages"] if m["role"] == "tool"]
        self.assertEqual(len(tool_messages), 1)
        self.assertEqual(tool_messages[0]["tool_call_id"], "c-recall")
        self.assertIn("开会讨论了预算", tool_messages[0]["content"])
        self.assertIn("2026-12-03", tool_messages[0]["content"])

    def test_voice_app_web_true_runs_recall_tool_through_shared_loop(self) -> None:
        import store
        import voice_app

        transport = ScriptedTransport(
            script=[
                recall_tool_call(),
                ChatReply(text="你上周四开会讨论了预算。", model="scripted-model"),
            ]
        )
        app = voice_app.VoiceApp(
            llm_provider=providers.DeepSeekLLM(transport_factory=lambda: transport),
            tools=self.executor,
            event_store=self.events,
        )
        app.store = store.ConversationStore(self.base / "chats", self.base / "archive")
        result = app.chat(text="我上次说过什么", web=True, speak=False)
        self.assertEqual(result["reply"], "你上周四开会讨论了预算。")
        self.assertEqual(result["tool_rounds"], 1)
        self.assertEqual(len(transport.calls), 2)
        self.assertIn("recall", [t["function"]["name"] for t in transport.calls[0]["tools"]])
        assistant = app.store.get(result["conversation_id"])["messages"][1]
        self.assertEqual(assistant["tool_rounds"], 1)

    def test_voice_app_web_false_keeps_recall_tool(self) -> None:
        # code-review 修复：web=False 只过滤联网工具（web_search/web_fetch），
        # recall 是**本地**工具、关掉联网后仍可用（M1 验收 3 / A7）。
        import store
        import voice_app

        transport = ScriptedTransport()
        app = voice_app.VoiceApp(
            llm_provider=providers.DeepSeekLLM(transport_factory=lambda: transport),
            tools=self.executor,
            event_store=self.events,
        )
        app.store = store.ConversationStore(self.base / "chats", self.base / "archive")
        app.chat(text="我上次说过什么", web=False, speak=False)
        names = [tool["function"]["name"] for tool in transport.calls[0]["tools"]]
        self.assertEqual(names, ["recall"])


class DummyVoiceApp:
    """组合根测试用：只记录注入参数，不构造真实编排。"""

    def __init__(self, **kwargs) -> None:
        self.kwargs = kwargs


class CompositionRootTests(unittest.TestCase):
    """组合根：SearchTools → RecallToolExecutor（tool 模式）→ SkillsToolExecutor → VoiceApp。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.skills_dir = self.base / "skills"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def run_app(self, *, env_mode: str | None = None, env_files: list[Path] | None = None):
        import llm as llm_module
        import server

        inner = FakeTools()
        patches = [
            mock.patch.object(server, "APP", None),
            mock.patch.object(server, "make_engine", return_value=object()),
            mock.patch.object(server, "SherpaASR", return_value=object()),
            mock.patch.object(server, "DeepSeekLLM", return_value=object()),
            mock.patch.object(server, "SearchTools", return_value=inner),
            mock.patch.object(server, "TurnManager", return_value=object()),
            mock.patch.object(server.voice_app, "VoiceApp", DummyVoiceApp),
            mock.patch.object(server.paths, "EVENTS_DB", self.base / "events.db"),
            mock.patch.object(server.paths, "CHATS_DIR", self.base / "chats"),
            mock.patch.object(server.paths, "ARCHIVE_DIR", self.base / "archive"),
            mock.patch.object(server.paths, "SKILLS_DIR", self.skills_dir),
            mock.patch.object(
                llm_module, "ENV_FILES", env_files or [self.base / "no-such.env"]
            ),
        ]
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(recall.RECALL_MODE_ENV, None)
            if env_mode is not None:
                os.environ[recall.RECALL_MODE_ENV] = env_mode
            try:
                for patch in patches:
                    patch.start()
                app = server.app()
            finally:
                for patch in reversed(patches):
                    patch.stop()
        return app, inner

    @staticmethod
    def close_app(app) -> None:
        app.kwargs["event_store"].close()

    def test_default_mode_wraps_search_tools_with_recall_and_shares_event_store(self) -> None:
        import skills

        app, inner = self.run_app()
        try:
            tools = app.kwargs["tools"]
            # A7 计划内契约变更：工具链 = SkillsToolExecutor(RecallToolExecutor(SearchTools))。
            self.assertIsInstance(tools, skills.SkillsToolExecutor)
            self.assertIsInstance(tools.inner, recall.RecallToolExecutor)
            self.assertIs(tools.inner.inner, inner)
            self.assertIs(tools.inner.gateway, app.kwargs["recall_gateway"])
            self.assertIs(app.kwargs["memory"].store, app.kwargs["event_store"])
            self.assertIs(tools.skills, app.kwargs["skills"])
            names = [tool["function"]["name"] for tool in tools.schemas]
            self.assertEqual(names, ["web_search", "web_fetch", "recall", "read_skill"])
            self.assertEqual(app.kwargs["recall_mode"], "tool")
        finally:
            self.close_app(app)

    def test_off_mode_does_not_attach_recall_tool(self) -> None:
        import skills

        app, inner = self.run_app(env_mode="off")
        try:
            # A7：技能工具始终挂（与 recall 开关无关），只是不包 recall。
            self.assertIsInstance(app.kwargs["tools"], skills.SkillsToolExecutor)
            self.assertIs(app.kwargs["tools"].inner, inner)
            names = [tool["function"]["name"] for tool in app.kwargs["tools"].schemas]
            self.assertEqual(names, ["web_search", "web_fetch", "read_skill"])
            self.assertEqual(app.kwargs["recall_mode"], "off")
        finally:
            self.close_app(app)

    def test_inject_mode_does_not_attach_recall_tool_but_sets_mode(self) -> None:
        import skills

        app, inner = self.run_app(env_mode="inject")
        try:
            self.assertIsInstance(app.kwargs["tools"], skills.SkillsToolExecutor)
            self.assertIs(app.kwargs["tools"].inner, inner)
            self.assertEqual(app.kwargs["recall_mode"], "inject")
        finally:
            self.close_app(app)

    def test_env_file_configures_mode(self) -> None:
        import skills

        env_file = self.base / ".env"
        env_file.write_text(f"{recall.RECALL_MODE_ENV}=inject\n", encoding="utf-8")
        app, inner = self.run_app(env_files=[env_file])
        try:
            self.assertIsInstance(app.kwargs["tools"], skills.SkillsToolExecutor)
            self.assertIs(app.kwargs["tools"].inner, inner)
            self.assertEqual(app.kwargs["recall_mode"], "inject")
        finally:
            self.close_app(app)


if __name__ == "__main__":
    unittest.main()
