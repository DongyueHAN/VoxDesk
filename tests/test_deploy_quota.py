"""D2 受控演示（`docs/spec/deployment-demo.md`）：免费额度与超限拒绝。

两层 seam：
- 模块面 `deploy.DeployState`：用量累计口径、402 形状、跨日（Asia/Shanghai）
  重置、演示模式关闭不限额、坏 usage 不扣不抛、线程安全；**额度检查是
  `quota_denial()` 公开方法**，不在 `check_request` 门链里（门在解析 body 前，
  看不到 `byok_key`，无法判断 BYOK——D1 遗留设计修正）。
- HTTP 面（后半）：`ThreadingHTTPServer(("127.0.0.1", 0), quiet_handler)` +
  `http.client`，验证 `_chat_post` 在**解析 body 之后**查额度、402 时不调用
  `app().chat`、成功后才计 usage、BYOK 放行且不扣免费池。

全部离线：不加载模型、不发网络请求、不写真实 `data/`（`server.APP` /
`server.DEPLOY` 都显式覆盖）。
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

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import paths  # noqa: E402

paths.install_sys_path()
import deploy  # noqa: E402
import server  # noqa: E402
from providers import LLMError  # noqa: E402

PASSWORD = "演示口令-42"
SHANGHAI = timezone(timedelta(hours=8))

#: 2026-12-08T23:59:00+08:00：跨日测试的起点（下一日界 = 次日 00:00）。
BEFORE_MIDNIGHT = datetime(2026, 12, 8, 23, 59, 0, tzinfo=SHANGHAI).timestamp()

#: FakeClock 默认时刻 1_800_000_000 = 2027-01-15T16:00:00+08:00 → 次日 00:00。
DEFAULT_RESETS_AT = "2027-01-16T00:00:00+08:00"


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
    config = kwargs.pop("config", None)
    if config is None:
        config = deploy.DeployConfig(
            password=PASSWORD,
            daily_token_budget=kwargs.pop("budget", 1000),
        )
    return deploy.DeployState(config, now=clock, **kwargs), clock


class QuotaUsageTests(unittest.TestCase):
    """`record_usage`：只累计免费池（部署者 key）的归一化 token。"""

    def used(self, state: deploy.DeployState) -> int | None:
        return state.status()["used_tokens"]

    def test_total_tokens_accumulates(self) -> None:
        state, _ = make_state()
        state.record_usage({"total_tokens": 120}, byok=False)
        state.record_usage({"total_tokens": 80}, byok=False)
        self.assertEqual(self.used(state), 200)
        self.assertEqual(state.status()["remaining_tokens"], 800)

    def test_falls_back_to_prompt_plus_completion(self) -> None:
        state, _ = make_state()
        state.record_usage({"prompt_tokens": 30, "completion_tokens": 12}, byok=False)
        self.assertEqual(self.used(state), 42)

    def test_total_tokens_wins_over_component_sum(self) -> None:
        state, _ = make_state()
        state.record_usage(
            {"total_tokens": 7, "prompt_tokens": 30, "completion_tokens": 12},
            byok=False,
        )
        self.assertEqual(self.used(state), 7)

    def test_bad_component_values_count_as_zero(self) -> None:
        for usage in (
            {"prompt_tokens": 5, "completion_tokens": True},
            {"prompt_tokens": 5, "completion_tokens": -2},
            {"prompt_tokens": 5, "completion_tokens": 1.5},
            {"prompt_tokens": 5, "completion_tokens": "9"},
        ):
            with self.subTest(usage=usage):
                state, _ = make_state()
                state.record_usage(usage, byok=False)
                self.assertEqual(self.used(state), 5)

    def test_bad_usage_does_not_deduct_or_raise(self) -> None:
        state, _ = make_state()
        for usage in (
            None,
            {},
            [],
            "10",
            {"total_tokens": True},
            {"total_tokens": -1},
            {"total_tokens": 1.5},
            {"total_tokens": "10"},
        ):
            with self.subTest(usage=usage):
                self.assertIsNone(state.record_usage(usage, byok=False))  # type: ignore[arg-type]
                self.assertEqual(self.used(state), 0)

    def test_byok_usage_is_not_deducted_from_free_pool(self) -> None:
        state, _ = make_state()
        state.record_usage({"total_tokens": 50}, byok=True)
        self.assertEqual(self.used(state), 0)

    def test_disabled_mode_never_counts(self) -> None:
        state = deploy.DeployState.disabled()
        state.record_usage({"total_tokens": 50}, byok=False)
        self.assertIsNone(state.status()["used_tokens"])

    def test_concurrent_recording_is_thread_safe(self) -> None:
        state, _ = make_state(budget=10_000)

        def worker() -> None:
            for _ in range(200):
                state.record_usage({"total_tokens": 1}, byok=False)

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(self.used(state), 1600)


class QuotaDenialTests(unittest.TestCase):
    """`quota_denial()`：到上限 402，未到上限放行，BYOK 恒放行。"""

    def test_below_budget_passes(self) -> None:
        state, _ = make_state(budget=100)
        state.record_usage({"total_tokens": 99}, byok=False)
        self.assertIsNone(state.quota_denial())
        self.assertIsNone(state.quota_denial(byok=False))

    def test_at_budget_returns_402_contract_shape(self) -> None:
        state, _ = make_state(budget=100)
        state.record_usage({"total_tokens": 100}, byok=False)
        denial = state.quota_denial()
        self.assertIsNotNone(denial)
        self.assertEqual(denial.status, 402)
        self.assertEqual(
            denial.payload,
            {
                "error": "今日免费额度已用完，请填写自己的 API key 继续",
                "type": "DeployQuotaExceeded",
                "budget_tokens": 100,
                "used_tokens": 100,
                "resets_at": DEFAULT_RESETS_AT,
            },
        )

    def test_zero_budget_denies_immediately(self) -> None:
        state, _ = make_state(budget=0)
        self.assertEqual(state.quota_denial().status, 402)

    def test_byok_request_skips_quota(self) -> None:
        state, _ = make_state(budget=100)
        state.record_usage({"total_tokens": 500}, byok=False)
        self.assertIsNone(state.quota_denial(byok=True))

    def test_disabled_mode_never_denies(self) -> None:
        state = deploy.DeployState.disabled()
        self.assertIsNone(state.quota_denial())
        self.assertIsNone(state.quota_denial(byok=False))


class QuotaDayRolloverTests(unittest.TestCase):
    """日界 00:00 Asia/Shanghai：跨日懒清零，`resets_at` 报下一天界。"""

    def test_usage_resets_at_shanghai_midnight(self) -> None:
        state, clock = make_state(clock=FakeClock(BEFORE_MIDNIGHT), budget=100)
        state.record_usage({"total_tokens": 100}, byok=False)
        self.assertIsNotNone(state.quota_denial())
        self.assertEqual(state.status()["resets_at"], "2026-12-09T00:00:00+08:00")

        clock.advance(59)  # 23:59:59，仍是同一日
        self.assertIsNotNone(state.quota_denial())
        self.assertEqual(state.status()["used_tokens"], 100)

        clock.advance(1)  # 00:00:00 次日：清零
        self.assertIsNone(state.quota_denial())
        self.assertEqual(state.status()["used_tokens"], 0)
        self.assertEqual(state.status()["resets_at"], "2026-12-10T00:00:00+08:00")

        state.record_usage({"total_tokens": 30}, byok=False)
        self.assertEqual(state.status()["used_tokens"], 30)

    def test_remaining_tokens_has_zero_floor(self) -> None:
        state, _ = make_state(budget=100)
        state.record_usage({"total_tokens": 250}, byok=False)
        self.assertEqual(state.status()["used_tokens"], 250)
        self.assertEqual(state.status()["budget_tokens"], 100)
        self.assertEqual(state.status()["remaining_tokens"], 0)


class DailyCounterTests(unittest.TestCase):
    """US4：今日被限流次数与 BYOK 使用次数（与额度同一日界/锁/时钟）。"""

    def test_byok_requests_count_starts_at_zero_and_accumulates(self) -> None:
        state, _ = make_state()
        status = state.status()
        self.assertEqual(status["byok_requests_count"], 0)
        self.assertEqual(status["rate_limited_count"], 0)
        state.note_byok_request()
        state.note_byok_request()
        self.assertEqual(state.status()["byok_requests_count"], 2)

    def test_byok_requests_count_resets_at_shanghai_midnight(self) -> None:
        state, clock = make_state(clock=FakeClock(BEFORE_MIDNIGHT))
        state.note_byok_request()
        self.assertEqual(state.status()["byok_requests_count"], 1)

        clock.advance(60)  # 次日 00:00：与额度同一日界清零
        self.assertEqual(state.status()["byok_requests_count"], 0)
        state.note_byok_request()
        self.assertEqual(state.status()["byok_requests_count"], 1)

    def test_disabled_mode_has_null_counters_and_note_is_noop(self) -> None:
        state = deploy.DeployState.disabled()
        state.note_byok_request()
        status = state.status()
        self.assertIsNone(status["rate_limited_count"])
        self.assertIsNone(status["byok_requests_count"])


class SupportsByokTests(unittest.TestCase):
    """`supports_byok()`：活动模板名在 `BYOK_TEMPLATES`（v1 仅 deepseek）。"""

    def test_deepseek_template_supports_byok(self) -> None:
        state, _ = make_state(active_template=lambda: "deepseek")
        self.assertTrue(state.supports_byok())

    def test_other_templates_do_not_support_byok(self) -> None:
        for name in ("openai", "claude", "qwen", "glm"):
            with self.subTest(template=name):
                state, _ = make_state(active_template=lambda name=name: name)
                self.assertFalse(state.supports_byok())

    def test_template_object_names_are_accepted(self) -> None:
        class Template:
            name = "deepseek"

        state, _ = make_state(active_template=lambda: Template())
        self.assertTrue(state.supports_byok())

    def test_missing_or_broken_template_supplier_is_false(self) -> None:
        state, _ = make_state()
        self.assertFalse(state.supports_byok())

        def broken():
            raise RuntimeError("配置坏了")

        state, _ = make_state(active_template=broken)
        self.assertFalse(state.supports_byok())


class FakeChatApp:
    """HTTP 面 minimal fake：记录 `chat` 入参并按脚本返回/抛错。"""

    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.returned: dict = {"reply": "回答", "usage": {"total_tokens": 40}, "audio": None}
        self.error: Exception | None = None

    def chat(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        result = dict(self.returned)
        result["conversation_id"] = kwargs.get("conversation_id") or "chat-1"
        return result


class DeployQuotaHttpTests(unittest.TestCase):
    """HTTP 面：`_chat_post` 的额度检查与成功计量接线。"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.clock = FakeClock()
        self.state = deploy.DeployState(
            deploy.DeployConfig(password=PASSWORD, daily_token_budget=100),
            now=self.clock,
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
        handler = type(
            "QuietQuotaHandler", (server.Handler,), {"log_message": lambda *a: None}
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
        self, method: str, raw_path: str, body: str | bytes | None = None
    ) -> tuple[int, bytes, dict]:
        connection = HTTPConnection("127.0.0.1", self.httpd.server_port, timeout=5)
        try:
            headers: dict[str, str] = {}
            if getattr(self, "cookie", None):
                headers["Cookie"] = self.cookie
            raw = body.encode("utf-8") if isinstance(body, str) else body
            if raw is not None:
                headers["Content-Type"] = "application/json"
            connection.request(method, raw_path, raw, headers)
            response = connection.getresponse()
            return response.status, response.read(), dict(response.getheaders())
        finally:
            connection.close()

    def json_request(self, method: str, raw_path: str, body: object = None):
        raw = None if body is None else json.dumps(body, ensure_ascii=False)
        status, data, headers = self.request(method, raw_path, raw)
        return status, json.loads(data.decode("utf-8")), data

    def login(self) -> str:
        status, data, headers = self.request(
            "POST", "/api/deploy/login", json.dumps({"password": PASSWORD})
        )
        self.assertEqual(status, 200, data)
        return headers["Set-Cookie"].split(";", 1)[0]

    def chat(self, body: dict):
        return self.json_request("POST", "/api/chat", body)

    def test_successful_chat_records_usage_after_return(self) -> None:
        status, payload, _ = self.chat({"text": "你好"})
        self.assertEqual(status, 200, payload)
        self.assertEqual(self.state.status()["used_tokens"], 40)
        self.assertEqual(self.fake_app.calls[0]["byok_key"], None)

        status, _, _ = self.chat({"text": "再问"})
        self.assertEqual(status, 200)
        self.assertEqual(self.state.status()["used_tokens"], 80)

    def test_quota_exceeded_returns_402_and_never_calls_chat(self) -> None:
        self.state.record_usage({"total_tokens": 100}, byok=False)
        status, payload, _ = self.chat({"text": "你好"})
        self.assertEqual(status, 402, payload)
        self.assertEqual(payload["type"], "DeployQuotaExceeded")
        self.assertEqual(payload["error"], "今日免费额度已用完，请填写自己的 API key 继续")
        self.assertEqual(payload["budget_tokens"], 100)
        self.assertEqual(payload["used_tokens"], 100)
        self.assertEqual(payload["resets_at"], DEFAULT_RESETS_AT)
        self.assertEqual(self.fake_app.calls, [])

    def test_byok_chat_bypasses_exhausted_quota_and_keeps_pool(self) -> None:
        self.state.record_usage({"total_tokens": 100}, byok=False)
        status, payload, raw = self.chat({"text": "你好", "byok_key": "sk-user-abc"})
        self.assertEqual(status, 200, payload)
        self.assertEqual(self.fake_app.calls[0]["byok_key"], "sk-user-abc")
        self.assertEqual(self.state.status()["used_tokens"], 100)  # 不扣免费池
        self.assertEqual(self.state.status()["byok_requests_count"], 1)
        self.assertNotIn("sk-user-abc", raw.decode("utf-8"))

    def test_byok_chat_increments_byok_requests_count_only(self) -> None:
        status, _, _ = self.chat({"text": "你好", "byok_key": "sk-user-abc"})
        self.assertEqual(status, 200)
        status, _, _ = self.chat({"text": "再问"})  # 非 BYOK 不加
        self.assertEqual(status, 200)
        status = self.state.status()
        self.assertEqual(status["byok_requests_count"], 1)
        self.assertEqual(status["rate_limited_count"], 0)

    def test_status_endpoint_exposes_daily_counters(self) -> None:
        self.assertEqual(self.chat({"text": "你好", "byok_key": "sk-user-abc"})[0], 200)
        status, payload, _ = self.json_request("GET", "/api/deploy/status")
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["byok_requests_count"], 1)
        self.assertEqual(payload["rate_limited_count"], 0)

    def test_failed_chat_does_not_record_usage(self) -> None:
        self.fake_app.error = LLMError("上游失败")
        status, payload, _ = self.chat({"text": "你好"})
        self.assertEqual(status, 502, payload)
        self.assertEqual(self.state.status()["used_tokens"], 0)

    def test_disabled_mode_chat_has_no_quota(self) -> None:
        server.DEPLOY = deploy.DeployState.disabled()
        status, payload, _ = self.chat({"text": "你好"})
        self.assertEqual(status, 200, payload)
        self.assertEqual(self.fake_app.calls[0]["byok_key"], None)
        server.DEPLOY.note_byok_request()  # 关闭态 no-op
        self.assertIsNone(server.DEPLOY.status()["used_tokens"])
        self.assertIsNone(server.DEPLOY.status()["byok_requests_count"])


if __name__ == "__main__":
    unittest.main()
