"""D1 受控演示（`docs/spec/deployment-demo.md`）：部署口令鉴权与会话。

两层 seam：
- 模块面 `deploy.load_deploy_config` / `DeployState`：配置缺省与 fail-fast、
  口令比较、会话 TTL（注入假时钟）、禁用态、`check_request` 三钩子顺序。
- HTTP 面（后半）：`ThreadingHTTPServer(("127.0.0.1", 0), quiet_handler)` +
  `http.client`，验证 `/api/*` 鉴权门、login/logout/status 与 Cookie 属性。

全部离线：不加载模型、不发网络请求、不写真实 `data/`（配置与 `server.DEPLOY`
都是临时目录/显式覆盖）。
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import paths  # noqa: E402

paths.install_sys_path()
import deploy  # noqa: E402
import server  # noqa: E402

PASSWORD = "演示口令-42"


class FakeClock:
    """可注入时钟：`DeployState(now=clock)`，测试里 `advance()` 推时间。"""

    def __init__(self, now: float = 1_800_000_000.0) -> None:
        self.value = now

    def __call__(self) -> float:
        return self.value

    def advance(self, seconds: float) -> None:
        self.value += seconds


def make_state(**kwargs) -> tuple[deploy.DeployState, FakeClock]:
    clock = kwargs.pop("clock", None) or FakeClock()
    config = kwargs.pop("config", deploy.DeployConfig(password=PASSWORD))
    return deploy.DeployState(config, now=clock, **kwargs), clock


class DeployConfigTests(unittest.TestCase):
    """`data/deploy.json`：缺失=关闭；存在但坏=启动期 fail-fast。"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def write(self, payload: object, name: str = "deploy.json") -> Path:
        path = self.dir / name
        text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
        path.write_text(text, encoding="utf-8")
        return path

    def test_missing_file_means_demo_mode_off(self) -> None:
        self.assertIsNone(deploy.load_deploy_config(self.dir / "deploy.json"))

    def test_minimal_config_applies_contract_defaults(self) -> None:
        config = deploy.load_deploy_config(self.write({"password": PASSWORD}))
        self.assertIsNotNone(config)
        self.assertEqual(config.password, PASSWORD)
        self.assertEqual(config.daily_token_budget, 200_000)
        self.assertEqual(config.rate_limit_per_minute, 60)
        self.assertEqual(config.session_ttl_hours, 12)
        self.assertEqual(config.audit_log, "data/audit.jsonl")
        self.assertEqual(config.audit_max_bytes, 5_242_880)
        self.assertEqual(config.cookie_name, "voxdesk_deploy")

    def test_explicit_values_override_defaults(self) -> None:
        config = deploy.load_deploy_config(
            self.write({
                "password": PASSWORD,
                "daily_token_budget": 7,
                "rate_limit_per_minute": 3,
                "session_ttl_hours": 1,
                "audit_log": "tmp/audit.jsonl",
                "audit_max_bytes": 64,
                "cookie_name": "demo_session",
            })
        )
        self.assertEqual(config.daily_token_budget, 7)
        self.assertEqual(config.rate_limit_per_minute, 3)
        self.assertEqual(config.session_ttl_hours, 1)
        self.assertEqual(config.audit_log, "tmp/audit.jsonl")
        self.assertEqual(config.audit_max_bytes, 64)
        self.assertEqual(config.cookie_name, "demo_session")

    def test_broken_json_is_config_error(self) -> None:
        with self.assertRaises(deploy.DeployConfigError):
            deploy.load_deploy_config(self.write("{not json"))

    def test_non_object_json_is_config_error(self) -> None:
        with self.assertRaises(deploy.DeployConfigError):
            deploy.load_deploy_config(self.write("[]"))

    def test_password_missing_or_empty_is_config_error(self) -> None:
        payloads = (
            {},
            {"password": ""},
            {"password": "   "},
            {"password": None},
            {"password": 123},
        )
        for payload in payloads:
            with self.subTest(payload=payload):
                with self.assertRaises(deploy.DeployConfigError):
                    deploy.load_deploy_config(self.write(payload))


class DeployExampleConfigTests(unittest.TestCase):
    """仓根 `deploy.example.json`：不能带一个"能用"的公开口令。"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def example_payload(self) -> dict:
        return json.loads(
            (ROOT / "deploy.example.json").read_text(encoding="utf-8-sig")
        )

    def write_copy(self, payload: dict) -> Path:
        path = self.dir / "deploy.json"
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return path

    def test_example_ships_empty_password_plus_a_note(self) -> None:
        payload = self.example_payload()
        self.assertEqual(payload["password"], "")
        self.assertIn("_note", payload)
        self.assertIn("password", payload["_note"])  # 说明改哪个字段

    def test_example_copied_as_is_fails_fast(self) -> None:
        with self.assertRaises(deploy.DeployConfigError):
            deploy.load_deploy_config(self.write_copy(self.example_payload()))

    def test_note_key_does_not_affect_parsing(self) -> None:
        payload = self.example_payload()
        payload["password"] = PASSWORD
        config = deploy.load_deploy_config(self.write_copy(payload))
        self.assertEqual(config.password, PASSWORD)
        self.assertEqual(config.daily_token_budget, 200_000)


class DeploySessionTests(unittest.TestCase):
    """口令会话：错误口令拒绝、伪造/过期 token 无效、登出即失效。"""

    def test_wrong_or_missing_password_is_rejected(self) -> None:
        state, _ = make_state()
        for password in ("wrong", "", None, 123):
            with self.subTest(password=repr(password)):
                self.assertIsNone(state.login(password))  # type: ignore[arg-type]

    def test_chinese_password_login_and_authenticate(self) -> None:
        state, _ = make_state()
        session = state.login(PASSWORD)
        self.assertIsNotNone(session)
        self.assertTrue(session.token)
        self.assertTrue(state.authenticate(session.token))

    def test_forged_token_is_rejected(self) -> None:
        state, _ = make_state()
        state.login(PASSWORD)
        self.assertFalse(state.authenticate("forged-token"))
        self.assertFalse(state.authenticate(None))
        self.assertFalse(state.authenticate(""))

    def test_session_expires_after_ttl_with_fake_clock(self) -> None:
        state, clock = make_state()
        session = state.login(PASSWORD)
        clock.advance(12 * 3600 - 1)
        self.assertTrue(state.authenticate(session.token))
        clock.advance(1)
        self.assertFalse(state.authenticate(session.token))

    def test_logout_invalidates_session(self) -> None:
        state, _ = make_state()
        session = state.login(PASSWORD)
        state.logout(session.token)
        self.assertFalse(state.authenticate(session.token))

    def test_login_issues_fresh_tokens(self) -> None:
        state, _ = make_state()
        first = state.login(PASSWORD)
        second = state.login(PASSWORD)
        self.assertNotEqual(first.token, second.token)
        self.assertTrue(state.authenticate(first.token))
        self.assertTrue(state.authenticate(second.token))


class DeployGateTests(unittest.TestCase):
    """`check_request`：限流（D3）→ 鉴权（D1）→ 额度（D2）的钩子链。"""

    def request_info(self, path: str, token: str | None = None) -> deploy.RequestInfo:
        return deploy.RequestInfo(ip="127.0.0.1", path=path, cookie_token=token)

    def test_unauthenticated_api_request_is_denied(self) -> None:
        state, _ = make_state()
        denial = state.check_request(self.request_info("/api/health"))
        self.assertIsNotNone(denial)
        self.assertEqual(denial.status, 401)
        self.assertEqual(denial.payload["type"], "DeployAuthRequired")
        self.assertEqual(denial.payload["error"], "需要演示口令登录")

    def test_authenticated_api_request_passes(self) -> None:
        state, _ = make_state()
        token = state.login(PASSWORD).token
        self.assertIsNone(state.check_request(self.request_info("/api/health", token)))

    def test_login_route_and_non_api_paths_are_exempt(self) -> None:
        state, _ = make_state()
        self.assertIsNone(state.check_request(self.request_info("/api/deploy/login")))
        self.assertIsNone(state.check_request(self.request_info("/")))
        self.assertIsNone(state.check_request(self.request_info("/static/app.js")))

    def test_disabled_state_passes_all_checks(self) -> None:
        state = deploy.DeployState.disabled()
        self.assertFalse(state.enabled)
        self.assertIsNone(state.check_request(self.request_info("/api/health")))

    def test_hook_chain_order_is_rate_then_auth(self) -> None:
        """门链只有 rate → auth：额度不在链里（门看不到 byok_key，D2 修正）。"""
        state, _ = make_state()
        calls: list[str] = []
        denial = deploy.Denial(429, {"error": "too many", "type": "FakeRate"})
        state._check_rate = lambda info: calls.append("rate") or denial  # type: ignore[method-assign]
        state._check_auth = lambda info: calls.append("auth") or None  # type: ignore[method-assign]
        self.assertIs(state.check_request(self.request_info("/api/chat")), denial)
        self.assertEqual(calls, ["rate"])

        state._check_rate = lambda info: calls.append("rate") or None  # type: ignore[method-assign]
        self.assertIsNone(state.check_request(self.request_info("/api/chat")))
        self.assertEqual(calls, ["rate", "rate", "auth"])


class DeployStatusTests(unittest.TestCase):
    """`status()` 由 D2/D3 钩子拼装；D1 只保证契约键与 byok 模板口径。"""

    def test_disabled_status_is_null_shape(self) -> None:
        status = deploy.DeployState.disabled().status()
        self.assertFalse(status["enabled"])
        for key in (
            "used_tokens",
            "budget_tokens",
            "remaining_tokens",
            "resets_at",
            "rate_limit",
            "rate_limited_count",
            "byok_requests_count",
        ):
            with self.subTest(key=key):
                self.assertIsNone(status[key])
        self.assertFalse(status["audit"]["enabled"])

    def test_enabled_status_exposes_contract_keys(self) -> None:
        state, _ = make_state(active_template=lambda: "deepseek")
        status = state.status()
        self.assertTrue(status["enabled"])
        expected = {
            "enabled",
            "used_tokens",
            "budget_tokens",
            "remaining_tokens",
            "resets_at",
            "rate_limited_count",
            "byok_requests_count",
            "rate_limit",
            "byok_templates",
            "audit",
        }
        self.assertEqual(set(status), expected)
        self.assertIsInstance(status["audit"], dict)

    def test_byok_templates_follow_active_llm_template(self) -> None:
        deepseek, _ = make_state(active_template=lambda: "deepseek")
        self.assertEqual(deepseek.status()["byok_templates"], ["deepseek"])
        other, _ = make_state(active_template=lambda: "openai")
        self.assertEqual(other.status()["byok_templates"], [])

    def test_byok_templates_accept_template_object_and_unknown(self) -> None:
        class Template:
            name = "deepseek"

        state, _ = make_state(active_template=lambda: Template())
        self.assertEqual(state.status()["byok_templates"], ["deepseek"])

        def broken():
            raise RuntimeError("配置坏了")

        state, _ = make_state(active_template=broken)
        self.assertEqual(state.status()["byok_templates"], [])

    def test_disabled_status_reports_byok_templates_too(self) -> None:
        state = deploy.DeployState.disabled(active_template=lambda: "deepseek")
        self.assertEqual(state.status()["byok_templates"], ["deepseek"])


class FakeStore:
    """只实现 HTTP 面用到的会话 CRUD（不碰磁盘）。"""

    def list(self, archived: bool = False) -> dict:
        return {"items": [], "archived": archived}

    def create(self, mode: str = "general") -> dict:
        return {"id": "chat-1", "mode": mode}


class FakeApp:
    def __init__(self) -> None:
        self.store = FakeStore()

    def status(self) -> dict:
        return {"ok": True, "tts_engine": "sapi", "tts_degraded": False}


class DeployHttpTests(unittest.TestCase):
    """HTTP 面：`/api/*` 鉴权门 + login/logout/status + Cookie 属性。"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.clock = FakeClock()
        self.state = deploy.DeployState(
            deploy.DeployConfig(password=PASSWORD),
            now=self.clock,
            active_template=lambda: "deepseek",
        )
        old_app = server.APP
        old_deploy = server.DEPLOY
        server.APP = FakeApp()
        server.DEPLOY = self.state
        self.addCleanup(setattr, server, "APP", old_app)
        self.addCleanup(setattr, server, "DEPLOY", old_deploy)
        self.start_httpd()

    def start_httpd(self) -> None:
        handler = type(
            "QuietDeployHandler", (server.Handler,), {"log_message": lambda *a: None}
        )
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop_httpd)

    def _stop_httpd(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(2)

    def request(
        self,
        method: str,
        raw_path: str,
        body: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, bytes, dict]:
        connection = HTTPConnection("127.0.0.1", self.httpd.server_port, timeout=5)
        try:
            merged = dict(headers or {})
            if body is not None:
                merged.setdefault("Content-Type", "application/json")
            connection.request(method, raw_path, body, merged)
            response = connection.getresponse()
            return response.status, response.read(), dict(response.getheaders())
        finally:
            connection.close()

    def json_request(
        self, method: str, raw_path: str, body: str | None = None, **kwargs
    ) -> tuple[int, dict, dict]:
        status, raw, headers = self.request(method, raw_path, body, **kwargs)
        return status, json.loads(raw.decode("utf-8")), headers

    def login(self, password: str = PASSWORD) -> tuple[int, dict, dict]:
        return self.json_request(
            "POST", "/api/deploy/login", json.dumps({"password": password})
        )

    @staticmethod
    def session_cookie(headers: dict) -> str:
        return headers["Set-Cookie"].split(";", 1)[0]

    # ---------------------------------------------------------- 鉴权门
    def test_unauthenticated_api_endpoints_are_401(self) -> None:
        cases = (
            ("GET", "/api/health", None),
            ("GET", "/api/chats", None),
            ("GET", "/api/deploy/status", None),
            ("POST", "/api/chat", json.dumps({"text": "hi"})),
            ("POST", "/api/deploy/logout", None),
            ("PATCH", "/api/chats/chat-1", json.dumps({"title": "t"})),
            ("DELETE", "/api/chats/chat-1", None),
        )
        for method, path, body in cases:
            with self.subTest(method=method, path=path):
                status, payload, headers = self.json_request(method, path, body)
                self.assertEqual(status, 401)
                self.assertEqual(payload["type"], "DeployAuthRequired")
                self.assertEqual(payload["error"], "需要演示口令登录")
                self.assertNotIn("Set-Cookie", headers)

    def test_static_pages_are_not_gated(self) -> None:
        status, _, headers = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers.get("Content-Type", ""))
        status, _, _ = self.request("GET", "/app.js")
        self.assertEqual(status, 200)

    # ------------------------------------------------------------ login
    def test_login_with_wrong_password_is_401(self) -> None:
        status, payload, headers = self.login("wrong-password")
        self.assertEqual(status, 401)
        self.assertEqual(payload["type"], "DeployAuthError")
        self.assertEqual(payload["error"], "演示口令不正确")
        self.assertNotIn("Set-Cookie", headers)

    def test_login_with_missing_password_is_401(self) -> None:
        status, payload, _ = self.json_request("POST", "/api/deploy/login", "{}")
        self.assertEqual(status, 401)
        self.assertEqual(payload["type"], "DeployAuthError")

    def test_login_with_bad_body_is_400(self) -> None:
        for body in ("not json", "[]"):
            with self.subTest(body=body):
                status, payload, _ = self.json_request(
                    "POST", "/api/deploy/login", body
                )
                self.assertEqual(status, 400)
                self.assertEqual(payload["type"], "ValueError")

    def test_login_sets_httponly_cookie_and_unlocks_api(self) -> None:
        status, payload, headers = self.login()
        self.assertEqual(status, 200)
        self.assertIs(payload["ok"], True)
        self.assertRegex(payload["expires_at"], r"\+08:00$")
        set_cookie = headers["Set-Cookie"]
        self.assertTrue(set_cookie.startswith("voxdesk_deploy="))
        for attribute in ("HttpOnly", "SameSite=Lax", "Path=/", "Max-Age=43200"):
            with self.subTest(attribute=attribute):
                self.assertIn(attribute, set_cookie)

        cookie = self.session_cookie(headers)
        status, health, _ = self.json_request(
            "GET", "/api/health", headers={"Cookie": cookie}
        )
        self.assertEqual(status, 200)
        self.assertEqual(health, server.APP.status())

        status, demo, _ = self.json_request(
            "GET", "/api/deploy/status", headers={"Cookie": cookie}
        )
        self.assertEqual(status, 200)
        self.assertIs(demo["enabled"], True)
        self.assertEqual(demo["byok_templates"], ["deepseek"])
        self.assertIsInstance(demo["audit"], dict)
        self.assertEqual(
            set(demo),
            {
                "enabled",
                "used_tokens",
                "budget_tokens",
                "remaining_tokens",
                "resets_at",
                "rate_limited_count",
                "byok_requests_count",
                "rate_limit",
                "byok_templates",
                "audit",
            },
        )

    def test_custom_cookie_name_is_used(self) -> None:
        server.DEPLOY = deploy.DeployState(
            deploy.DeployConfig(password=PASSWORD, cookie_name="demo_sid"),
            now=self.clock,
        )
        status, _, headers = self.login()
        self.assertEqual(status, 200)
        cookie = self.session_cookie(headers)
        self.assertTrue(cookie.startswith("demo_sid="))
        status, _, _ = self.json_request(
            "GET", "/api/health", headers={"Cookie": cookie}
        )
        self.assertEqual(status, 200)

    # -------------------------------------------------- 伪造 / 过期 / 登出
    def test_forged_cookie_is_401(self) -> None:
        status, payload, _ = self.json_request(
            "GET", "/api/health", headers={"Cookie": "voxdesk_deploy=forged-token"}
        )
        self.assertEqual(status, 401)
        self.assertEqual(payload["type"], "DeployAuthRequired")

    def test_expired_cookie_is_401_with_fake_clock(self) -> None:
        _, _, headers = self.login()
        cookie = self.session_cookie(headers)
        self.clock.advance(12 * 3600 + 1)
        status, payload, _ = self.json_request(
            "GET", "/api/health", headers={"Cookie": cookie}
        )
        self.assertEqual(status, 401)
        self.assertEqual(payload["type"], "DeployAuthRequired")

    def test_logout_clears_cookie_and_revokes_session(self) -> None:
        _, _, headers = self.login()
        cookie = self.session_cookie(headers)
        status, payload, headers = self.json_request(
            "POST", "/api/deploy/logout", headers={"Cookie": cookie}
        )
        self.assertEqual(status, 200)
        self.assertIs(payload["ok"], True)
        set_cookie = headers["Set-Cookie"]
        self.assertTrue(set_cookie.startswith("voxdesk_deploy=;"))
        self.assertIn("Max-Age=0", set_cookie)
        status, payload, _ = self.json_request(
            "GET", "/api/health", headers={"Cookie": cookie}
        )
        self.assertEqual(status, 401)
        self.assertEqual(payload["type"], "DeployAuthRequired")

    # -------------------------------------------------------- 演示模式关闭
    def test_disabled_mode_preserves_existing_endpoints(self) -> None:
        server.DEPLOY = deploy.DeployState.disabled()
        status, payload, _ = self.json_request("GET", "/api/chats")
        self.assertEqual(status, 200)
        self.assertEqual(payload, {"items": [], "archived": False})

        status, payload, _ = self.json_request(
            "POST", "/api/chats", json.dumps({"mode": "general"})
        )
        self.assertEqual(status, 201)
        self.assertEqual(payload, {"id": "chat-1", "mode": "general"})

        status, payload, _ = self.json_request("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(payload, server.APP.status())

        status, payload, _ = self.json_request("GET", "/api/deploy/status")
        self.assertEqual(status, 200)
        self.assertIs(payload["enabled"], False)
        for key in (
            "used_tokens",
            "budget_tokens",
            "remaining_tokens",
            "resets_at",
            "rate_limit",
            "rate_limited_count",
            "byok_requests_count",
        ):
            with self.subTest(key=key):
                self.assertIsNone(payload[key])
        self.assertIs(payload["audit"]["enabled"], False)

    def test_config_error_during_request_is_500_json(self) -> None:
        """启动后配置变坏：请求期不能断连接，按既有 error/type 形状 500。

        四个方法都不带 body：拒绝发生在读 body 之前，避免 Windows 上
        "带未读请求体 + 立刻关闭" 的 RST 偶发（既有 HTTP 测试的已知环境问题）。
        """
        cases = (
            ("GET", "/api/deploy/status"),
            ("POST", "/api/chat"),
            ("PATCH", "/api/chats/chat-1"),
            ("DELETE", "/api/chats/chat-1"),
        )
        for method, path in cases:
            with self.subTest(method=method):
                with mock.patch.object(
                    server,
                    "_deploy_state",
                    side_effect=deploy.DeployConfigError("部署配置在运行期变坏"),
                ):
                    status, payload, _ = self.json_request(method, path)
                self.assertEqual(status, 500, payload)
                self.assertEqual(payload["type"], "DeployConfigError")
                self.assertIn("部署配置在运行期变坏", payload["error"])


class DeployStateWiringTests(unittest.TestCase):
    """`server._deploy_state()`：惰性加载 `paths.DEPLOY_CONFIG` 并缓存。"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.addCleanup(setattr, paths, "DEPLOY_CONFIG", paths.DEPLOY_CONFIG)
        self.addCleanup(setattr, server, "DEPLOY", server.DEPLOY)
        server.DEPLOY = None

    def write_config(self, payload: object) -> Path:
        path = self.dir / "deploy.json"
        text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
        path.write_text(text, encoding="utf-8")
        return path

    def test_missing_config_file_caches_disabled_state(self) -> None:
        paths.DEPLOY_CONFIG = self.dir / "missing.json"
        first = server._deploy_state()
        self.assertIsInstance(first, deploy.DeployState)
        self.assertFalse(first.enabled)
        self.assertIs(server._deploy_state(), first)

    def test_broken_config_file_fails_fast(self) -> None:
        paths.DEPLOY_CONFIG = self.write_config("{oops")
        with self.assertRaises(deploy.DeployConfigError):
            server._deploy_state()

    def test_valid_config_file_enables_password_auth(self) -> None:
        paths.DEPLOY_CONFIG = self.write_config({"password": PASSWORD})
        state = server._deploy_state()
        self.assertTrue(state.enabled)
        self.assertEqual(state.config.password, PASSWORD)
        self.assertIsNotNone(state.login(PASSWORD))


class DeployStartupFailFastTests(unittest.TestCase):
    """启动期 fail-fast：坏配置让 `main()` 返回 2（不静默关闭鉴权）。"""

    def test_main_returns_2_on_broken_deploy_config(self) -> None:
        captured = io.StringIO()
        with mock.patch.object(
            server,
            "_deploy_state",
            side_effect=deploy.DeployConfigError("部署配置坏了"),
        ), mock.patch.object(sys, "argv", ["server.py"]), contextlib.redirect_stdout(
            captured
        ):
            self.assertEqual(server.main(), 2)
        self.assertIn("部署配置错误", captured.getvalue())


if __name__ == "__main__":
    unittest.main()
