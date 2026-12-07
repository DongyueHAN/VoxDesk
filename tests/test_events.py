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
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
for candidate in (str(ROOT), str(ROOT / "audio" / "src"), str(ROOT / "tts" / "src")):
    if candidate not in sys.path:
        sys.path.insert(0, candidate)

from events import EventStore  # noqa: E402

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


if __name__ == "__main__":
    unittest.main()
