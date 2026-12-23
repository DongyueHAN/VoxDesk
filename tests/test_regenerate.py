"""重新生成「就地替换」测试（code-review C 项；design user-signals.md §事件与候选）。

接缝：
- `store.ConversationStore.replace_turns`：原子替换指定 assistant 消息，**不追加**
  user、不改消息条数；保留被替换回答的 `created_at`（该轮发生时间）。
  下标不存在 / 不是 assistant → `ChatNotFound`（404）；参数形状错误 → ValueError（400）。
- `voice_app.chat(regenerate_index=...)`：用「到被替换回答之前的 user 消息为止」
  的历史生成新回答 → 替换旧 assistant → 不追加 user。
- 事件库：**只追加**一条新的 assistant message 事件（payload 带 `replaced_index`
  与 `replaces_response`），不改已有事件；recall 可能同时看到旧/新文本（已记录
  为已知限制）。
- `POST /api/chat` 的 `regenerate_index` 契约：200 就地替换、400 类型错、404 下标错。

纪律：fake LLM/TTS、临时目录、零网络；不写仓库 data/。
"""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
for candidate in (str(ROOT), str(ROOT / "audio" / "src"), str(ROOT / "tts" / "src")):
    if candidate not in sys.path:
        sys.path.insert(0, candidate)

import events  # noqa: E402
import paths  # noqa: E402
import promote  # noqa: E402
import store  # noqa: E402
import voice_app  # noqa: E402
from providers import Reply  # noqa: E402

STAMP = "2026-12-01T10:00:00+0800"


class StoreReplaceTurnTests(unittest.TestCase):
    """`replace_turns` 的存储契约：原子就地替换、不追加、保留时间戳。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name)
        self.store = store.ConversationStore(base / "chats", base / "archive")
        self.chat = self.store.create(mode="general")
        self.chat_id = self.chat["id"]
        self.store.append_turns(
            self.chat_id,
            {"role": "user", "text": "给我三个建议", "created_at": STAMP},
            {"role": "assistant", "text": "1. 第一点\n2. 第二点", "created_at": STAMP},
        )

    def test_replaces_assistant_in_place_without_appending_user(self) -> None:
        data = self.store.replace_turns(
            self.chat_id,
            1,
            {"role": "assistant", "text": "新回答", "created_at": STAMP},
        )
        self.assertEqual(len(data["messages"]), 2)  # 条数不变：没有追加 user
        self.assertEqual(data["messages"][0]["text"], "给我三个建议")
        self.assertEqual(data["messages"][1]["text"], "新回答")
        self.assertEqual(self.store.get(self.chat_id)["messages"][1]["text"], "新回答")

    def test_preserves_old_created_at_by_default(self) -> None:
        old = "2026-12-01T10:00:00+0800"
        data = self.store.replace_turns(
            self.chat_id, 1, {"role": "assistant", "text": "新回答"}
        )
        self.assertEqual(data["messages"][1]["created_at"], old)

    def test_replaces_multiple_fields_atomically(self) -> None:
        assistant = {
            "role": "assistant",
            "text": "新回答",
            "sources": [{"title": "t", "url": "https://example.com", "snippet": "", "date": ""}],
            "usage": {"total_tokens": 9},
            "llm_ms": 123,
        }
        data = self.store.replace_turns(self.chat_id, 1, assistant)
        message = data["messages"][1]
        self.assertEqual(message["sources"][0]["url"], "https://example.com")
        self.assertEqual(message["usage"], {"total_tokens": 9})
        self.assertEqual(message["llm_ms"], 123)

    def test_unknown_or_non_assistant_index_is_not_found(self) -> None:
        for index in (99, -1, 0):  # 0 是 user，不是可替换的回答
            with self.subTest(index=index):
                with self.assertRaises(store.ChatNotFound):
                    self.store.replace_turns(
                        self.chat_id, index, {"role": "assistant", "text": "x"}
                    )

    def test_bad_argument_shapes_are_value_errors(self) -> None:
        for index in (True, "1", 1.5, None):
            with self.subTest(index=index):
                with self.assertRaises(ValueError):
                    self.store.replace_turns(
                        self.chat_id, index, {"role": "assistant", "text": "x"}  # type: ignore[arg-type]
                    )
        with self.assertRaises(ValueError):
            self.store.replace_turns(self.chat_id, 1, "not-a-dict")  # type: ignore[arg-type]
        with self.assertRaises(store.ChatNotFound):
            self.store.replace_turns("f" * 32, 1, {"role": "assistant", "text": "x"})

    def test_does_not_touch_archived_copy(self) -> None:
        self.store.archive(self.chat_id)
        with self.assertRaises(store.ChatNotFound):
            self.store.replace_turns(self.chat_id, 1, {"role": "assistant", "text": "x"})


class FakeLLM:
    """LLMProvider fake：scripted Reply；记录 messages。"""

    def __init__(self, script=None) -> None:
        self.calls: list[dict] = []
        self.script = list(script or [])
        self.default = Reply(text="默认回答", model="fake-model")

    def complete(self, messages, *, tools=None, max_rounds=3, max_tokens=900, temperature=0.7):
        self.calls.append({"messages": messages, "tools": tools, "max_tokens": max_tokens})
        item = self.script.pop(0) if self.script else self.default
        if isinstance(item, Exception):
            raise item
        return item


class FakeTTS:
    signature = "fake|regenerate|rate=0"

    def __init__(self) -> None:
        self.calls: list[tuple[str, Path]] = []

    def voices(self) -> list[str]:
        return ["fake-voice"]

    def synth(self, text: str, out_path) -> None:
        self.calls.append((text, Path(out_path)))
        Path(out_path).write_bytes(b"RIFF-fake-wav")


class RegenerateCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name)
        self.out = base / "out"
        self.out.mkdir()
        self._patches = [
            mock.patch.object(voice_app.paths, "OUT_DIR", self.out),
            mock.patch.object(paths, "EVENTS_DB", base / "events.db"),
        ]
        for patch in self._patches:
            patch.start()
            self.addCleanup(patch.stop)
        self.events = events.EventStore(base / "events.db")
        self.addCleanup(self.events.close)
        self.promotion = promote.PromotionStore(base / "events.db")
        self.addCleanup(self.promotion.close)
        self.chats = store.ConversationStore(base / "chats", base / "archive")
        self.llm = FakeLLM()
        self.tts = FakeTTS()
        self.app = voice_app.VoiceApp(
            tts_engine=self.tts,
            llm_provider=self.llm,
            event_store=self.events,
            promotion=self.promotion,
        )
        self.app.store = self.chats
        # 一个既有会话：user/assistant 两轮（第二轮回答待重新生成）。
        self.chat = self.chats.create(mode="general")
        self.chat_id = self.chat["id"]
        self.chats.append_turns(
            self.chat_id,
            {"role": "user", "text": "第一问", "created_at": STAMP},
            {"role": "assistant", "text": "第一答", "created_at": STAMP},
        )
        self.chats.append_turns(
            self.chat_id,
            {"role": "user", "text": "给我三个建议", "created_at": STAMP},
            {
                "role": "assistant",
                "text": "1. 旧回答\n2. 旧回答",
                "response_id": "resp-old",
                "created_at": STAMP,
            },
        )
        # 既有消息也有 A1 message 事件（真实链路写侧）；重新生成只追加、不删旧事件。
        for message in self.chats.get(self.chat_id)["messages"]:
            self.events.append_message(self.chat_id, message, source="live")

    def regenerate(self, **kwargs) -> dict:
        kwargs.setdefault("conversation_id", self.chat_id)
        kwargs.setdefault("regenerate_index", 3)
        kwargs.setdefault("web", False)
        kwargs.setdefault("speak", False)
        return self.app.chat(**kwargs)


class VoiceAppRegenerateTests(RegenerateCase):
    def test_replaces_the_answer_in_place_and_keeps_history(self) -> None:
        self.llm.script = [Reply(text="新回答（无列表）", model="fake-model")]
        result = self.regenerate()
        self.assertEqual(result["reply"], "新回答（无列表）")
        data = self.chats.get(self.chat_id)
        self.assertEqual(len(data["messages"]), 4)  # 没有追加 user/assistant
        self.assertEqual(data["messages"][3]["text"], "新回答（无列表）")
        self.assertEqual(data["messages"][2]["text"], "给我三个建议")
        self.assertEqual(data["messages"][3]["created_at"], STAMP)  # 保留该轮时间
        self.assertEqual(data["messages"][3]["replaces_response"], "resp-old")

    def test_prompt_uses_history_only_up_to_the_replaced_question(self) -> None:
        self.regenerate()
        messages = self.llm.calls[0]["messages"]
        contents = [(m["role"], m.get("content")) for m in messages]
        self.assertIn(("user", "第一问"), contents)
        self.assertIn(("assistant", "第一答"), contents)
        self.assertEqual(contents[-1], ("user", "给我三个建议"))
        self.assertNotIn(("assistant", "1. 旧回答\n2. 旧回答"), contents)

    def test_appends_one_new_assistant_event_and_keeps_old_events(self) -> None:
        before = self.events.stats()["events"]
        self.regenerate()
        after = self.events.stats()["events"]
        self.assertEqual(after, before + 1)  # 只追加一条新 assistant message 事件
        message_events = self.events.list_events("session.message")
        payload = message_events[-1]["payload"]["data"]
        self.assertEqual(payload["role"], "assistant")
        self.assertEqual(payload["text"], "默认回答")
        self.assertEqual(payload["replaced_index"], 3)
        self.assertEqual(payload["replaces_response"], "resp-old")
        # 旧回答仍保留在旧事件流中；G1 投影也保留新旧两条，只追加不修改。
        legacy = [e["payload"].get("text") for e in self.events.list_events("message")]
        self.assertIn("1. 旧回答\n2. 旧回答", legacy)
        texts = [event["payload"]["data"].get("text") for event in message_events]
        self.assertIn("默认回答", texts)

    def test_response_carries_regenerate_markers_additively(self) -> None:
        result = self.regenerate()
        self.assertIs(result["regenerated"], True)
        self.assertEqual(result["regenerate_index"], 3)
        self.assertEqual(result["conversation_id"], self.chat_id)

    def test_regenerate_does_not_append_user_or_implicit_signal(self) -> None:
        result = self.regenerate(text="别用列表的旧提问")
        self.assertEqual(result["reply"], "默认回答")
        self.assertEqual(self.events.list_events("signal"), [])  # 不重复记隐式信号
        self.assertEqual(len(self.chats.get(self.chat_id)["messages"]), 4)

    def test_invalid_regenerate_index_contract(self) -> None:
        for index in (True, "3", 1.5):
            with self.subTest(index=index), self.assertRaises(ValueError):
                self.regenerate(regenerate_index=index)
        with self.assertRaises(store.ChatNotFound):
            self.regenerate(regenerate_index=99)
        with self.assertRaises(store.ChatNotFound):
            self.regenerate(regenerate_index=2)  # 0-based 2 是 user
        with self.assertRaises(ValueError):
            self.app.chat(conversation_id="", regenerate_index=1, web=False, speak=False)

    def test_regenerate_speaks_new_answer_when_requested(self) -> None:
        result = self.regenerate(speak=True)
        self.assertEqual(self.tts.calls[0][0], "默认回答")
        self.assertEqual(result["audio"], self.tts.calls[0][1].name)


class FakeHttpCase(unittest.TestCase):
    def start_httpd(self) -> None:
        import server

        handler = type("QuietHandler", (server.Handler,), {"log_message": lambda *a: None})
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop_httpd)

    def _stop_httpd(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(2)

    def request(self, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
        connection = HTTPConnection("127.0.0.1", self.httpd.server_port, timeout=5)
        try:
            raw = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers = {"Content-Type": "application/json"} if raw is not None else {}
            connection.request(method, path, raw, headers)
            response = connection.getresponse()
            data = response.read()
            try:
                parsed = json.loads(data.decode("utf-8")) if data else {}
            except (UnicodeDecodeError, json.JSONDecodeError):
                parsed = {}
            return response.status, parsed
        finally:
            connection.close()


class RegenerateHttpTests(RegenerateCase, FakeHttpCase):
    def setUp(self) -> None:
        super().setUp()
        import server

        old_app = server.APP
        server.APP = self.app
        self.addCleanup(setattr, server, "APP", old_app)
        self.start_httpd()

    def test_chat_with_regenerate_index_replaces_in_place(self) -> None:
        status, data = self.request(
            "POST",
            "/api/chat",
            {
                "conversation_id": self.chat_id,
                "regenerate_index": 3,
                "text": "给我三个建议",
                "speak": False,
                "web": False,
            },
        )
        self.assertEqual(status, 200, data)
        self.assertEqual(data["reply"], "默认回答")
        self.assertIs(data["regenerated"], True)
        self.assertEqual(len(self.chats.get(self.chat_id)["messages"]), 4)

    def test_regenerate_index_validation_http_codes(self) -> None:
        status, data = self.request(
            "POST",
            "/api/chat",
            {"conversation_id": self.chat_id, "regenerate_index": "3", "text": "x"},
        )
        self.assertEqual(status, 400, data)

        status, data = self.request(
            "POST",
            "/api/chat",
            {"conversation_id": self.chat_id, "regenerate_index": 99, "text": "x"},
        )
        self.assertEqual(status, 404, data)
        self.assertEqual(data.get("type"), "ChatNotFound")

        status, data = self.request(
            "POST",
            "/api/chat",
            {"conversation_id": self.chat_id, "regenerate_index": 2, "text": "x"},
        )
        self.assertEqual(status, 404, data)

    def test_normal_chat_without_regenerate_index_still_appends(self) -> None:
        status, data = self.request(
            "POST",
            "/api/chat",
            {"conversation_id": self.chat_id, "text": "第三问", "speak": False, "web": False},
        )
        self.assertEqual(status, 200, data)
        self.assertNotIn("regenerated", data)
        self.assertEqual(len(self.chats.get(self.chat_id)["messages"]), 6)


if __name__ == "__main__":
    unittest.main()
