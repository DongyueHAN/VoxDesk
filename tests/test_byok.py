"""D2 BYOK：用户自有 key 按请求中转，不落盘、不进日志、不回显。

三层 seam：
- transport 面：`providers.build_byok_llm(user_key)` + 本地假厂商 HTTP 服务，
  断言 `Authorization` 真的用**用户的 key**（不是部署者 `.env` 里那把），
  且异常文案 / stdout / 临时目录里都找不到 key。
- 编排面：`VoiceApp(byok_llm_factory=...)`；带 key 的请求用**本请求**工厂造的
  LLM，不改 `app.llm()` 状态；不带 key 时行为逐字不变；无工厂时明确
  `LLMError("BYOK 不受支持")`。
- HTTP 面：`POST /api/chat` 的 `byok_key` 解析与 400 形状（非字符串/空串/
  超长/模板不支持），`ThreadingHTTPServer(("127.0.0.1", 0), quiet)` + fake app。

全部离线：假厂商只监听 127.0.0.1、不真连厂商、不写真实 `data/`。
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import paths  # noqa: E402

paths.install_sys_path()
import deploy  # noqa: E402
import events  # noqa: E402
import llm  # noqa: E402
import promote  # noqa: E402
import providers  # noqa: E402
import server  # noqa: E402
import signals  # noqa: E402
import store  # noqa: E402
import voice_app  # noqa: E402
from providers import LLMError, Reply  # noqa: E402

PASSWORD = "演示口令-42"
USER_KEY = "sk-user-d2-9f3c2a7e5b1d"
DEPLOYER_KEY = "sk-deployer-d2-must-not-be-used"
LONG_KEY_MARKER = "LEAKMARK"

VENDOR_RESPONSE = {
    "choices": [{"message": {"content": "假厂商回答"}}],
    "usage": {"total_tokens": 3},
    "model": "deepseek-flash",
}


def assert_key_not_on_disk(case: unittest.TestCase, root: Path, key: str) -> None:
    """扫描目录下所有文件，断言 key 的字节不落盘（临时目录证据）。"""
    needle = key.encode("utf-8")
    for path in Path(root).rglob("*"):
        if not path.is_file():
            continue
        try:
            data = path.read_bytes()
        except OSError:
            continue
        case.assertNotIn(needle, data, msg=f"key 落盘：{path}")


class FakeVendorServer:
    """本地假厂商（stdlib http.server，端口 0）：记录 POST，按预设返回。"""

    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.response: object = VENDOR_RESPONSE
        self.raw_response: bytes | None = None
        self.status = 200
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length)
                outer.requests.append(
                    {
                        "path": self.path,
                        "headers": {k.lower(): v for k, v in self.headers.items()},
                        "body": raw,
                    }
                )
                payload = outer.raw_response
                if payload is None:
                    payload = json.dumps(outer.response).encode("utf-8")
                self.send_response(outer.status)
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


class ByokTransportTests(unittest.TestCase):
    """`build_byok_llm`：Per-request DeepSeek adapter，上游请求真的用用户 key。"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.vendor = FakeVendorServer()
        self.addCleanup(self.vendor.close)
        self._env = mock.patch.dict(
            os.environ,
            {
                "VOXDESK_LLM_TEMPLATE": "deepseek",
                "DEEPSEEK_API_KEY": DEPLOYER_KEY,
                "DEEPSEEK_BASE_URL": self.vendor.base_url,
            },
            clear=False,
        )
        self._env.start()
        self.addCleanup(self._env.stop)

    def test_user_key_reaches_upstream_authorization_header(self) -> None:
        client = providers.build_byok_llm(USER_KEY)
        captured = io.StringIO()
        with contextlib.redirect_stdout(captured):
            reply = client.complete([{"role": "user", "content": "你好"}])

        self.assertEqual(reply.text, "假厂商回答")
        headers = self.vendor.last_request()["headers"]
        self.assertEqual(headers["authorization"], f"Bearer {USER_KEY}")
        self.assertNotEqual(headers["authorization"], f"Bearer {DEPLOYER_KEY}")
        self.assertNotIn(USER_KEY, reply.text)
        self.assertNotIn(USER_KEY, captured.getvalue())
        assert_key_not_on_disk(self, Path(self.tmp.name), USER_KEY)

    def test_upstream_failure_does_not_leak_key_in_message_or_stdout(self) -> None:
        self.vendor.status = 401
        self.vendor.raw_response = json.dumps({"error": "invalid credentials"}).encode("utf-8")
        client = providers.build_byok_llm(USER_KEY)
        captured = io.StringIO()
        with contextlib.redirect_stdout(captured):
            with self.assertRaises(LLMError) as ctx:
                client.complete([{"role": "user", "content": "你好"}])

        message = str(ctx.exception)
        self.assertNotIn(USER_KEY, message)
        self.assertIn("DeepSeek HTTP 401", message)
        self.assertNotIn(USER_KEY, captured.getvalue())
        assert_key_not_on_disk(self, Path(self.tmp.name), USER_KEY)

    def test_build_byok_llm_constructs_lazily_and_does_not_touch_env_key(self) -> None:
        # 只构造不调用：不构造 transport、不发请求；用户 key 尚未进入任何上游调用。
        client = providers.build_byok_llm(USER_KEY)
        self.assertEqual(self.vendor.requests, [])
        self.assertIsNone(client.model)


class ScriptedLLM:
    """LLMProvider fake：canned Reply，记录 complete 调用。"""

    def __init__(self, reply: Reply | None = None) -> None:
        self.calls: list[dict] = []
        self.reply = reply or Reply(text="主回答", model="main-model")

    def complete(self, messages, *, tools=None, max_rounds=3, max_tokens=900, temperature=0.7):
        self.calls.append({"messages": messages, "tools": tools})
        return self.reply


class ByokFactory:
    """按 key 造一个一次性 ScriptedLLM，记录每次 factory 调用。"""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.built: list[ScriptedLLM] = []
        self.reply = Reply(
            text="BYOK 回答", model="byok-model", usage={"total_tokens": 9}
        )

    def __call__(self, key: str) -> ScriptedLLM:
        self.calls.append(key)
        client = ScriptedLLM(reply=self.reply)
        self.built.append(client)
        return client


class SequenceLLM:
    """LLMProvider fake：第 n 次调用返回第 n 条文本，记录每次的消息。

    用来证明**同一请求内的多次模型调用**（回答 / 情绪分类 / 晋升分类）都落在
    同一个 provider 上：调用顺序即消息顺序。
    """

    def __init__(self, texts: list[str]) -> None:
        self.calls: list[list[dict]] = []
        self.texts = list(texts)

    def complete(
        self, messages, *, tools=None, max_rounds=3, max_tokens=900, temperature=0.7
    ):
        self.calls.append(messages)
        index = min(len(self.calls) - 1, len(self.texts) - 1)
        return Reply(text=self.texts[index], model="byok-model")


class SequenceFactory:
    """按 key 造一个 SequenceLLM；记录工厂调用次数（应为每请求一次）。"""

    def __init__(self, texts: list[str]) -> None:
        self.calls: list[str] = []
        self.texts = list(texts)
        self.built: list[SequenceLLM] = []

    def __call__(self, key: str) -> SequenceLLM:
        self.calls.append(key)
        client = SequenceLLM(self.texts)
        self.built.append(client)
        return client


class VoiceAppByokTests(unittest.TestCase):
    """编排面：per-request LLM 由工厂造，不改 `app.llm()` 状态。"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.out = base / "out"
        self.out.mkdir()
        self._out_patch = mock.patch.object(paths, "OUT_DIR", self.out)
        self._out_patch.start()
        self.addCleanup(self._out_patch.stop)
        self.main_llm = ScriptedLLM()
        self.factory = ByokFactory()
        self.event_store = events.EventStore(base / "events.db")
        self.addCleanup(self.event_store.close)
        self.promotion = promote.PromotionStore(base / "events.db")
        self.addCleanup(self.promotion.close)
        self.app = voice_app.VoiceApp(
            llm_provider=self.main_llm,
            byok_llm_factory=self.factory,
            event_store=self.event_store,
            promotion=self.promotion,
        )
        self.app.store = store.ConversationStore(base / "chats", base / "archive")

    def chat(self, **kwargs):
        kwargs.setdefault("text", "你好")
        kwargs.setdefault("web", False)
        kwargs.setdefault("speak", False)
        return self.app.chat(**kwargs)

    def new_app(self, factory) -> voice_app.VoiceApp:
        """按给定 BYOK 工厂造一个独立 store 的 app（共用事件库/晋升库）。"""
        base = Path(tempfile.mkdtemp(dir=self.tmp.name))
        app = voice_app.VoiceApp(
            llm_provider=self.main_llm,
            byok_llm_factory=factory,
            event_store=self.event_store,
            promotion=self.promotion,
        )
        app.store = store.ConversationStore(base / "chats", base / "archive")
        return app

    def test_byok_key_uses_factory_llm_for_this_request_only(self) -> None:
        captured = io.StringIO()
        with contextlib.redirect_stdout(captured):
            result = self.chat(byok_key=USER_KEY)

        self.assertEqual(self.factory.calls, [USER_KEY])
        self.assertEqual(self.main_llm.calls, [])  # 本请求没走部署者 LLM
        self.assertIs(self.app.llm(), self.main_llm)  # 组合根注入的 LLM 未被替换
        self.assertEqual(result["reply"], "BYOK 回答")
        self.assertEqual(result["model"], "byok-model")
        self.assertEqual(result["usage"], {"total_tokens": 9})
        self.assertNotIn(USER_KEY, json.dumps(result, ensure_ascii=False))
        self.assertNotIn(USER_KEY, captured.getvalue())
        assert_key_not_on_disk(self, Path(self.tmp.name), USER_KEY)

    def test_factory_is_called_per_request_and_never_cached(self) -> None:
        self.chat(byok_key="key-one")
        self.chat(byok_key="key-two")
        self.assertEqual(self.factory.calls, ["key-one", "key-two"])
        self.assertIsNot(self.factory.built[0], self.factory.built[1])
        self.assertEqual(self.main_llm.calls, [])

    def test_byok_request_uses_one_llm_for_answer_and_emotion(self) -> None:
        """陪伴模式的情绪分类也走用户 key 的 LLM：工厂只造一次、两次调用同源。"""
        factory = SequenceFactory(["BYOK 回答", "positive"])
        app = self.new_app(factory)
        result = app.chat(
            text="你好", mode="companion", web=False, speak=False, byok_key=USER_KEY
        )

        self.assertEqual(factory.calls, [USER_KEY])
        self.assertEqual(len(factory.built), 1)
        self.assertEqual(result["reply"], "BYOK 回答")
        self.assertEqual(result["emotion"], "positive")  # 分类回复来自 BYOK provider
        # 回答 + 情绪分类：同一 provider 的两次调用；部署者 LLM 一次都没用。
        self.assertEqual(len(factory.built[0].calls), 2)
        self.assertEqual(self.main_llm.calls, [])

    def test_byok_request_uses_one_llm_for_promotion_classification(self) -> None:
        """晋升分类（隐式信号）也走用户 key 的 LLM，不碰部署者 key。"""
        factory = SequenceFactory(["[]", "BYOK 回答"])
        app = self.new_app(factory)
        first = app.chat(text="你好", web=False, speak=False)
        self.assertEqual(len(self.main_llm.calls), 1)
        signals.record_signal(
            self.event_store,
            app.store,
            signal_type="dislike",
            conversation_id=first["conversation_id"],
            facets=(),
            text="别用列表",
            response_index=1,  # 第一条 assistant 回答
        )

        result = app.chat(
            conversation_id=first["conversation_id"],
            text="再问一次",
            web=False,
            speak=False,
            byok_key=USER_KEY,
        )

        self.assertEqual(factory.calls, [USER_KEY])
        self.assertEqual(len(factory.built), 1)
        byok_llm = factory.built[0]
        self.assertEqual(len(byok_llm.calls), 2)  # 晋升分类 + 回答
        classification = json.dumps(byok_llm.calls[0], ensure_ascii=False)
        self.assertIn("【分类指令】", classification)  # 分类请求真的落到 BYOK provider
        self.assertEqual(result["reply"], "BYOK 回答")
        self.assertEqual(len(self.main_llm.calls), 1)  # 分类没走部署者 LLM

    def test_chat_without_byok_key_uses_main_llm_unchanged(self) -> None:
        result = self.chat()
        self.assertEqual(self.factory.calls, [])
        self.assertEqual(len(self.main_llm.calls), 1)
        self.assertEqual(result["reply"], "主回答")

    def test_key_without_factory_is_explicit_error(self) -> None:
        base = Path(self.tmp.name)
        app = voice_app.VoiceApp(
            llm_provider=self.main_llm,
            event_store=self.event_store,
            promotion=self.promotion,
        )
        app.store = store.ConversationStore(base / "chats2", base / "archive2")
        with self.assertRaises(LLMError) as ctx:
            app.chat(text="你好", web=False, speak=False, byok_key=USER_KEY)
        self.assertEqual(str(ctx.exception), "BYOK 不受支持")
        self.assertEqual(app.store.list()["items"], [])  # 新会话已回滚
        self.assertEqual(self.main_llm.calls, [])

    def test_regenerate_turn_passes_byok_key_through(self) -> None:
        first = self.chat()  # 主 LLM 建一条历史（user + assistant）
        self.assertEqual(len(self.main_llm.calls), 1)
        result = self.chat(
            conversation_id=first["conversation_id"],
            regenerate_index=1,
            text="你好",
            byok_key=USER_KEY,
        )
        self.assertEqual(self.factory.calls, [USER_KEY])
        self.assertEqual(len(self.main_llm.calls), 1)  # 重新生成没走主 LLM
        self.assertIs(result["regenerated"], True)
        self.assertEqual(result["reply"], "BYOK 回答")


class FakeChatApp:
    """HTTP 面 minimal fake：记录 `chat` 入参（含 byok_key）。"""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    def chat(self, **kwargs):
        self.calls.append(kwargs)
        return {"reply": "回答", "usage": {"total_tokens": 40}, "audio": None}


class ByokHttpTests(unittest.TestCase):
    """HTTP 面：`byok_key` 解析、模板门槛与 400 文案不泄 key。"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.clock = 1_800_000_000.0

        def now() -> float:
            return self.clock

        self.state = deploy.DeployState(
            deploy.DeployConfig(password=PASSWORD),
            now=now,
            active_template=lambda: "deepseek",
        )
        self.fake_app = FakeChatApp()
        old_app = server.APP
        old_deploy = server.DEPLOY
        server.APP = self.fake_app
        server.DEPLOY = self.state
        self.addCleanup(setattr, server, "APP", old_app)
        self.addCleanup(setattr, server, "DEPLOY", old_deploy)
        self.start_httpd()
        self.cookie = self.login()

    def start_httpd(self) -> None:
        handler = type("QuietByokHandler", (server.Handler,), {"log_message": lambda *a: None})
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop_httpd)

    def _stop_httpd(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(2)

    def request(self, method: str, raw_path: str, body: dict | None = None):
        connection = HTTPConnection("127.0.0.1", self.httpd.server_port, timeout=5)
        try:
            headers: dict[str, str] = {}
            if getattr(self, "cookie", None):
                headers["Cookie"] = self.cookie
            raw = None
            if body is not None:
                raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
                headers["Content-Type"] = "application/json"
            connection.request(method, raw_path, raw, headers)
            response = connection.getresponse()
            return response.status, response.read(), dict(response.getheaders())
        finally:
            connection.close()

    def chat(self, body: dict):
        status, raw, headers = self.request("POST", "/api/chat", body)
        return status, json.loads(raw.decode("utf-8")), raw.decode("utf-8"), headers

    def login(self) -> str:
        status, raw, headers = self.request(
            "POST", "/api/deploy/login", {"password": PASSWORD}
        )
        self.assertEqual(status, 200, raw)
        return headers["Set-Cookie"].split(";", 1)[0]

    def test_byok_key_reaches_app_and_not_response_or_stdout(self) -> None:
        captured = io.StringIO()
        with contextlib.redirect_stdout(captured):
            status, payload, raw, _ = self.chat({"text": "你好", "byok_key": USER_KEY})
        self.assertEqual(status, 200, payload)
        self.assertEqual(self.fake_app.calls[0]["byok_key"], USER_KEY)
        self.assertNotIn(USER_KEY, raw)
        self.assertNotIn(USER_KEY, captured.getvalue())
        assert_key_not_on_disk(self, Path(self.tmp.name), USER_KEY)

    def test_unsupported_template_returns_deploy_byok_unsupported(self) -> None:
        self.state = deploy.DeployState(
            deploy.DeployConfig(password=PASSWORD),
            now=lambda: self.clock,
            active_template=lambda: "openai",
        )
        server.DEPLOY = self.state
        self.cookie = self.login()
        status, payload, _, _ = self.chat({"text": "你好", "byok_key": USER_KEY})
        self.assertEqual(status, 400, payload)
        self.assertEqual(payload["type"], "DeployBYOKUnsupported")
        self.assertEqual(payload["error"], "当前模型模板不支持 BYOK")
        self.assertEqual(self.fake_app.calls, [])

    def test_invalid_key_shape_is_400_without_echo(self) -> None:
        marker = f"{LONG_KEY_MARKER}-" + "x" * 520
        for key in (123, [], {}, True, "", marker):
            with self.subTest(key_type=type(key).__name__, length=len(key) if isinstance(key, str) else None):
                status, payload, raw, _ = self.chat({"text": "你好", "byok_key": key})
                self.assertEqual(status, 400, payload)
                self.assertEqual(payload["type"], "ValueError")
                self.assertNotIn(LONG_KEY_MARKER, raw)
                self.assertEqual(self.fake_app.calls, [])

    def test_missing_or_null_key_is_normal_chat(self) -> None:
        for body in ({"text": "你好"}, {"text": "你好", "byok_key": None}):
            with self.subTest(body=body):
                status, payload, _, _ = self.chat(body)
                self.assertEqual(status, 200, payload)
        self.assertEqual([call["byok_key"] for call in self.fake_app.calls], [None, None])

    def test_normal_chat_without_byok_key_still_records_free_pool_usage(self) -> None:
        status, _, _, _ = self.chat({"text": "你好"})
        self.assertEqual(status, 200)
        self.assertEqual(self.state.status()["used_tokens"], 40)


if __name__ == "__main__":
    unittest.main()
