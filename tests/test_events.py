"""events.py 的单元测试（stdlib unittest）——A1 事件日志与投影。

跑法（仓库根）：
    & 'D:\\VoxDesk\\.agents\\impl-venv\\Scripts\\python.exe' -m pytest tests/test_events.py -q

只测公共接口：EventStore 的 append/timeline/search/rebuild/migrate/stats，
以及 VoiceApp/组合根的接线。临时目录注入，绝不碰仓库 data/。
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from io import StringIO
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
for candidate in (str(ROOT), str(ROOT / "audio" / "src"), str(ROOT / "tts" / "src")):
    if candidate not in sys.path:
        sys.path.insert(0, candidate)

import store  # noqa: E402
import voice_app  # noqa: E402
from events import EventStore, message_external_key  # noqa: E402
from providers import Reply  # noqa: E402

TZ = timezone(timedelta(hours=8))


def stamp(year: int, month: int, day: int, hour: int = 12, minute: int = 0, second: int = 0) -> str:
    """ISO8601 +08:00 时间戳（与 store.ConversationStore 落库形状一致）。"""
    return datetime(year, month, day, hour, minute, second, tzinfo=TZ).isoformat(timespec="seconds")


class StoreCase(unittest.TestCase):
    """每个用例一个临时库；只经构造器注入路径，不碰仓库 data/。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.db_path = self.base / "events.db"
        self.store = EventStore(self.db_path)

    def tearDown(self) -> None:
        self.store.close()
        self._tmp.cleanup()

    def add_message(self, text: str, *, role: str = "user", conversation_id: str = "c1",
                    created_at: str | None = None, **extra) -> int:
        message = {"role": role, "text": text, "created_at": created_at or stamp(2026, 12, 1)}
        message.update(extra)
        return self.store.append_message(conversation_id, message)

    @staticmethod
    def texts(hits: list[dict]) -> list[str]:
        return [hit["text"] for hit in hits]


class LazyOpenTests(StoreCase):
    def test_constructor_does_not_create_database_file(self):
        self.assertFalse(self.db_path.exists(), "构造 EventStore 不得立刻建库")
        self.assertEqual(self.store.search_messages(""), [])  # 首次使用才建库建表
        self.assertTrue(self.db_path.exists())


class ProjectionTests(StoreCase):
    def test_live_message_round_trip_through_timeline_and_search(self):
        first = self.add_message("晚上吃什么好？", created_at=stamp(2026, 12, 1, 10, 0, 0))
        second = self.add_message(
            "要不吃面？", role="assistant", created_at=stamp(2026, 12, 1, 10, 0, 5),
            response_id="r-1", sources=[], tool_rounds=0, model="fake-model", llm_ms=120,
        )
        self.assertIsInstance(first, int)
        self.assertIsInstance(second, int)
        self.assertNotEqual(first, second)

        timeline = self.store.timeline("c1")
        self.assertEqual([m["role"] for m in timeline], ["user", "assistant"])
        self.assertEqual([m["text"] for m in timeline], ["晚上吃什么好？", "要不吃面？"])
        self.assertEqual([m["seq"] for m in timeline], [1, 2])
        self.assertEqual(timeline[0]["occurred_at"], "2026-12-01T10:00:00+08:00")
        self.assertEqual(timeline[0]["event_date"], "2026-12-01")
        self.assertEqual(timeline[0]["conversation_id"], "c1")
        self.assertIsNone(timeline[0]["response_id"])
        self.assertEqual(timeline[1]["response_id"], "r-1")
        self.assertEqual(self.store.timeline("other"), [])

        hits = self.store.search_messages("面")
        self.assertEqual(self.texts(hits), ["要不吃面？"])
        self.assertEqual(hits[0]["conversation_id"], "c1")
        self.assertEqual(hits[0]["role"], "assistant")
        self.assertEqual(hits[0]["event_date"], "2026-12-01")
        self.assertEqual(hits[0]["seq"], 2)

        stats = self.store.stats()
        self.assertEqual(stats["events"], 2)
        self.assertEqual(stats["messages"], 2)
        self.assertEqual(stats["timeline"], 2)
        self.assertEqual(stats["conversations"], 1)
        self.assertEqual(stats["live"], 2)
        self.assertEqual(stats["migration"], 0)

    def test_event_payload_carries_message_fields(self):
        event_id = self.add_message(
            "回答", role="assistant", created_at=stamp(2026, 12, 1, 10, 0),
            response_id="r-9", sources=[{"url": "https://example.com"}], tool_rounds=2,
            model="m-1", llm_ms=88,
        )
        event = self.store.get_event(event_id)
        self.assertEqual(event["type"], "message")
        self.assertEqual(event["conversation_id"], "c1")
        self.assertEqual(event["response_id"], "r-9")
        self.assertEqual(event["occurred_at"], "2026-12-01T10:00:00+08:00")
        self.assertEqual(event["event_date"], "2026-12-01")
        self.assertEqual(event["source"], "live")
        payload = event["payload"]
        self.assertEqual(payload["role"], "assistant")
        self.assertEqual(payload["text"], "回答")
        self.assertEqual(payload["source"], "live")
        self.assertEqual(payload["created_at"], stamp(2026, 12, 1, 10, 0))
        self.assertEqual(payload["response_id"], "r-9")
        self.assertEqual(payload["sources"], [{"url": "https://example.com"}])
        self.assertEqual(payload["tool_rounds"], 2)
        self.assertEqual(payload["model"], "m-1")
        self.assertEqual(payload["llm_ms"], 88)

    def test_assistant_without_response_id_does_not_get_one(self):
        event_id = self.add_message("无 response_id 的旧回答", role="assistant")
        payload = self.store.get_event(event_id)["payload"]
        self.assertNotIn("response_id", payload)
        self.assertIsNone(self.store.get_event(event_id)["response_id"])

    def test_non_message_events_stay_out_of_projection(self):
        self.store.append_event("signal", conversation_id="c1", payload={"text": "香菜信号"})
        self.assertEqual(self.store.search_messages("香菜"), [])
        self.assertEqual(self.store.timeline("c1"), [])
        stats = self.store.stats()
        self.assertEqual((stats["events"], stats["messages"], stats["timeline"]), (1, 0, 0))


class SearchTests(StoreCase):
    def test_chinese_keywords_two_and_three_chars(self):
        self.add_message("我不吃香菜，记住", conversation_id="c1", created_at=stamp(2026, 12, 1))
        self.add_message("给我一个列表", conversation_id="c2", created_at=stamp(2026, 12, 2))
        self.add_message("这是无关内容", conversation_id="c3", created_at=stamp(2026, 12, 3))

        # 两字关键词（trigram 不可用）走 LIKE 兜底；三字走全文索引。
        self.assertEqual(self.texts(self.store.search_messages("香菜")), ["我不吃香菜，记住"])
        self.assertEqual(self.texts(self.store.search_messages("列表")), ["给我一个列表"])
        self.assertEqual(self.texts(self.store.search_messages("不吃香")), ["我不吃香菜，记住"])
        self.assertEqual(self.store.search_messages("不存在的关键词"), [])
        self.assertEqual(len(self.store.search_messages("")), 3)

    def test_limit_keeps_most_recent_matches_in_chronological_order(self):
        for day in (1, 2, 3, 4, 5):
            self.add_message(f"目标 {day}", conversation_id=f"c{day}", created_at=stamp(2026, 11, day))
        hits = self.store.search_messages("目标", limit=2)
        self.assertEqual([h["event_date"] for h in hits], ["2026-11-04", "2026-11-05"])
        self.assertEqual(self.texts(hits), ["目标 4", "目标 5"])


class TimeFilterTests(StoreCase):
    def setUp(self) -> None:
        super().setUp()
        self.add_message("周一的香菜", conversation_id="c1", created_at=stamp(2026, 11, 30, 9))
        self.add_message("周三的香菜", conversation_id="c2", created_at=stamp(2026, 12, 2, 9))
        self.add_message("周五的香菜", conversation_id="c3", created_at=stamp(2026, 12, 4, 9))

    def test_date_range_is_inclusive(self):
        self.assertEqual(
            self.texts(self.store.search_messages("香菜", since="2026-12-01")),
            ["周三的香菜", "周五的香菜"],
        )
        self.assertEqual(
            self.texts(self.store.search_messages("香菜", until="2026-12-02")),
            ["周一的香菜", "周三的香菜"],
        )
        self.assertEqual(
            self.texts(self.store.search_messages("香菜", since="2026-12-01", until="2026-12-03")),
            ["周三的香菜"],
        )
        self.assertEqual(self.store.search_messages("香菜", since="2026-12-05"), [])

    def test_datetime_bound_includes_exact_instant(self):
        self.assertEqual(
            self.texts(self.store.search_messages("香菜", since=stamp(2026, 12, 2, 9))),
            ["周三的香菜", "周五的香菜"],
        )
        self.assertEqual(
            self.texts(self.store.search_messages("香菜", until=stamp(2026, 12, 2, 9))),
            ["周一的香菜", "周三的香菜"],
        )

    def test_invalid_bound_rejected(self):
        with self.assertRaises(ValueError):
            self.store.search_messages("香菜", since="上周")


class EventDateTests(StoreCase):
    def test_event_date_comes_from_message_created_at_not_write_time(self):
        # 写入顺序与发生顺序相反；测试机“今天”是 2026-12-08。
        self.add_message("十一月的事", created_at=stamp(2026, 11, 20, 23, 30))
        self.add_message("十月的事", created_at=stamp(2026, 10, 5, 8, 0))
        timeline = self.store.timeline("c1")
        self.assertEqual([m["event_date"] for m in timeline], ["2026-11-20", "2026-10-05"])
        self.assertEqual(
            [m["occurred_at"] for m in timeline],
            ["2026-11-20T23:30:00+08:00", "2026-10-05T08:00:00+08:00"],
        )
        self.assertEqual(
            self.texts(self.store.search_messages("事", since="2026-11-01")), ["十一月的事"]
        )
        self.assertEqual(
            self.texts(self.store.search_messages("事", until="2026-11-01")), ["十月的事"]
        )


class AppendTests(StoreCase):
    def test_external_key_makes_append_idempotent(self):
        first = self.store.append_event(
            "signal", conversation_id="c1", response_id="r1",
            payload={"signal": "like"}, external_key="k1",
        )
        second = self.store.append_event(
            "signal", conversation_id="c1", response_id="r1",
            payload={"signal": "dislike"}, external_key="k1",
        )
        self.assertEqual(first, second)
        self.assertEqual(self.store.stats()["events"], 1)
        event = self.store.get_event(first)
        self.assertEqual(event["payload"], {"signal": "like"})
        self.assertEqual(event["source"], "live")
        self.assertEqual(event["type"], "signal")
        self.assertEqual(event["response_id"], "r1")

    def test_events_without_external_key_are_all_appended(self):
        self.store.append_event("signal", conversation_id="c1", payload={"n": 1})
        self.store.append_event("signal", conversation_id="c1", payload={"n": 2})
        self.assertEqual(self.store.stats()["events"], 2)

    def test_unknown_event_id_returns_none(self):
        self.assertIsNone(self.store.get_event(999))

    def test_concurrent_appends_are_serialized(self):
        from concurrent.futures import ThreadPoolExecutor

        def append(index: int) -> int:
            return self.add_message(
                f"并发 {index}", created_at=stamp(2026, 12, 1, 10, 0, index % 60)
            )

        with ThreadPoolExecutor(max_workers=8) as pool:
            ids = list(pool.map(append, range(24)))
        self.assertEqual(len(set(ids)), 24)
        timeline = self.store.timeline("c1")
        self.assertEqual(len(timeline), 24)
        self.assertEqual([m["seq"] for m in timeline], list(range(1, 25)))
        self.assertEqual(self.store.stats()["messages"], 24)


class ListEventsTests(StoreCase):
    """A3 读侧基础：按类型读事件（id 升序、payload 已解析、limit 取最早）。"""

    def seed(self) -> tuple[int, int, int]:
        signal = self.store.append_event(
            "signal", conversation_id="c1", payload={"signal_type": "dislike", "facets": ["length"]}
        )
        message = self.add_message("普通消息")
        candidate = self.store.append_event(
            "candidate", conversation_id="c1", payload={"facet": "format", "confidence": 0.86}
        )
        return signal, message, candidate

    def test_filters_by_type_and_parses_payloads_in_id_order(self):
        signal, _message, candidate = self.seed()
        events = self.store.list_events("signal")
        self.assertEqual([event["id"] for event in events], [signal])
        event = events[0]
        self.assertEqual(event["type"], "signal")
        self.assertEqual(event["conversation_id"], "c1")
        self.assertEqual(event["payload"], {"signal_type": "dislike", "facets": ["length"]})
        self.assertIn("occurred_at", event)
        self.assertIn("event_date", event)

        candidates = self.store.list_events("candidate")
        self.assertEqual([event["id"] for event in candidates], [candidate])
        self.assertEqual(candidates[0]["payload"]["facet"], "format")

        all_events = self.store.list_events()
        self.assertEqual([event["id"] for event in all_events], [signal, _message, candidate])
        self.assertEqual(
            [event["type"] for event in all_events], ["signal", "message", "candidate"]
        )

    def test_unknown_type_and_empty_database_return_empty_list(self):
        self.assertEqual(self.store.list_events("signal"), [])
        self.seed()
        self.assertEqual(self.store.list_events("promotion"), [])

    def test_limit_keeps_earliest_events(self):
        for index in range(3):
            self.store.append_event("signal", payload={"n": index})
        events = self.store.list_events("signal", limit=2)
        self.assertEqual([event["payload"]["n"] for event in events], [0, 1])
        self.assertEqual(self.store.list_events("signal", limit=0), [])

    def test_invalid_type_is_rejected(self):
        with self.assertRaises(ValueError):
            self.store.list_events("")


class RebuildTests(StoreCase):
    def test_rebuild_reproduces_timeline_and_search(self):
        self.add_message("第一句香菜", created_at=stamp(2026, 11, 1))
        self.add_message(
            "回答第一句", role="assistant", created_at=stamp(2026, 11, 1, 12, 0, 1),
            response_id="r1", model="m",
        )
        self.add_message("第二句列表", created_at=stamp(2026, 11, 2))
        before_timeline = self.store.timeline("c1")
        before_search = self.store.search_messages("")
        self.assertEqual(self.store.rebuild(), 3)
        self.assertEqual(self.store.timeline("c1"), before_timeline)
        self.assertEqual(self.store.search_messages(""), before_search)
        self.assertEqual(self.store.rebuild(), 3)  # 重复重建幂等


class MigrationTests(StoreCase):
    """store.py 既有 JSON 会话历史 → source=migration 事件（day-zero 回填）。"""

    ACTIVE_ID = "a" * 32
    ARCHIVE_ID = "b" * 32
    MTIME_ID = "c" * 32

    def setUp(self) -> None:
        super().setUp()
        self.chats = self.base / "chats"
        self.archive = self.base / "archive"
        self.chats.mkdir()
        self.archive.mkdir()
        self._write(
            self.chats,
            {
                "id": self.ACTIVE_ID,
                "title": "旧对话",
                "mode": "general",
                "created_at": "2026-11-01T09:00:00+0800",
                "updated_at": "2026-11-02T10:00:00+0800",
                "messages": [
                    {"role": "user", "text": "旧消息：我不吃香菜", "source": "text",
                     "created_at": "2026-11-01T09:00:00+0800"},
                    {"role": "assistant", "text": "好的，记住了", "model": "old-model",
                     "sources": [], "tool_rounds": 0, "llm_ms": 50,
                     "created_at": "2026-11-01T09:00:05+0800"},
                ],
            },
        )
        self._write(
            self.archive,
            {
                "id": self.ARCHIVE_ID,
                "title": "归档对话",
                "created_at": "2025-06-01T08:00:00+0800",
                "updated_at": "2025-06-02T08:00:00+0800",
                "messages": [
                    {"role": "user", "text": "归档里的列表偏好",
                     "created_at": "2025-06-01T08:00:00+0800"},
                    {"role": "user", "text": "没有时间戳的消息"},  # 退到会话 updated_at
                ],
            },
        )
        mtime = datetime(2024, 3, 5, 12, 0, tzinfo=TZ).timestamp()
        path = self._write(self.chats, {"id": self.MTIME_ID, "messages": [
            {"role": "user", "text": "只有文件 mtime"},
        ]})
        os.utime(path, (mtime, mtime))

    def _write(self, directory: Path, data: dict) -> Path:
        path = directory / f"{data.get('id') or 'chat'}.json"
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return path

    def migrate(self) -> dict:
        return self.store.migrate_legacy_store(self.chats, self.archive)

    def test_backfills_all_messages_with_source_and_fallback_dates(self):
        result = self.migrate()
        self.assertEqual(result["files"], 3)
        self.assertEqual(result["messages"], 5)
        self.assertEqual(result["appended"], 5)
        self.assertEqual(result["existing"], 0)
        self.assertEqual(result["errors"], [])

        active = self.store.timeline(self.ACTIVE_ID)
        self.assertEqual([m["role"] for m in active], ["user", "assistant"])
        self.assertEqual([m["text"] for m in active], ["旧消息：我不吃香菜", "好的，记住了"])
        self.assertEqual(active[0]["occurred_at"], "2026-11-01T09:00:00+08:00")
        self.assertEqual(active[0]["event_date"], "2026-11-01")

        archived = self.store.timeline(self.ARCHIVE_ID)
        self.assertEqual([m["event_date"] for m in archived], ["2025-06-01", "2025-06-02"])
        self.assertEqual([m["text"] for m in archived][-1], "没有时间戳的消息")  # 不过滤

        by_mtime = self.store.timeline(self.MTIME_ID)
        self.assertEqual([m["event_date"] for m in by_mtime], ["2024-03-05"])

        event = self.store.get_event(active[0]["id"])
        self.assertEqual(event["source"], "migration")
        self.assertEqual(event["payload"]["role"], "user")
        self.assertEqual(event["payload"]["text"], "旧消息：我不吃香菜")
        self.assertEqual(event["payload"]["created_at"], "2026-11-01T09:00:00+0800")
        no_stamp = self.store.get_event(archived[1]["id"])
        self.assertEqual(no_stamp["payload"]["created_at"], "2025-06-02T08:00:00+08:00")

        stats = self.store.stats()
        self.assertEqual((stats["migration"], stats["live"]), (5, 0))

    def test_migrated_old_messages_are_searchable(self):
        self.migrate()
        self.assertEqual(
            self.texts(self.store.search_messages("香菜")), ["旧消息：我不吃香菜"]
        )
        self.assertEqual(
            self.texts(self.store.search_messages("列表")), ["归档里的列表偏好"]
        )
        hits = self.store.search_messages("旧消息", since="2026-01-01")
        self.assertEqual([h["conversation_id"] for h in hits], [self.ACTIVE_ID])

    def test_migration_is_idempotent(self):
        self.migrate()
        second = self.migrate()
        self.assertEqual(second["appended"], 0)
        self.assertEqual(second["existing"], 5)
        self.assertEqual(self.store.stats()["events"], 5)
        self.assertEqual(len(self.store.timeline(self.ACTIVE_ID)), 2)

    def test_corrupt_file_is_reported_without_blocking_others(self):
        (self.chats / "bad.json").write_text("{not json", encoding="utf-8")
        result = self.migrate()
        self.assertEqual(result["files"], 4)
        self.assertEqual(result["appended"], 5)
        self.assertEqual(len(result["errors"]), 1)
        self.assertEqual(self.texts(self.store.search_messages("香菜")), ["旧消息：我不吃香菜"])

    def test_rebuild_after_migration_keeps_old_messages(self):
        self.migrate()
        before = self.store.search_messages("")
        self.assertEqual(self.store.rebuild(), 5)
        self.assertEqual(self.store.search_messages(""), before)
        self.assertEqual(
            self.texts(self.store.search_messages("香菜")), ["旧消息：我不吃香菜"]
        )

    def test_default_directories_resolve_at_call_time(self):
        import paths

        with mock.patch.object(paths, "CHATS_DIR", self.chats), mock.patch.object(
            paths, "ARCHIVE_DIR", self.archive
        ):
            result = self.store.migrate_legacy_store()
        self.assertEqual(result["appended"], 5)


class MigrationLiveDedupTests(unittest.TestCase):
    """v3.3.1 回归：迁移不得重复回填已 live 落盘（或旧库无键 live）的消息。

    历史缺陷：`migrate_legacy_store()` 每次启动都全量扫 JSON，幂等只靠旧
    `migrate:<chat>:<i>` 键；live 事件当时没有键 → 每次重启给同一批消息再
    回填一份，timeline/Recall 出现重复。修复：live 写入稳定 `msg:<chat>:<i>`
    键；迁移按「新旧幂等键 +（role,text,occurred_at）内容」去重。
    """

    CHAT_ID = "d" * 32

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.chats = self.base / "chats"
        self.chats.mkdir()
        self.archive = self.base / "archive"
        self.archive.mkdir()
        self.store = EventStore(self.base / "events.db")
        self.addCleanup(self._tmp.cleanup)  # LIFO：先关库、再删临时目录（Windows 锁）
        self.addCleanup(self.store.close)

    def _write_chat(self, messages: list[dict]) -> None:
        data = {
            "id": self.CHAT_ID,
            "title": "重启测试",
            "mode": "general",
            "created_at": "2026-12-01T10:00:00+0800",
            "updated_at": "2026-12-01T10:00:10+0800",
            "messages": messages,
        }
        (self.chats / f"{self.CHAT_ID}.json").write_text(
            json.dumps(data, ensure_ascii=False), encoding="utf-8"
        )

    def _migrate(self) -> dict:
        return self.store.migrate_legacy_store(self.chats, self.archive)

    @staticmethod
    def _messages() -> list[dict]:
        return [
            {"role": "user", "text": "重启前的问题", "source": "text",
             "created_at": "2026-12-01T10:00:00+0800"},
            {"role": "assistant", "text": "重启前的回答", "model": "fake-model",
             "sources": [], "tool_rounds": 0, "llm_ms": 50,
             "created_at": "2026-12-01T10:00:05+0800"},
        ]

    def test_live_events_with_stable_keys_are_not_backfilled(self):
        messages = self._messages()
        self._write_chat(messages)
        for index, message in enumerate(messages):
            self.store.append_message(
                self.CHAT_ID, message, source="live",
                external_key=message_external_key(self.CHAT_ID, index),
            )
        result = self._migrate()
        self.assertEqual((result["appended"], result["existing"]), (0, 2))
        self.assertEqual(self.store.stats()["events"], 2)
        self.assertEqual(len(self.store.timeline(self.CHAT_ID)), 2)

    def test_legacy_live_events_without_keys_deduped_by_content(self):
        messages = self._messages()
        self._write_chat(messages)
        for message in messages:  # 本修复前的 live 写入：无 external_key
            self.store.append_message(self.CHAT_ID, message, source="live")
        result = self._migrate()
        self.assertEqual(result["appended"], 0)
        self.assertEqual(result["existing"], 2)
        self.assertEqual(self.store.stats()["events"], 2)
        self.assertEqual(len(self.store.timeline(self.CHAT_ID)), 2)

    def test_partial_legacy_backfill_only_missing_messages(self):
        four = [
            {"role": "user", "text": "一", "created_at": "2026-12-01T10:00:00+0800"},
            {"role": "assistant", "text": "二", "created_at": "2026-12-01T10:00:01+0800"},
            {"role": "user", "text": "三", "created_at": "2026-12-01T10:00:02+0800"},
            {"role": "assistant", "text": "四", "created_at": "2026-12-01T10:00:03+0800"},
        ]
        self._write_chat(four)
        for index in (0, 1):
            self.store.append_message(
                self.CHAT_ID, four[index], source="live",
                external_key=message_external_key(self.CHAT_ID, index),
            )
        result = self._migrate()
        self.assertEqual((result["appended"], result["existing"]), (2, 2))
        self.assertEqual(len(self.store.timeline(self.CHAT_ID)), 4)
        self.assertEqual(self.store.stats()["events"], 4)

    def test_old_migration_key_is_still_idempotent(self):
        messages = self._messages()
        self._write_chat(messages)
        self.store.append_message(  # 旧版迁移写的键仍被识别
            self.CHAT_ID, messages[0], source="migration",
            external_key=f"migrate:{self.CHAT_ID}:0",
        )
        result = self._migrate()
        self.assertEqual((result["appended"], result["existing"]), (1, 1))
        self.assertEqual(self.store.stats()["events"], 2)


class FakeLLM:
    """LLMProvider fake：固定 Reply，不碰网络/模型。"""

    def __init__(self, text: str = "回答", model: str = "fake-model") -> None:
        self.reply = Reply(text=text, model=model, sources=[], tool_rounds=0)
        self.calls: list[dict] = []

    def complete(self, messages, *, tools=None, max_rounds=3, max_tokens=900, temperature=0.7):
        self.calls.append({"messages": messages, "tools": tools})
        return self.reply


class BrokenEventStore:
    """写入必炸的事件库：验证事件失败不阻断聊天。"""

    def append_message(self, *args, **kwargs):
        raise RuntimeError("events down")


class VoiceAppEventsTests(unittest.TestCase):
    """VoiceApp 落库接线：store.append_turns 成功后追加 user/assistant 事件。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.store = EventStore(self.base / "events.db")
        self.llm = FakeLLM()
        self.app = voice_app.VoiceApp(llm_provider=self.llm, event_store=self.store)
        self.app.store = store.ConversationStore(self.base / "chats", self.base / "archive")

    def tearDown(self) -> None:
        self.store.close()
        self._tmp.cleanup()

    def chat(self, **kw):
        kw.setdefault("web", False)
        kw.setdefault("speak", False)
        kw.setdefault("text", "你好")
        return self.app.chat(**kw)

    def test_chat_appends_user_and_assistant_message_events(self):
        result = self.chat(text="你好")
        conversation_id = result["conversation_id"]
        message_events = self.store.list_events("session.message")
        self.assertEqual(
            [(e["payload"]["data"]["role"], e["payload"]["data"]["text"]) for e in message_events],
            [("user", "你好"), ("assistant", "回答")],
        )

        user_event = message_events[0]
        self.assertEqual(user_event["type"], "session.message")
        self.assertEqual(user_event["source"], "live")
        user_payload = user_event["payload"]["data"]
        self.assertEqual(user_payload["conversation_id"], conversation_id)
        self.assertEqual(user_payload["role"], "user")
        self.assertEqual(user_payload["text"], "你好")
        self.assertEqual(user_payload["source"], "text")
        self.assertIn("created_at", user_payload)
        self.assertNotIn("response_id", user_payload)

        assistant_event = message_events[1]
        assistant_payload = assistant_event["payload"]["data"]
        for key in ("role", "text", "created_at", "sources", "tool_rounds", "model", "llm_ms"):
            self.assertIn(key, assistant_payload)
        self.assertEqual(assistant_payload["role"], "assistant")
        self.assertEqual(assistant_payload["model"], "fake-model")
        self.assertNotIn("response_id", assistant_payload)  # 未开 track_playback

        # 事件时间是消息 created_at（发生日），不是“现在”的写入时间。
        stored = self.app.store.get(conversation_id)["messages"]
        created = datetime.strptime(stored[0]["created_at"], "%Y-%m-%dT%H:%M:%S%z")
        self.assertEqual(user_event["event_date"], created.date().isoformat())
        self.assertEqual(user_event["occurred_at"], created.isoformat(timespec="seconds"))
        self.assertEqual(self.store.stats()["live"], 2)

    def test_track_playback_binds_response_id_on_assistant_event(self):
        result = self.chat(text="绑定回复", track_playback=True)
        message_events = self.store.list_events("session.message")
        self.assertNotIn("response_id", message_events[0]["payload"]["data"])
        assistant_event = message_events[1]
        self.assertEqual(assistant_event["payload"]["data"]["response_id"], result["response_id"])

    def test_event_failure_does_not_break_chat(self):
        app = voice_app.VoiceApp(llm_provider=self.llm, event_store=BrokenEventStore())
        app.store = self.app.store
        out = StringIO()
        with redirect_stdout(out):
            result = app.chat(text="事件库坏了", web=False, speak=False)
        self.assertEqual(result["reply"], "回答")
        self.assertIn("G1 初始化失败", out.getvalue())
        self.assertEqual(len(app.store.get(result["conversation_id"])["messages"]), 2)

    def test_default_event_store_is_created_lazily_and_used(self):
        created: list = []
        lazy_dir = self.base

        class FactoryStore(EventStore):
            def __init__(self) -> None:
                super().__init__(lazy_dir / "lazy-events.db")
                created.append(self)

        with mock.patch.object(voice_app, "EventStore", FactoryStore):
            app = voice_app.VoiceApp(llm_provider=self.llm)
            app.store = self.app.store
            self.assertEqual(created, [])  # 构造不建库
            result = app.chat(text="懒创建", web=False, speak=False)
        self.assertEqual(len(created), 1)
        message_events = created[0].list_events("session.message")
        self.assertEqual(
            [(e["payload"]["data"]["role"], e["payload"]["data"]["text"]) for e in message_events],
            [("user", "懒创建"), ("assistant", "回答")],
        )
        created[0].close()

    def test_live_message_events_carry_stable_keys_and_restart_migration_skips(self):
        # v3.3.1 回归：live 消息带稳定幂等键；重启迁移不得重复回填。
        result = self.chat(text="重启测试")
        conversation_id = result["conversation_id"]
        message_events = self.store.list_events("session.message")
        keys = [e["external_key"] for e in message_events]
        self.assertEqual(len(keys), 2)
        self.assertEqual(len(set(keys)), 2)
        self.assertTrue(all(key.startswith("g1:") for key in keys))
        before = self.store.stats()["events"]
        migrated = self.store.migrate_legacy_store(self.base / "chats", self.base / "archive")
        self.assertEqual(migrated["appended"], 0)
        self.assertEqual(migrated["existing"], 2)
        self.assertEqual(self.store.stats()["events"], before)
        self.assertEqual(len(self.store.list_events("session.message")), 2)


class DummyVoiceApp:
    """组合根测试用：只记录注入参数，不构造真实编排。"""

    def __init__(self, **kwargs) -> None:
        self.kwargs = kwargs


class ServerCompositionTests(unittest.TestCase):
    """组合根（server.app）负责开事件库 + day-zero 回填 + 注入 VoiceApp。"""

    LEGACY_ID = "d" * 32

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.chats = self.base / "chats"
        self.chats.mkdir()
        self.archive = self.base / "archive"
        self.archive.mkdir()
        legacy = {
            "id": self.LEGACY_ID,
            "messages": [
                {"role": "user", "text": "迁移前的旧消息：香菜",
                 "created_at": "2026-11-01T09:00:00+0800"},
            ],
        }
        (self.chats / f"{self.LEGACY_ID}.json").write_text(
            json.dumps(legacy, ensure_ascii=False), encoding="utf-8"
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _patches(self, server) -> list:
        return [
            mock.patch.object(server, "APP", None),
            mock.patch.object(server, "make_engine", return_value=object()),
            mock.patch.object(server, "SherpaASR", return_value=object()),
            mock.patch.object(server, "DeepSeekLLM", return_value=object()),
            mock.patch.object(server, "SearchTools", return_value=object()),
            mock.patch.object(server, "TurnManager", return_value=object()),
            mock.patch.object(server.voice_app, "VoiceApp", DummyVoiceApp),
            mock.patch.object(server.paths, "EVENTS_DB", self.base / "events.db"),
            mock.patch.object(server.paths, "CHATS_DIR", self.chats),
            mock.patch.object(server.paths, "ARCHIVE_DIR", self.archive),
        ]

    def test_app_migrates_legacy_conversations_and_injects_event_store(self):
        import server

        patches = self._patches(server)
        try:
            for patch in patches:
                patch.start()
            app = server.app()
        finally:
            for patch in reversed(patches):
                patch.stop()
        event_store = app.kwargs["event_store"]
        self.assertIsInstance(event_store, EventStore)
        self.assertEqual(
            [m["text"] for m in event_store.timeline(self.LEGACY_ID)],
            ["迁移前的旧消息：香菜"],
        )
        self.assertEqual(event_store.stats()["migration"], 1)
        self.assertEqual(
            [hit["text"] for hit in event_store.search_messages("香菜")],
            ["迁移前的旧消息：香菜"],
        )
        memory = app.kwargs["memory"]
        self.assertEqual(
            [hit["text"] for hit in memory.search_timeline(
                "香菜", as_of=datetime.now(timezone(timedelta(hours=8)))
            )],
            ["迁移前的旧消息：香菜"],
        )
        self.assertIs(app.kwargs["recall_gateway"]._memory, memory)
        self.assertEqual(app.kwargs["recall_mode"], "tool")
        event_store.close()

    def test_app_starts_when_migration_fails(self):
        import events
        import server

        patches = self._patches(server)
        patches.append(
            mock.patch.object(
                events.EventStore, "migrate_legacy_store", side_effect=RuntimeError("db broken")
            )
        )
        out = StringIO()
        try:
            for patch in patches:
                patch.start()
            with redirect_stdout(out):
                app = server.app()
        finally:
            for patch in reversed(patches):
                patch.stop()
        self.assertIn("迁移失败", out.getvalue())
        event_store = app.kwargs["event_store"]
        self.assertIsInstance(event_store, EventStore)
        event_store.close()


if __name__ == "__main__":
    unittest.main()
