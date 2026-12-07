"""signals.py 与 `POST /api/signals` 的测试（A2 尾注信号面）。

接缝（票面 A2 指定）：
- 路由面：`signals.route_facets` 的属性→子系统路由表（design
  docs/design/user-signals.md §属性维度决定路由）。「音色不是性格」「音色
  不产生 Policy」在这里钉死。
- 写侧面：`signals.record_signal` 经 A1 `EventStore` 追加 `type="signal"`
  事件（facets/文本/learning/回答定位/额度），临时目录注入，不碰仓库 data/。
- HTTP 面：stdlib ``ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)``
  + 临时 store/event_store 的 VoiceApp，验证 200/400/404 与事件可查。

测试不真调模型、不发网络请求、不写仓库 data/。
"""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for candidate in (str(ROOT), str(ROOT / "audio" / "src"), str(ROOT / "tts" / "src")):
    if candidate not in sys.path:
        sys.path.insert(0, candidate)

import signals  # noqa: E402
import store  # noqa: E402
import voice_app  # noqa: E402
from events import EventStore  # noqa: E402
from providers import Reply  # noqa: E402

TZ = timezone(timedelta(hours=8))
STAMP = "2026-12-01T10:00:00+0800"

# design §属性维度决定路由 的独立规格（不 import 实现，避免同义反复）。
EXPECTED_ROUTES = {
    "personality": ("persona", "persona_revision"),
    "tone": ("persona", "persona_revision"),
    "address": ("persona", "persona_revision"),
    "length": ("policy", "policy_candidate"),
    "format": ("policy", "policy_candidate"),
    "structure": ("policy", "policy_candidate"),
    "out_of_scope": ("policy", "policy_constraint"),
    "forbidden_speech": ("policy", "policy_constraint"),
    "timbre": ("tts", "tts_config"),
    "speed": ("tts", "tts_config"),
    "volume": ("tts", "tts_config"),
    "content_error": ("recall", "fact_record"),
    "wrong_fact": ("recall", "fact_record"),
}


class FacetRouterTests(unittest.TestCase):
    """属性→子系统路由表：design 每个属性都覆盖，且不串台。"""

    def test_every_design_facet_routes_to_its_subsystem(self):
        for facet, (target, kind) in EXPECTED_ROUTES.items():
            with self.subTest(facet=facet):
                routes = signals.route_facets([facet])
                self.assertEqual(len(routes), 1)
                route = routes[0]
                self.assertEqual(route["facet"], facet)
                self.assertEqual(route["target"], target)
                self.assertEqual(route["kind"], kind)

    def test_multiple_facets_route_independently(self):
        routes = signals.route_facets(["length", "timbre", "content_error"])
        self.assertEqual([r["facet"] for r in routes], ["length", "timbre", "content_error"])
        self.assertEqual([r["target"] for r in routes], ["policy", "tts", "recall"])

    def test_timbre_is_not_personality_and_produces_no_policy(self):
        timbre = signals.route_facets(["timbre"])
        personality = signals.route_facets(["personality"])
        self.assertEqual([r["target"] for r in timbre], ["tts"])
        self.assertNotIn("policy", [r["target"] for r in timbre])
        self.assertEqual([r["target"] for r in personality], ["persona"])
        self.assertNotEqual(timbre[0]["target"], personality[0]["target"])

    def test_labels_are_chinese_and_unique(self):
        labels = [signals.facet_info(key)["label"] for key in EXPECTED_ROUTES]
        self.assertEqual(len(labels), len(set(labels)))
        self.assertTrue(all(label.strip() for label in labels))
        self.assertEqual(signals.facet_info("length")["label"], "长度")

    def test_unknown_and_malformed_facets_are_rejected(self):
        for bad in ("loudness", "", "Length", "length "):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    signals.route_facets([bad])
        with self.assertRaises(ValueError):
            signals.route_facets("length")  # 字符串不是集合，不能逐字符吞掉
        with self.assertRaises(ValueError):
            signals.route_facets([1])

    def test_duplicate_facets_are_normalized_once(self):
        self.assertEqual(
            [r["facet"] for r in signals.route_facets(["length", "length", "tone"])],
            ["length", "tone"],
        )


class StoreCase(unittest.TestCase):
    """临时事件库 + 临时会话存储；一个用例一个目录。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.events = EventStore(self.base / "events.db")
        self.store = store.ConversationStore(self.base / "chats", self.base / "archive")
        self.chat = self.store.create(mode="general")
        self.conversation_id = self.chat["id"]

    def tearDown(self) -> None:
        self.events.close()
        self._tmp.cleanup()

    def seed_turns(self, *, question: str = "给我一个列表", answer: str = "1. 第一点\n2. 第二点",
                   response_id: str | None = None, usage: dict | None = None) -> None:
        assistant = {
            "role": "assistant",
            "text": answer,
            "sources": [],
            "tool_rounds": 0,
            "model": "fake-model",
            "llm_ms": 10,
            "created_at": STAMP,
        }
        if response_id is not None:
            assistant["response_id"] = response_id
        if usage is not None:
            assistant["usage"] = usage
        self.store.append_turns(
            self.conversation_id,
            {"role": "user", "text": question, "source": "text", "created_at": STAMP},
            assistant,
        )

    def signal(self, **kwargs):
        kwargs.setdefault("signal_type", "dislike")
        kwargs.setdefault("conversation_id", self.conversation_id)
        kwargs.setdefault("response_index", 1)
        return signals.record_signal(self.events, self.store, **kwargs)

    def stored_messages(self, conversation_id: str | None = None) -> list[dict]:
        return self.store.get(conversation_id or self.conversation_id)["messages"]


class RecordSignalTests(StoreCase):
    """不喜欢 + 多选属性 → 一条带属性、可定位到那条回答的 signal 事件。"""

    def test_dislike_with_facets_writes_one_locatable_signal_event(self):
        self.seed_turns()
        result = self.signal(facets=["length", "format"], text="太长了，别用列表")

        event_id = result["event_id"]
        self.assertIsInstance(event_id, int)
        event = self.events.get_event(event_id)
        self.assertEqual(event["type"], "signal")
        self.assertEqual(event["conversation_id"], self.conversation_id)
        self.assertIsNone(event["response_id"])
        self.assertEqual(event["source"], "live")
        payload = event["payload"]
        self.assertEqual(payload["signal_type"], "dislike")
        self.assertEqual(payload["facets"], ["length", "format"])
        self.assertEqual(payload["text"], "太长了，别用列表")
        self.assertTrue(payload["learning"])
        self.assertFalse(payload["needs_classification"])
        self.assertEqual(payload["answer"]["response_index"], 1)
        self.assertIsNone(payload["answer"]["response_id"])
        self.assertEqual(payload["answer"]["created_at"], STAMP)

        # 事件里的定位能解析回那条 assistant 回答。
        target = self.stored_messages()[payload["answer"]["response_index"]]
        self.assertEqual(target["role"], "assistant")
        self.assertEqual(target["text"], "1. 第一点\n2. 第二点")

        # 响应 additive：属性路由与 design 一致。
        self.assertEqual(result["signal_type"], "dislike")
        self.assertTrue(result["learning"])
        self.assertEqual(
            [(route["facet"], route["target"], route["kind"]) for route in result["facets"]],
            [
                ("length", "policy", "policy_candidate"),
                ("format", "policy", "policy_candidate"),
            ],
        )

    def test_signal_events_stay_out_of_message_projection(self):
        self.seed_turns()
        self.signal(facets=["length"])
        self.assertEqual(self.events.timeline(self.conversation_id), [])
        stats = self.events.stats()
        self.assertEqual((stats["events"], stats["messages"]), (1, 0))

    def test_answer_can_be_resolved_by_response_id(self):
        self.seed_turns(response_id="r-abc")
        result = self.signal(response_index=None, response_id="r-abc", facets=["tone"])
        event = self.events.get_event(result["event_id"])
        self.assertEqual(event["response_id"], "r-abc")
        payload = event["payload"]
        self.assertEqual(payload["answer"]["response_index"], 1)
        self.assertEqual(payload["answer"]["response_id"], "r-abc")

    def test_mismatched_response_id_is_rejected(self):
        self.seed_turns(response_id="r-abc")
        with self.assertRaises(ValueError):
            self.signal(response_index=1, response_id="r-other")

    def test_usage_is_carried_when_the_answer_has_it(self):
        usage = {"prompt_tokens": 12, "completion_tokens": 20, "total_tokens": 32,
                 "cache_hit_tokens": 8}
        self.seed_turns(usage=usage)
        event = self.events.get_event(self.signal(facets=["length"])["event_id"])
        self.assertEqual(event["payload"]["usage"], usage)

    def test_answer_without_usage_omits_the_key(self):
        self.seed_turns()
        event = self.events.get_event(self.signal(facets=["length"])["event_id"])
        self.assertNotIn("usage", event["payload"])

    def test_pure_negative_signal_is_recorded_with_empty_facets(self):
        self.seed_turns()
        result = self.signal(facets=[], text="")
        event = self.events.get_event(result["event_id"])
        payload = event["payload"]
        self.assertEqual(payload["facets"], [])
        self.assertEqual(payload["text"], "")
        self.assertTrue(payload["learning"])
        self.assertFalse(payload["needs_classification"])
        self.assertEqual(result["facets"], [])

    def test_text_without_facets_is_marked_for_a3_classification(self):
        self.seed_turns()
        result = self.signal(facets=[], text="说话太啰嗦了")
        payload = self.events.get_event(result["event_id"])["payload"]
        self.assertEqual(payload["facets"], [])
        self.assertEqual(payload["text"], "说话太啰嗦了")
        self.assertTrue(payload["needs_classification"])
        self.assertTrue(payload["learning"])

    def test_like_and_regenerate_are_learning_signals(self):
        self.seed_turns()
        for signal_type in ("like", "regenerate"):
            with self.subTest(signal_type=signal_type):
                result = self.signal(signal_type=signal_type)
                event = self.events.get_event(result["event_id"])
                self.assertTrue(event["payload"]["learning"])
                self.assertEqual(event["payload"]["signal_type"], signal_type)

    def test_regenerate_records_replaces_locator(self):
        self.seed_turns()
        result = self.signal(signal_type="regenerate")
        payload = self.events.get_event(result["event_id"])["payload"]
        self.assertEqual(payload["replaces"]["response_index"], 1)
        self.assertEqual(payload["replaces"]["created_at"], STAMP)
        self.assertEqual(payload["answer"], payload["replaces"])

    def test_copy_and_replay_are_weak_telemetry_only(self):
        self.seed_turns()
        for signal_type in ("copy", "replay"):
            with self.subTest(signal_type=signal_type):
                result = self.signal(signal_type=signal_type)
                event = self.events.get_event(result["event_id"])
                self.assertFalse(event["payload"]["learning"])
                self.assertFalse(event["payload"]["needs_classification"])

    def test_occurred_at_is_passed_to_the_event(self):
        self.seed_turns()
        result = self.signal(facets=["tone"], occurred_at="2026-11-30T09:30:00+08:00")
        event = self.events.get_event(result["event_id"])
        self.assertEqual(event["occurred_at"], "2026-11-30T09:30:00+08:00")
        self.assertEqual(event["event_date"], "2026-11-30")

    def test_archived_conversation_is_still_addressable(self):
        self.seed_turns()
        self.store.archive(self.conversation_id)
        result = self.signal(facets=["length"])
        self.assertEqual(result["conversation_id"], self.conversation_id)
        self.assertEqual(self.events.get_event(result["event_id"])["event_type" if False else "conversation_id"],
                         self.conversation_id)

    def test_validation_errors(self):
        self.seed_turns()
        cases = {
            "unknown signal type": dict(signal_type="hate"),
            "unknown facet": dict(facets=["loudness"]),
            "text too long": dict(text="太" * (signals.MAX_TEXT_CHARS + 1)),
            "missing locator": dict(response_index=None, response_id=None),
            "bad index type": dict(response_index="1"),
            "negative index": dict(response_index=-1),
            "missing conversation": dict(conversation_id=""),
            "facets not a list": dict(facets={"length"}),
            "text not a string": dict(text=123),
        }
        for name, overrides in cases.items():
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    self.signal(**overrides)

    def test_missing_conversation_and_answer_are_not_found(self):
        self.seed_turns()
        with self.assertRaises(store.ChatNotFound):
            self.signal(conversation_id="f" * 32)
        with self.assertRaises(store.ChatNotFound):
            self.signal(response_index=9)
        with self.assertRaises(store.ChatNotFound):
            self.signal(response_index=0)  # 0 是 user 消息，不是回答


class FakeLLM:
    """LLMProvider fake：固定 Reply，不碰网络/模型。"""

    def complete(self, messages, *, tools=None, max_rounds=3, max_tokens=900, temperature=0.7):
        return Reply(text="回答", model="fake-model", sources=[], tool_rounds=0)


class HttpCase(unittest.TestCase):
    """起端口 0 的本地 handler，收尾保证线程与监听都关掉。"""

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


class SignalsApiTests(HttpCase):
    """`POST /api/signals`：200 可查、400 校验、404 定位失败。"""

    def setUp(self) -> None:
        import server

        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name)
        self.event_store = EventStore(base / "events.db")
        self.addCleanup(self.event_store.close)
        self.app = voice_app.VoiceApp(llm_provider=FakeLLM(), event_store=self.event_store)
        self.app.store = store.ConversationStore(base / "chats", base / "archive")
        old_app = server.APP
        server.APP = self.app
        self.addCleanup(setattr, server, "APP", old_app)
        self.start_httpd()
        self.conversation_id = self.chat("给我一个列表")["conversation_id"]
        self.events_after_chat = self.event_store.stats()["events"]

    def chat(self, text: str = "你好", **kwargs) -> dict:
        kwargs.setdefault("web", False)
        kwargs.setdefault("speak", False)
        return self.app.chat(text=text, **kwargs)

    def post_signal(self, **body) -> tuple[int, dict]:
        body.setdefault("conversation_id", self.conversation_id)
        if "response_index" not in body and "response_id" not in body:
            body["response_index"] = 1
        return self.request("POST", "/api/signals", body)

    def test_dislike_with_facets_records_queryable_event_pointing_at_the_answer(self):
        status, data = self.post_signal(
            signal_type="dislike", response_index=1,
            facets=["length", "format"], text="太长了，别用列表",
        )
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertEqual(data["signal_type"], "dislike")
        self.assertTrue(data["learning"])
        self.assertEqual(
            [(route["facet"], route["target"]) for route in data["facets"]],
            [("length", "policy"), ("format", "policy")],
        )

        event = self.event_store.get_event(data["event_id"])
        self.assertEqual(event["type"], "signal")
        self.assertEqual(event["conversation_id"], self.conversation_id)
        self.assertEqual(event["payload"]["facets"], ["length", "format"])
        self.assertEqual(event["payload"]["text"], "太长了，别用列表")
        answer_index = event["payload"]["answer"]["response_index"]
        messages = self.app.store.get(self.conversation_id)["messages"]
        self.assertEqual(messages[answer_index]["role"], "assistant")
        self.assertEqual(event["payload"]["answer"]["created_at"], messages[answer_index]["created_at"])

    def test_pure_negative_signal_is_accepted(self):
        status, data = self.post_signal(signal_type="dislike", facets=[], text="")
        self.assertEqual(status, 200)
        payload = self.event_store.get_event(data["event_id"])["payload"]
        self.assertEqual(payload["facets"], [])
        self.assertFalse(payload["needs_classification"])

    def test_text_only_dislike_is_accepted_and_flagged_for_a3(self):
        status, data = self.post_signal(signal_type="dislike", facets=[], text="别这么啰嗦")
        self.assertEqual(status, 200)
        payload = self.event_store.get_event(data["event_id"])["payload"]
        self.assertTrue(payload["needs_classification"])
        self.assertTrue(payload["learning"])

    def test_copy_and_replay_are_not_learning_signals(self):
        for signal_type in ("copy", "replay"):
            with self.subTest(signal_type=signal_type):
                status, data = self.post_signal(signal_type=signal_type)
                self.assertEqual(status, 200)
                self.assertFalse(data["learning"])
                self.assertFalse(self.event_store.get_event(data["event_id"])["payload"]["learning"])

    def test_unknown_signal_type_is_400(self):
        status, data = self.post_signal(signal_type="hate")
        self.assertEqual(status, 400)
        self.assertEqual(data.get("type"), "ValueError")
        self.assertEqual(self.event_store.stats()["events"], self.events_after_chat)

    def test_unknown_facet_is_400(self):
        status, _ = self.post_signal(signal_type="dislike", facets=["loudness"])
        self.assertEqual(status, 400)

    def test_missing_conversation_is_404(self):
        status, data = self.post_signal(signal_type="dislike", conversation_id="f" * 32, facets=["length"])
        self.assertEqual(status, 404)
        self.assertEqual(data.get("type"), "ChatNotFound")

    def test_unresolvable_answer_is_404(self):
        status, _ = self.post_signal(signal_type="dislike", response_index=99)
        self.assertEqual(status, 404)

    def test_missing_locator_is_400(self):
        status, _ = self.post_signal(
            signal_type="dislike", response_index=None, response_id=None, facets=["length"]
        )
        self.assertEqual(status, 400)

    def test_rejects_oversized_text(self):
        status, _ = self.post_signal(
            signal_type="dislike", facets=["length"], text="太" * (signals.MAX_TEXT_CHARS + 1)
        )
        self.assertEqual(status, 400)


class ImplicitCorrectionDetectionTests(unittest.TestCase):
    """隐式纠正启发式（M1 用户故事 1）：只判断「像不像一次纠正」，不判属性。"""

    def test_common_correction_phrases_are_detected(self):
        cases = {
            "别用列表": "别用列表",
            "不要用列表了": "不要用列表了",
            "以后不要用列表": "以后不要用列表",
            "别用编号": "别用编号",
            "别列清单": "别列清单",
            "别分条": "别分条",
            "不用列表": "不用列表",
            "太长了": "太长了",
            "太啰嗦了": "太啰嗦了",
            "说短点": "说短点",
            "简短一点": "简短一点",
            "别这样": "别这样",
            "语气太冲了": "语气太冲了",
            "别叫我宝贝": "别叫我宝贝",
            "别说这个": "别说这个",
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(signals.detect_implicit_correction(text), expected)

    def test_correction_is_extracted_from_a_longer_message(self):
        # 纠正只占一句：返回命中的那个分句，不是整条消息（也不含后面的提问）。
        self.assertEqual(
            signals.detect_implicit_correction("别用列表。给我三个提高睡眠质量的建议。"),
            "别用列表",
        )
        self.assertEqual(
            signals.detect_implicit_correction("给我几个建议，不要太长，谢谢"),
            "不要太长",
        )
        self.assertEqual(
            signals.detect_implicit_correction("说的太啰嗦了，再给我三个建议"),
            "说的太啰嗦了",
        )

    def test_correction_clause_is_truncated(self):
        detected = signals.detect_implicit_correction("别用列表，" + "长" * 500)
        self.assertIsNotNone(detected)
        self.assertLessEqual(len(detected), signals.MAX_IMPLICIT_CORRECTION_CHARS)

    def test_normal_messages_are_not_corrections(self):
        negatives = [
            "你好",
            "给我三个提高睡眠质量的建议。",
            "今天天气怎么样？",
            "我喜欢你用列表的方式，很清楚。",
            "上次说的旅行计划是什么？",
            "不要忘记带钥匙。",
            "这个列表不错。",
            "不用麻烦了，谢谢。",
            "帮我总结一下这篇文章。",
            "第一、二条我没看懂，能解释一下吗？",
            "",
            "   ",
            None,
            123,
        ]
        for text in negatives:
            with self.subTest(text=text):
                self.assertIsNone(signals.detect_implicit_correction(text))


class RecordImplicitSignalTests(StoreCase):
    """隐式纠正写侧：只追加 learning 信号，facets 为空、待 A3 分类。"""

    def test_with_previous_answer_records_locatable_implicit_signal(self):
        self.seed_turns(response_id="resp-1")
        result = signals.record_implicit_signal(
            self.events,
            self.store,
            conversation_id=self.conversation_id,
            text="别用列表",
            response_index=1,
        )
        self.assertEqual(result["signal_type"], signals.IMPLICIT_SIGNAL_TYPE)
        self.assertTrue(result["learning"])
        self.assertTrue(result["needs_classification"])
        self.assertTrue(result["implicit"])
        event = self.events.get_event(result["event_id"])
        self.assertEqual(event["type"], "signal")
        self.assertEqual(event["conversation_id"], self.conversation_id)
        self.assertEqual(event["response_id"], "resp-1")
        payload = event["payload"]
        self.assertEqual(payload["signal_type"], "implicit_correction")
        self.assertEqual(payload["text"], "别用列表")
        self.assertEqual(payload["facets"], [])
        self.assertIs(payload["learning"], True)
        self.assertIs(payload["needs_classification"], True)
        self.assertIs(payload["implicit"], True)
        self.assertEqual(payload["answer"]["response_index"], 1)
        self.assertEqual(payload["answer"]["response_id"], "resp-1")
        # 隐式信号不进 message 投影（只按 type="signal" 读侧可见）。
        self.assertEqual(self.events.stats()["events"], 1)  # 只有这条 signal

    def test_first_turn_without_previous_answer_still_records(self):
        result = signals.record_implicit_signal(
            self.events,
            self.store,
            conversation_id=self.conversation_id,
            text="别用列表",
        )
        payload = self.events.get_event(result["event_id"])["payload"]
        self.assertIsNone(payload["answer"])
        self.assertFalse(self.events.timeline(self.conversation_id))  # 不改投影

    def test_validation_errors(self):
        with self.assertRaises(ValueError):
            signals.record_implicit_signal(
                self.events, self.store, conversation_id="", text="别用列表"
            )
        with self.assertRaises(ValueError):
            signals.record_implicit_signal(
                self.events, self.store, conversation_id=self.conversation_id, text="  "
            )
        with self.assertRaises(store.ChatNotFound):
            signals.record_implicit_signal(
                self.events, self.store, conversation_id=self.conversation_id, text="别用列表",
                response_index=99,
            )
        self.assertEqual(self.events.list_events("signal"), [])


if __name__ == "__main__":
    unittest.main()
