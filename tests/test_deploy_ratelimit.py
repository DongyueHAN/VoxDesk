"""D3 受控演示（`docs/spec/deployment-demo.md`）：单 IP 固定窗口限流。

两层 seam：
- 模块面 `deploy.DeployState`：窗口内第 N+1 次 429（`Retry-After` = 窗口剩余
  秒数向上取整、至少 1）、窗口过后自动恢复、不同 IP 互不影响、login 也受限、
  演示模式关闭不限流、`status(ip=...)` 的 `rate_limit` 随窗口变化。
- HTTP 面：`ThreadingHTTPServer(("127.0.0.1", 0), quiet_handler)` +
  `http.client`，验证 429 响应头与 body 形状、login 路由同样受限、假时钟跨
  窗口恢复、`GET /api/deploy/status` 的 `rate_limit` 字段。

时间窗口按 `self._now()`（默认 `time.time()`）对齐到 60 秒边界；测试用
`FakeClock` 推进时间，全离线、不写真实 `data/`（审计根用临时目录）。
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

PASSWORD = "演示口令-42"

#: 1_800_000_000 是 60 的整数倍：窗口起点正好等于该时刻，便于断言剩余秒数。
WINDOW_START = 1_800_000_000.0
WINDOW_SECONDS = 60

#: 2026-12-08T23:59:00+08:00：跨日计数测试的起点（+60s 即次日 00:00）。
BEFORE_MIDNIGHT = datetime(
    2026, 12, 8, 23, 59, 0, tzinfo=timezone(timedelta(hours=8))
).timestamp()


class FakeClock:
    """可注入时钟：`DeployState(now=clock)`，测试里 `advance()` 推时间。"""

    def __init__(self, now: float = WINDOW_START) -> None:
        self.value = now

    def __call__(self) -> float:
        return self.value

    def advance(self, seconds: float) -> None:
        self.value += seconds


def make_state(**kwargs) -> tuple[deploy.DeployState, FakeClock]:
    clock = kwargs.pop("clock", None) or FakeClock()
    rate = kwargs.pop("rate", 3)
    config = kwargs.pop("config", None)
    if config is None:
        config = deploy.DeployConfig(
            password=PASSWORD,
            rate_limit_per_minute=rate,
        )
    return deploy.DeployState(config, now=clock, **kwargs), clock


def request_info(
    ip: str = "127.0.0.1", path: str = "/api/health", token: str | None = None
) -> deploy.RequestInfo:
    return deploy.RequestInfo(ip=ip, method="GET", path=path, cookie_token=token)


class RateLimitModuleTests(unittest.TestCase):
    """`check_request` 链里的限流钩子：固定窗口、429 形状、窗口恢复。"""

    def test_within_window_allows_n_and_denies_n_plus_one(self) -> None:
        state, _ = make_state(rate=3)
        token = state.login(PASSWORD).token
        for index in range(3):
            with self.subTest(request=index + 1):
                self.assertIsNone(state.check_request(request_info(token=token)))
        denial = state.check_request(request_info(token=token))
        self.assertIsNotNone(denial)
        self.assertEqual(denial.status, 429)
        self.assertEqual(
            denial.payload,
            {
                "error": "请求过于频繁，请稍后再试",
                "type": "DeployRateLimited",
                "retry_after": 60,
            },
        )
        self.assertEqual(denial.headers, {"Retry-After": "60"})

    def test_denial_retry_after_is_remaining_window_seconds(self) -> None:
        state, clock = make_state(rate=0)  # 预算 0：每个请求都超限
        base = WINDOW_START
        cases = ((0.0, 60), (10.0, 50), (59.5, 1))
        for offset, expected in cases:
            with self.subTest(offset=offset):
                clock.value = base + offset
                denial = state.check_request(request_info(path="/api/deploy/login"))
                self.assertIsNotNone(denial)
                self.assertEqual(denial.payload["retry_after"], expected)
                self.assertEqual(denial.headers["Retry-After"], str(expected))

    def test_next_window_recovers(self) -> None:
        state, clock = make_state(rate=1)
        token = state.login(PASSWORD).token
        self.assertIsNone(state.check_request(request_info(token=token)))
        self.assertEqual(state.check_request(request_info(token=token)).status, 429)

        clock.advance(WINDOW_SECONDS - 1)  # 仍是同一窗口
        self.assertEqual(state.check_request(request_info(token=token)).status, 429)

        clock.advance(1)  # 进入下一窗口：计数清零
        self.assertIsNone(state.check_request(request_info(token=token)))

    def test_distinct_ips_do_not_share_the_window(self) -> None:
        state, _ = make_state(rate=1)
        token = state.login(PASSWORD).token
        self.assertIsNone(state.check_request(request_info(ip="10.0.0.1", token=token)))
        self.assertEqual(
            state.check_request(request_info(ip="10.0.0.1", token=token)).status, 429
        )
        self.assertIsNone(state.check_request(request_info(ip="10.0.0.2", token=token)))

    def test_login_route_is_rate_limited_too(self) -> None:
        state, _ = make_state(rate=1)
        self.assertIsNone(state.check_request(request_info(path="/api/deploy/login")))
        denial = state.check_request(request_info(path="/api/deploy/login"))
        self.assertEqual(denial.status, 429)
        self.assertEqual(denial.payload["type"], "DeployRateLimited")

    def test_disabled_mode_never_limits(self) -> None:
        state = deploy.DeployState.disabled()
        for _ in range(120):
            self.assertIsNone(state.check_request(request_info()))

    def test_rate_status_reports_remaining_per_ip(self) -> None:
        state, clock = make_state(rate=4)
        token = state.login(PASSWORD).token
        for _ in range(2):
            state.check_request(request_info(ip="10.0.0.7", token=token))

        status = state.status(ip="10.0.0.7")["rate_limit"]
        self.assertEqual(
            status,
            {"limit": 4, "window_seconds": 60, "remaining": 2, "retry_after": 0},
        )
        # 没请求过的 IP / 未指定 IP：窗口未开始，剩余为整窗上限。
        self.assertEqual(
            state.status(ip="10.0.0.8")["rate_limit"]["remaining"], 4
        )
        self.assertEqual(state.status()["rate_limit"]["remaining"], 4)

        clock.advance(WINDOW_SECONDS)
        self.assertEqual(
            state.status(ip="10.0.0.7")["rate_limit"],
            {"limit": 4, "window_seconds": 60, "remaining": 4, "retry_after": 0},
        )

    def test_rate_status_reports_retry_after_when_over_limit(self) -> None:
        state, clock = make_state(rate=1)
        token = state.login(PASSWORD).token
        state.check_request(request_info(ip="10.0.0.9", token=token))
        state.check_request(request_info(ip="10.0.0.9", token=token))  # 429
        clock.advance(19.5)
        status = state.status(ip="10.0.0.9")["rate_limit"]
        self.assertEqual(status["remaining"], 0)
        self.assertEqual(status["retry_after"], 41)
        self.assertEqual(status["limit"], 1)
        self.assertEqual(status["window_seconds"], 60)

    def test_disabled_status_rate_limit_is_null(self) -> None:
        self.assertIsNone(deploy.DeployState.disabled().status()["rate_limit"])


class RateLimitedCounterTests(unittest.TestCase):
    """US4：今日被限流次数（每次 429 +1；与额度同一日界/锁/时钟）。"""

    def test_each_429_increments_the_counter(self) -> None:
        state, _ = make_state(rate=1)
        token = state.login(PASSWORD).token
        self.assertEqual(state.status()["rate_limited_count"], 0)
        self.assertIsNone(state.check_request(request_info(token=token)))
        for expected in (1, 2):
            denial = state.check_request(request_info(token=token))
            self.assertIsNotNone(denial)
            self.assertEqual(denial.status, 429)
            self.assertEqual(state.status()["rate_limited_count"], expected)

    def test_counter_resets_at_shanghai_midnight(self) -> None:
        state, clock = make_state(rate=0, clock=FakeClock(BEFORE_MIDNIGHT))
        denial = state.check_request(request_info(path="/api/deploy/login"))
        self.assertEqual(denial.status, 429)
        self.assertEqual(state.status()["rate_limited_count"], 1)

        clock.advance(60)  # 次日 00:00：与额度同一日界
        self.assertEqual(state.status()["rate_limited_count"], 0)
        denial = state.check_request(request_info(path="/api/deploy/login"))
        self.assertEqual(denial.status, 429)
        self.assertEqual(state.status()["rate_limited_count"], 1)  # 不累加前一日

    def test_disabled_mode_counter_is_null(self) -> None:
        self.assertIsNone(deploy.DeployState.disabled().status()["rate_limited_count"])


class FakeHealthApp:
    """HTTP 面 minimal fake：只实现 `/api/health` 用到的 `status()`。"""

    def status(self) -> dict:
        return {"ok": True, "tts_engine": "sapi", "tts_degraded": False}


class RateLimitHttpTests(unittest.TestCase):
    """HTTP 面：429 + `Retry-After`、login 受限、窗口恢复、状态字段。"""

    RATE = 3

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.audit_root = Path(self.tmp.name)
        self.clock = FakeClock()
        self.state = deploy.DeployState(
            deploy.DeployConfig(password=PASSWORD, rate_limit_per_minute=self.RATE),
            now=self.clock,
            active_template=lambda: "deepseek",
            audit_root=self.audit_root,
        )
        old_app = server.APP
        old_deploy = server.DEPLOY
        server.APP = FakeHealthApp()
        server.DEPLOY = self.state
        self.addCleanup(setattr, server, "APP", old_app)
        self.addCleanup(setattr, server, "DEPLOY", old_deploy)
        self.start_httpd()

    def start_httpd(self) -> None:
        handler = type(
            "QuietRateHandler", (server.Handler,), {"log_message": lambda *a: None}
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
        self, method: str, raw_path: str, body: str | None = None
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
        return status, json.loads(data.decode("utf-8")), headers

    def login(self) -> str:
        status, payload, headers = self.json_request(
            "POST", "/api/deploy/login", {"password": PASSWORD}
        )
        self.assertEqual(status, 200, payload)
        return headers["Set-Cookie"].split(";", 1)[0]

    def test_over_limit_is_429_with_retry_after_header(self) -> None:
        self.cookie = self.login()  # 第 1 次（login 也计数）
        self.assertEqual(self.json_request("GET", "/api/health")[0], 200)  # 2
        self.assertEqual(self.json_request("GET", "/api/health")[0], 200)  # 3
        status, payload, headers = self.json_request("GET", "/api/health")
        self.assertEqual(status, 429, payload)
        self.assertEqual(payload["type"], "DeployRateLimited")
        self.assertEqual(payload["error"], "请求过于频繁，请稍后再试")
        self.assertIn("retry_after", payload)
        self.assertIsInstance(payload["retry_after"], int)
        self.assertIn(payload["retry_after"], range(1, 61))
        self.assertEqual(headers["Retry-After"], str(payload["retry_after"]))
        self.assertNotIn("Set-Cookie", headers)

    def test_login_route_is_rate_limited(self) -> None:
        server.DEPLOY = deploy.DeployState(
            deploy.DeployConfig(password=PASSWORD, rate_limit_per_minute=1),
            now=self.clock,
            audit_root=self.audit_root,
        )
        status, _, _ = self.json_request(
            "POST", "/api/deploy/login", {"password": PASSWORD}
        )
        self.assertEqual(status, 200)
        status, payload, headers = self.json_request(
            "POST", "/api/deploy/login", {"password": PASSWORD}
        )
        self.assertEqual(status, 429)
        self.assertEqual(payload["type"], "DeployRateLimited")
        self.assertIn("Retry-After", headers)

    def test_window_passes_and_requests_recover(self) -> None:
        self.cookie = self.login()
        self.json_request("GET", "/api/health")
        self.json_request("GET", "/api/health")
        self.assertEqual(self.json_request("GET", "/api/health")[0], 429)
        self.clock.advance(WINDOW_SECONDS)
        status, payload, _ = self.json_request("GET", "/api/health")
        self.assertEqual(status, 200, payload)

    def test_disabled_mode_has_no_rate_limit(self) -> None:
        server.DEPLOY = deploy.DeployState.disabled(active_template=lambda: "deepseek")
        for _ in range(80):  # 超过默认 60 次/分钟
            status, _, _ = self.json_request("GET", "/api/health")
            self.assertEqual(status, 200)

    def test_status_rate_limit_field_tracks_window(self) -> None:
        self.cookie = self.login()  # 1
        status, payload, _ = self.json_request("GET", "/api/deploy/status")  # 2
        self.assertEqual(status, 200, payload)
        self.assertEqual(
            payload["rate_limit"],
            {"limit": self.RATE, "window_seconds": 60, "remaining": 1, "retry_after": 0},
        )
        self.clock.advance(WINDOW_SECONDS)
        status, payload, _ = self.json_request("GET", "/api/deploy/status")  # 新窗口 1
        self.assertEqual(status, 200, payload)
        self.assertEqual(
            payload["rate_limit"],
            {"limit": self.RATE, "window_seconds": 60, "remaining": 2, "retry_after": 0},
        )


if __name__ == "__main__":
    unittest.main()
