"""C2 usage 归一化与落库：厂商原始 usage → 统一 tokens 形状（spec：docs/spec/llm-providers.md）。

测试面（ADR-0012 内部 seam）：
- `usage.normalize_usage(raw, template)` 是纯函数：tokens 三键 + 可选
  `cache_hit_tokens`；字段缺失 / 坏值**不产出该键**（不补零、不猜），
  无 usage / 空 → None；未知厂商字段路径容错（不抛）。
- 归一化只发生在 `providers.DeepSeekLLM.complete` 出口：transport（C1 假 HTTP
  测试面）继续返回原始 usage；`Reply` 仍 frozen，`dataclasses.replace` 换 usage。
- 落库：`voice_app._persist` 的 assistant 消息带 `usage`（仅当非 None）；
  `/api/chat` 响应**总是**带 `usage` 键（值可为 null），A2 额度按钮据此显隐。
- 端到端：假厂商 HTTP 响应带缓存字段 → 归一化 → 落库后 `store.get` 可读到
  `cache_hit_tokens`；不带的读不到该键。

不接真厂商、不发外网请求（纯数据表 / fake transport / 本地假厂商端口 0）。

跑法（仓库根）：
    & 'D:\\VoxDesk\\.agents\\impl-venv\\Scripts\\python.exe' -m pytest tests/test_usage_normalization.py -q
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import unittest
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
for candidate in (str(ROOT), str(ROOT / "audio" / "src"), str(ROOT / "tts" / "src")):
    if candidate not in sys.path:
        sys.path.insert(0, candidate)

import events  # noqa: E402
import llm  # noqa: E402
import llm_templates  # noqa: E402
import providers  # noqa: E402
import store  # noqa: E402
import usage  # noqa: E402
import voice_app  # noqa: E402
from llm import ChatReply  # noqa: E402
from providers import DeepSeekLLM, Reply  # noqa: E402

DEEPSEEK = llm_templates.BY_NAME["deepseek"]
CLAUDE = llm_templates.BY_NAME["claude"]
NO_ENV_FILES = [ROOT / "tests" / "_no_such_env_file.env"]

OPENAI_STYLE_USAGE = {"prompt_tokens": 3, "completion_tokens": 5, "total_tokens": 8}
DEEPSEEK_CACHED = {**OPENAI_STYLE_USAGE, "prompt_cache_hit_tokens": 2}
NESTED_CACHED = {
    **OPENAI_STYLE_USAGE,
    "prompt_tokens_details": {"cached_tokens": 2},
}
CLAUDE_USAGE = {"input_tokens": 4, "output_tokens": 6, "cache_read_input_tokens": 2}

NORMALIZED_THREE = {"prompt_tokens": 3, "completion_tokens": 5, "total_tokens": 8}


class OpenAIFamilyNormalizationTests(unittest.TestCase):
    """OpenAI 兼容族：平铺三键 + 厂商缓存字段（deepseek 平铺 / 其余嵌套）。"""

    def test_deepseek_flat_cache_field(self) -> None:
        self.assertEqual(
            usage.normalize_usage(DEEPSEEK_CACHED, DEEPSEEK),
            {**NORMALIZED_THREE, "cache_hit_tokens": 2},
        )

    def test_openai_qwen_glm_nested_cached_tokens(self) -> None:
        for name in ("openai", "qwen", "glm"):
            with self.subTest(template=name):
                self.assertEqual(
                    usage.normalize_usage(NESTED_CACHED, llm_templates.BY_NAME[name]),
                    {**NORMALIZED_THREE, "cache_hit_tokens": 2},
                )

    def test_missing_cache_field_produces_no_key(self) -> None:
        for name in ("openai", "qwen", "deepseek", "glm"):
            with self.subTest(template=name):
                result = usage.normalize_usage(OPENAI_STYLE_USAGE, llm_templates.BY_NAME[name])
                self.assertEqual(result, NORMALIZED_THREE)
                self.assertNotIn("cache_hit_tokens", result)

    def test_zero_cache_hit_still_produced(self) -> None:
        # 字段存在就是信号（命中 0 也是缓存信息）；显示侧按「键存在」显隐。
        raw = {**OPENAI_STYLE_USAGE, "prompt_cache_hit_tokens": 0}
        self.assertEqual(
            usage.normalize_usage(raw, DEEPSEEK),
            {**NORMALIZED_THREE, "cache_hit_tokens": 0},
        )

    def test_partial_usage_only_returns_present_keys(self) -> None:
        self.assertEqual(usage.normalize_usage({"total_tokens": 8}, DEEPSEEK), {"total_tokens": 8})
        self.assertEqual(
            usage.normalize_usage({"completion_tokens": 0}, DEEPSEEK), {"completion_tokens": 0}
        )
        self.assertEqual(
            usage.normalize_usage({"prompt_cache_hit_tokens": 1}, DEEPSEEK),
            {"cache_hit_tokens": 1},
        )


class ClaudeNormalizationTests(unittest.TestCase):
    """Anthropic 字段名映射到统一 tokens；不返回的合计不产出（不补零、不猜）。"""

    def test_claude_usage_mapped_to_normalized_tokens(self) -> None:
        result = usage.normalize_usage(CLAUDE_USAGE, CLAUDE)
        self.assertEqual(
            result,
            {"prompt_tokens": 4, "completion_tokens": 6, "cache_hit_tokens": 2},
        )
        self.assertNotIn("total_tokens", result)  # Anthropic 不返合计：不补零、不猜

    def test_claude_without_cache_field(self) -> None:
        result = usage.normalize_usage({"input_tokens": 4, "output_tokens": 6}, CLAUDE)
        self.assertEqual(result, {"prompt_tokens": 4, "completion_tokens": 6})

    def test_claude_accepts_openai_style_token_names_as_fallback(self) -> None:
        # 容错：只要字段能对上，不因模板族严格拒绝（网关转名的假响应）。
        raw = {"prompt_tokens": 3, "completion_tokens": 5, "cache_read_input_tokens": 1}
        self.assertEqual(
            usage.normalize_usage(raw, CLAUDE),
            {"prompt_tokens": 3, "completion_tokens": 5, "cache_hit_tokens": 1},
        )


class NormalizeUsageEdgeCaseTests(unittest.TestCase):
    """无 usage / 空 / 未知路径 / 坏值：返回 None 或不产出键，绝不抛异常。"""

    def test_no_usage_returns_none(self) -> None:
        for raw in (None, {}, [], "usage", 5, 3.5):
            with self.subTest(raw=raw):
                self.assertIsNone(usage.normalize_usage(raw, DEEPSEEK))

    def test_unrecognized_fields_only_returns_none(self) -> None:
        self.assertIsNone(usage.normalize_usage({"foo": 1, "bar": 2}, DEEPSEEK))
        self.assertIsNone(usage.normalize_usage({"foo": "bar"}, CLAUDE))

    def test_none_template_normalizes_tokens_without_cache(self) -> None:
        self.assertEqual(usage.normalize_usage(OPENAI_STYLE_USAGE, None), NORMALIZED_THREE)
        self.assertEqual(
            usage.normalize_usage(DEEPSEEK_CACHED, None), NORMALIZED_THREE
        )  # 无模板就没有缓存路径可解析

    def test_broken_nested_paths_tolerated(self) -> None:
        openai = llm_templates.BY_NAME["openai"]
        self.assertEqual(usage.normalize_usage({"prompt_tokens_details": 5}, openai), None)
        self.assertEqual(usage.normalize_usage({"prompt_tokens_details": None}, openai), None)
        self.assertEqual(
            usage.normalize_usage({"prompt_tokens_details": {"cached_tokens": -1}}, openai),
            None,
        )

    def test_bad_values_do_not_produce_keys(self) -> None:
        bad_cases = [
            ("prompt_tokens", -1),
            ("prompt_tokens", True),  # bool 不算数字
            ("prompt_tokens", "3"),  # 不把字符串猜成数字
            ("prompt_tokens", 3.5),  # 小数不取整猜
            ("prompt_tokens", float("nan")),
            ("prompt_tokens", float("inf")),
            ("completion_tokens", None),
        ]
        for field, bad in bad_cases:
            with self.subTest(field=field, bad=bad):
                self.assertIsNone(usage.normalize_usage({field: bad}, DEEPSEEK))

    def test_integer_valued_float_normalized_to_int(self) -> None:
        # 部分网关会把 JSON 数字解成 float；整数值转 int（非整数值不猜）。
        result = usage.normalize_usage({"prompt_tokens": 8.0, "total_tokens": 8.5}, DEEPSEEK)
        self.assertEqual(result, {"prompt_tokens": 8})
        self.assertIsInstance(result["prompt_tokens"], int)

    def test_raw_dict_not_mutated(self) -> None:
        raw = json.loads(json.dumps(DEEPSEEK_CACHED))
        usage.normalize_usage(raw, DEEPSEEK)
        self.assertEqual(raw, DEEPSEEK_CACHED)

    def test_full_response_shape_tolerated(self) -> None:
        # 防御性容错：raw 若是完整响应（顶层含 usage），缓存路径照样可解析。
        self.assertEqual(
            usage.normalize_usage({"usage": {"prompt_cache_hit_tokens": 2}}, DEEPSEEK),
            {"cache_hit_tokens": 2},
        )


# ============================================================== provider 出口归一化


class FakeTransport:
    """内部 seam fake：单轮 transport 返回 canned `ChatReply`。"""

    def __init__(self, reply: ChatReply, *, template=None, expose_template: bool = True) -> None:
        self.reply = reply
        self.calls: list[dict] = []
        if expose_template:
            self.template = template

    def chat(self, messages, *, tools=None, max_tokens=900, temperature=0.7):
        self.calls.append({"messages": messages, "tools": tools})
        return self.reply


def make_adapter(reply: ChatReply, *, template=None, expose_template: bool = True) -> DeepSeekLLM:
    transport = FakeTransport(reply, template=template, expose_template=expose_template)
    return DeepSeekLLM(transport_factory=lambda: transport)


class ProviderUsageNormalizationTests(unittest.TestCase):
    """归一化在 `DeepSeekLLM.complete` 出口：transport 原始 usage 进，归一化 Reply 出。"""

    def test_complete_normalizes_with_transport_template(self) -> None:
        reply = make_adapter(
            ChatReply(text="回答", model="fake-model", usage=DEEPSEEK_CACHED),
            template=DEEPSEEK,
        ).complete([{"role": "user", "content": "hi"}])
        self.assertIsInstance(reply, Reply)
        self.assertEqual(
            reply.usage, {**NORMALIZED_THREE, "cache_hit_tokens": 2}
        )
        self.assertEqual(reply.text, "回答")
        self.assertEqual(reply.model, "fake-model")
        self.assertGreaterEqual(reply.llm_ms, 0.0)

    def test_complete_normalizes_claude_raw_usage(self) -> None:
        reply = make_adapter(
            ChatReply(text="回答", usage=CLAUDE_USAGE), template=CLAUDE
        ).complete([{"role": "user", "content": "hi"}])
        self.assertEqual(
            reply.usage,
            {"prompt_tokens": 4, "completion_tokens": 6, "cache_hit_tokens": 2},
        )

    def test_complete_no_usage_stays_none(self) -> None:
        reply = make_adapter(ChatReply(text="回答", usage=None), template=DEEPSEEK).complete(
            [{"role": "user", "content": "hi"}]
        )
        self.assertIsNone(reply.usage)

    def test_complete_usage_without_cache_has_no_cache_key(self) -> None:
        reply = make_adapter(
            ChatReply(text="回答", usage=OPENAI_STYLE_USAGE), template=DEEPSEEK
        ).complete([{"role": "user", "content": "hi"}])
        self.assertEqual(reply.usage, NORMALIZED_THREE)
        self.assertNotIn("cache_hit_tokens", reply.usage)

    def test_complete_bad_usage_tolerated_as_none(self) -> None:
        for raw in ("garbage", {"prompt_tokens": "bad"}, {}):
            with self.subTest(raw=raw):
                reply = make_adapter(ChatReply(text="回答", usage=raw), template=DEEPSEEK).complete(
                    [{"role": "user", "content": "hi"}]
                )
                self.assertIsNone(reply.usage)

    def test_complete_falls_back_to_current_template_for_transport_without_one(self) -> None:
        with mock.patch.object(llm, "ENV_FILES", NO_ENV_FILES), mock.patch.dict(
            os.environ, {llm_templates.TEMPLATE_ENV: "glm"}, clear=False
        ):
            reply = make_adapter(
                ChatReply(text="回答", usage=NESTED_CACHED), expose_template=False
            ).complete([{"role": "user", "content": "hi"}])
        self.assertEqual(reply.usage, {**NORMALIZED_THREE, "cache_hit_tokens": 2})

    def test_reply_remains_frozen_after_replace(self) -> None:
        import dataclasses

        reply = make_adapter(
            ChatReply(text="回答", usage=DEEPSEEK_CACHED), template=DEEPSEEK
        ).complete([{"role": "user", "content": "hi"}])
        with self.assertRaises(dataclasses.FrozenInstanceError):
            reply.usage = None


# ============================================================== 落库与响应字段


class ScriptedLLM:
    """LLMProvider fake：canned `Reply`，记录 complete 调用（落库测试用）。"""

    def __init__(self, reply: Reply | None = None) -> None:
        self.reply = reply if reply is not None else Reply(text="默认回答", model="fake-model")
        self.calls: list[dict] = []

    def complete(self, messages, *, tools=None, max_rounds=3, max_tokens=900, temperature=0.7):
        self.calls.append({"messages": messages, "tools": tools})
        return self.reply


class UsagePersistenceTests(unittest.TestCase):
    """`VoiceApp.chat`：响应总带 usage 键；assistant 消息仅在有 usage 时落该字段。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        self.llm = ScriptedLLM()
        # A1（已合入）：事件库是聊天旁路，注入临时库 → 不写仓库 data/。
        self.event_store = events.EventStore(base / "events.db")
        self.app = voice_app.VoiceApp(llm_provider=self.llm, event_store=self.event_store)
        self.app.store = store.ConversationStore(base / "chats", base / "archive")

    def tearDown(self) -> None:
        self.event_store.close()
        self._tmp.cleanup()

    def chat(self, **kw):
        kw.setdefault("web", False)
        kw.setdefault("speak", False)
        kw.setdefault("text", "你好")
        return self.app.chat(**kw)

    def test_response_always_has_usage_key_even_without_usage(self) -> None:
        # 契约增量（与 A2 约定）：/api/chat 响应**总是**带 usage，值可为 null。
        result = self.chat()
        self.assertIn("usage", result)
        self.assertIsNone(result["usage"])

    def test_assistant_usage_with_cache_hit_persisted_and_readable(self) -> None:
        raw = {**NORMALIZED_THREE, "cache_hit_tokens": 2}
        self.llm.reply = Reply(text="回答", model="fake-model", usage=raw)
        result = self.chat()
        self.assertEqual(result["usage"], raw)
        stored = self.app.store.get(result["conversation_id"])["messages"][1]
        self.assertEqual(stored["usage"], raw)
        self.assertEqual(stored["usage"]["cache_hit_tokens"], 2)
        # JSON 落盘后再读（store.get 每次重新读文件）：确认不是内存对象。
        path = self.app.store.active_dir / f"{result['conversation_id']}.json"
        on_disk = json.loads(path.read_text(encoding="utf-8"))["messages"][1]
        self.assertEqual(on_disk["usage"]["cache_hit_tokens"], 2)

    def test_assistant_usage_without_cache_field_has_no_cache_key(self) -> None:
        self.llm.reply = Reply(text="回答", usage=NORMALIZED_THREE)
        result = self.chat()
        stored = self.app.store.get(result["conversation_id"])["messages"][1]
        self.assertEqual(stored["usage"], NORMALIZED_THREE)
        self.assertNotIn("cache_hit_tokens", stored["usage"])
        self.assertEqual(result["usage"], NORMALIZED_THREE)
        self.assertNotIn("cache_hit_tokens", result["usage"])

    def test_assistant_without_usage_has_no_usage_field(self) -> None:
        result = self.chat()
        assistant = self.app.store.get(result["conversation_id"])["messages"][1]
        self.assertNotIn("usage", assistant)  # 字段缺失就不产出（不补零）
        self.assertIsNone(result["usage"])


# ------------------------------------------------------ 假厂商端到端（验收路径）

ALL_ENV_KEYS = [
    llm_templates.TEMPLATE_ENV,
    "DEEPSEEK_MODEL",
    "DEEPSEEK_BASE_URL",
    *(template.key_env for template in llm_templates.TEMPLATES),
]

FAKE_CHAT_RESPONSE = {
    "id": "chatcmpl-fake",
    "model": "fake-openai-model",
    "choices": [
        {
            "index": 0,
            "message": {"role": "assistant", "content": "你好！"},
            "finish_reason": "stop",
        }
    ],
    "usage": {**NORMALIZED_THREE, "prompt_cache_hit_tokens": 2},
}


@contextmanager
def clean_llm_env(**env):
    """屏蔽真实 .env 兜底与宿主环境：只保留显式注入的变量（key/端点/模板）。"""
    with mock.patch.object(llm, "ENV_FILES", NO_ENV_FILES), mock.patch.dict(
        os.environ, env, clear=False
    ):
        for key in ALL_ENV_KEYS:
            if key not in env:
                os.environ.pop(key, None)
        yield


class FakeVendorServer:
    """本地假厂商（stdlib http.server，端口 0）：记录 POST，返回预设 JSON。"""

    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.response: dict = FAKE_CHAT_RESPONSE
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler 约定
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length)
                outer.requests.append({"path": self.path, "body": raw})
                payload = json.dumps(outer.response).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args) -> None:  # pragma: no cover - 静默
                pass

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self._httpd.server_port}"

    def last_request(self) -> dict:
        return self.requests[-1]

    def close(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=5)


class FakeVendorUsageEndToEndTests(unittest.TestCase):
    """验收：假厂商响应带缓存字段 → provider 归一化 → 落库可读；不带的读不到。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.server = FakeVendorServer()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.close()

    def setUp(self) -> None:
        self.server.requests.clear()
        self.server.response = FAKE_CHAT_RESPONSE
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        # A1（已合入）：事件库是聊天旁路，注入临时库 → 不写仓库 data/。
        self.event_store = events.EventStore(base / "events.db")
        self.app = voice_app.VoiceApp(event_store=self.event_store)
        self.app.store = store.ConversationStore(base / "chats", base / "archive")

    def tearDown(self) -> None:
        self.event_store.close()
        self._tmp.cleanup()

    def _chat_with_default_provider(self) -> dict:
        with clean_llm_env(
            DEEPSEEK_API_KEY="ds-test-key", DEEPSEEK_BASE_URL=self.server.base_url
        ):
            self.app._llm_provider = providers.DeepSeekLLM()
            return self.app.chat(text="你好", web=False, speak=False)

    def test_fake_vendor_cached_usage_normalized_and_persisted(self) -> None:
        result = self._chat_with_default_provider()
        self.assertEqual(result["reply"], "你好！")
        self.assertEqual(result["model"], "fake-openai-model")
        assistant = self.app.store.get(result["conversation_id"])["messages"][1]
        self.assertEqual(
            assistant["usage"],
            {**NORMALIZED_THREE, "cache_hit_tokens": 2},
        )
        self.assertEqual(assistant["usage"]["cache_hit_tokens"], 2)
        self.assertEqual(result["usage"], assistant["usage"])
        # 假厂商确实收到真请求（DeepSeek 默认端点被 base_url 覆盖）。
        request_body = json.loads(self.server.last_request()["body"].decode("utf-8"))
        self.assertEqual(request_body["model"], "deepseek-flash")

    def test_fake_vendor_usage_without_cache_field_persists_no_cache_key(self) -> None:
        self.server.response = {
            "model": "fake-openai-model",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "你好！"}}],
            "usage": dict(NORMALIZED_THREE),
        }
        result = self._chat_with_default_provider()
        assistant = self.app.store.get(result["conversation_id"])["messages"][1]
        self.assertEqual(assistant["usage"], NORMALIZED_THREE)
        self.assertNotIn("cache_hit_tokens", assistant["usage"])
        self.assertNotIn("cache_hit_tokens", result["usage"])


if __name__ == "__main__":
    unittest.main()
