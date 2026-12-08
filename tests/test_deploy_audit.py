"""D3 受控演示（`docs/spec/deployment-demo.md`）：JSONL 审计。

三层 seam：
- `AuditWriter`：一行一 JSON、字段严格白名单与顺序、滚动上限（`.1` 只留
  一份备份）、父目录自建、线程锁、写失败不抛。
- `DeployState.write_audit()`：裁剪为白名单字段、坏值归一、演示关闭 no-op、
  `_audit_status()` 的开关/路径形状。
- HTTP 面：`_deploy_gate` 建立审计上下文、`_json` 落一行；login/聊天/402/400
  都记，401/429 不记；不写正文、key、Cookie、错误文案。

全部离线：临时 `audit_root`，不写真实 `data/`。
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

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import paths  # noqa: E402

paths.install_sys_path()
import deploy  # noqa: E402
import server  # noqa: E402
from providers import LLMError  # noqa: E402

PASSWORD = "演示口令-42"
AUDIT_KEYS = ["ts", "ip", "template", "model", "usage", "byok", "duration_ms"]
TS_RE = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+08:00$"

#: 独特标记串：用来扫描审计文件，证明不落任何请求内容/密钥/错误文案。
TEXT_MARKER = "用户正文-独特标记-9f3a7c"
REPLY_MARKER = "回答正文-独特标记-51bd"
KEY_MARKER = "sk-audit-leak-77c1d9"
ERROR_MARKER = "上游错误-独特标记-2e88"

WINDOW_START = 1_800_000_000.0


class FakeClock:
    """可注入时钟：`DeployState(now=clock)`。"""

    def __init__(self, now: float = WINDOW_START) -> None:
        self.value = now

    def __call__(self) -> float:
        return self.value

    def advance(self, seconds: float) -> None:
        self.value += seconds


def make_state(
    audit_root: Path | str | None, **kwargs
) -> tuple[deploy.DeployState, FakeClock]:
    clock = kwargs.pop("clock", None) or FakeClock()
    config = kwargs.pop("config", None)
    if config is None:
        config = deploy.DeployConfig(
            password=PASSWORD,
            audit_log=str(kwargs.pop("audit_log", "data/audit.jsonl")),
            audit_max_bytes=int(kwargs.pop("audit_max_bytes", 5_242_880)),
        )
    return (
        deploy.DeployState(
            config,
            now=clock,
            active_template=kwargs.pop("active_template", lambda: "deepseek"),
            audit_root=audit_root,
            **kwargs,
        ),
        clock,
    )


def read_lines(path: Path) -> list[str]:
    if not path.exists():
        return []
    return path.read_text(encoding="utf-8").splitlines()


def read_entries(path: Path) -> list[dict]:
    return [json.loads(line) for line in read_lines(path)]


class AuditWriterTests(unittest.TestCase):
    """`write_audit` 的落盘形状、裁剪、滚动与失败兜底。"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def test_exactly_seven_whitelisted_fields_in_contract_order(self) -> None:
        state, _ = make_state(self.dir)
        state.write_audit(
            {
                "ip": "10.1.2.3",
                "template": "deepseek",
                "model": "deepseek-chat",
                "usage": {"prompt_tokens": 7, "completion_tokens": 5, "total_tokens": 12},
                "byok": True,
                "duration_ms": 12.34,
                # 以下都必须被裁剪掉（不是契约字段）。
                "text": TEXT_MARKER,
                "byok_key": KEY_MARKER,
                "path": "/api/chat?x=1",
                "query": "x=1",
                "cookie": "session-token",
                "error": ERROR_MARKER,
                "status": 200,
            }
        )
        lines = read_lines(self.dir / "data" / "audit.jsonl")
        self.assertEqual(len(lines), 1)
        entry = json.loads(lines[0])
        self.assertEqual(list(entry), AUDIT_KEYS)
        self.assertRegex(entry["ts"], TS_RE)
        self.assertEqual(entry["ip"], "10.1.2.3")
        self.assertEqual(entry["template"], "deepseek")
        self.assertEqual(entry["model"], "deepseek-chat")
        self.assertEqual(entry["usage"], {"prompt_tokens": 7, "completion_tokens": 5, "total_tokens": 12})
        self.assertIs(entry["byok"], True)
        self.assertEqual(entry["duration_ms"], 12.3)
        self.assertIsInstance(entry["duration_ms"], float)
        for marker in (TEXT_MARKER, KEY_MARKER, ERROR_MARKER, "session-token"):
            with self.subTest(marker=marker):
                self.assertNotIn(marker, lines[0])

    def test_non_chat_entry_has_null_context_and_zero_duration(self) -> None:
        state, _ = make_state(self.dir)
        state.write_audit({"ip": "127.0.0.1"})
        entry = read_entries(self.dir / "data" / "audit.jsonl")[0]
        self.assertIsNone(entry["template"])
        self.assertIsNone(entry["model"])
        self.assertIsNone(entry["usage"])
        self.assertIs(entry["byok"], False)
        self.assertEqual(entry["duration_ms"], 0.0)

    def test_bad_field_values_are_trimmed(self) -> None:
        state, _ = make_state(self.dir)
        state.write_audit(
            {
                "ip": 123,
                "template": 123,
                "model": "",
                "usage": "not-a-dict",
                "byok": "yes",
                "duration_ms": "slow",
            }
        )
        entry = read_entries(self.dir / "data" / "audit.jsonl")[0]
        self.assertEqual(entry["ip"], "")
        self.assertIsNone(entry["template"])
        self.assertIsNone(entry["model"])
        self.assertIsNone(entry["usage"])
        self.assertIs(entry["byok"], False)
        self.assertEqual(entry["duration_ms"], 0.0)

    def test_negative_duration_is_clamped_to_zero(self) -> None:
        state, _ = make_state(self.dir)
        state.write_audit({"duration_ms": -5.4})
        self.assertEqual(read_entries(self.dir / "data" / "audit.jsonl")[0]["duration_ms"], 0.0)

    def test_disabled_mode_writes_nothing(self) -> None:
        state = deploy.DeployState.disabled()
        state.write_audit({"ip": "127.0.0.1", "text": TEXT_MARKER})
        self.assertEqual(read_lines(self.dir / "data" / "audit.jsonl"), [])

    def test_parent_directories_are_created(self) -> None:
        state, _ = make_state(self.dir)
        state.write_audit({"ip": "10.0.0.1"})
        self.assertTrue((self.dir / "data" / "audit.jsonl").is_file())

    def test_rotation_creates_one_backup_and_current_file_starts_clean(self) -> None:
        state, _ = make_state(self.dir, audit_max_bytes=200)
        for index in range(1, 4):
            state.write_audit({"ip": f"10.0.0.{index}", "duration_ms": 1.0})
        self.assertTrue((self.dir / "data" / "audit.jsonl.1").is_file())
        current = read_entries(self.dir / "data" / "audit.jsonl")
        backup = read_entries(self.dir / "data" / "audit.jsonl.1")
        self.assertEqual(len(current), 1)  # 新文件从空开始，只装最新一行
        self.assertEqual(current[0]["ip"], "10.0.0.3")
        self.assertEqual(len(backup), 1)
        self.assertEqual(backup[0]["ip"], "10.0.0.2")  # 旧备份被覆盖，只剩上一批

    def test_concurrent_writes_keep_lines_whole(self) -> None:
        state, _ = make_state(self.dir)

        def worker(index: int) -> None:
            for _ in range(20):
                state.write_audit({"ip": f"10.9.0.{index}", "duration_ms": 0.5})

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        lines = read_lines(self.dir / "data" / "audit.jsonl")
        self.assertEqual(len(lines), 80)
        for line in lines:
            entry = json.loads(line)
            self.assertEqual(list(entry), AUDIT_KEYS)

    def test_write_failure_is_swallowed_and_warns_without_request_content(self) -> None:
        state, _ = make_state(self.dir, audit_log="blocked")
        (self.dir / "blocked").mkdir()  # 目录占位：open("a") 必然失败
        captured = io.StringIO()
        with contextlib.redirect_stdout(captured):
            state.write_audit(
                {"ip": "10.0.0.5", "text": TEXT_MARKER, "byok_key": KEY_MARKER}
            )
        output = captured.getvalue()
        self.assertIn("审计写入失败", output)
        for marker in (TEXT_MARKER, KEY_MARKER, "10.0.0.5"):
            with self.subTest(marker=marker):
                self.assertNotIn(marker, output)

    def test_absolute_path_works_without_audit_root(self) -> None:
        absolute = self.dir / "absolute.jsonl"
        state = deploy.DeployState(
            deploy.DeployConfig(password=PASSWORD, audit_log=str(absolute)),
            now=FakeClock(),
        )
        self.assertEqual(
            state.status()["audit"], {"enabled": True, "path": str(absolute)}
        )
        state.write_audit({"ip": "10.0.0.6"})
        self.assertEqual(len(read_lines(absolute)), 1)

    def test_relative_path_without_audit_root_is_not_written(self) -> None:
        """无解析根时不落盘：避免相对路径随进程 cwd 漂移到仓库外。"""
        state = deploy.DeployState(
            deploy.DeployConfig(password=PASSWORD, audit_log="data/audit.jsonl"),
            now=FakeClock(),
        )
        self.assertEqual(state.status()["audit"], {"enabled": False, "path": None})
        state.write_audit({"ip": "10.0.0.7"})
        self.assertFalse((self.dir / "data" / "audit.jsonl").exists())


class AuditStatusTests(unittest.TestCase):
    """`_audit_status()` 的开关/路径形状（F1 状态条消费）。"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def test_enabled_status_reports_relative_path(self) -> None:
        state, _ = make_state(self.dir)
        self.assertEqual(
            state.status()["audit"],
            {"enabled": True, "path": str(Path("data/audit.jsonl"))},
        )

    def test_disabled_status_keeps_stable_shape(self) -> None:
        self.assertEqual(
            deploy.DeployState.disabled().status()["audit"],
            {"enabled": False, "path": None},
        )


class DeployStateAuditRootWiringTests(unittest.TestCase):
    """`server._deploy_state()` 组装时把 `paths.ROOT` 传给审计根。"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.addCleanup(setattr, paths, "ROOT", paths.ROOT)
        self.addCleanup(setattr, paths, "DEPLOY_CONFIG", paths.DEPLOY_CONFIG)
        self.addCleanup(setattr, server, "DEPLOY", server.DEPLOY)
        server.DEPLOY = None
        paths.ROOT = self.dir

    def test_relative_audit_path_resolves_against_paths_root(self) -> None:
        paths.DEPLOY_CONFIG = self.dir / "deploy.json"
        paths.DEPLOY_CONFIG.write_text(
            json.dumps(
                {"password": PASSWORD, "audit_log": "logs/audit.jsonl"},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        state = server._deploy_state()
        self.assertEqual(
            state.status()["audit"],
            {"enabled": True, "path": str(Path("logs") / "audit.jsonl")},
        )
        state.write_audit({"ip": "127.0.0.1"})
        self.assertTrue((self.dir / "logs" / "audit.jsonl").is_file())


class FakeChatApp:
    """HTTP 面 minimal fake：聊天返回 model/usage，可注入错误。"""

    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.error: Exception | None = None
        self.returned: dict = {
            "reply": f"回答 {REPLY_MARKER}",
            "model": "deepseek-chat",
            "usage": {"prompt_tokens": 7, "completion_tokens": 5, "total_tokens": 12},
            "audio": None,
        }

    def chat(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        result = dict(self.returned)
        result["conversation_id"] = kwargs.get("conversation_id") or "chat-1"
        return result

    def status(self) -> dict:
        """`/api/health` 用到的只读状态（审计测试用它发非聊天请求）。"""
        return {"ok": True, "tts_engine": "sapi", "tts_degraded": False}


class AuditHttpTests(unittest.TestCase):
    """HTTP 面：每个通过门的 `/api/*` 请求恰写一行，敏感内容不落盘。"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.clock = FakeClock()
        self.state = self.make_state()
        self.fake_app = FakeChatApp()
        old_app = server.APP
        old_deploy = server.DEPLOY
        server.APP = self.fake_app
        server.DEPLOY = self.state
        self.addCleanup(setattr, server, "APP", old_app)
        self.addCleanup(setattr, server, "DEPLOY", old_deploy)
        self.start_httpd()
        self.cookie = self.login()

    @staticmethod
    def state_defaults() -> dict:
        return {
            "rate_limit_per_minute": 1000,
            "audit_log": "logs/audit.jsonl",
            "audit_max_bytes": 5_242_880,
        }

    def make_state(self, **overrides) -> deploy.DeployState:
        template = overrides.pop("active_template", lambda: "deepseek")
        options = {**self.state_defaults(), **overrides}
        return deploy.DeployState(
            deploy.DeployConfig(password=PASSWORD, **options),
            now=self.clock,
            active_template=template,
            audit_root=self.dir,
        )

    @property
    def audit_path(self) -> Path:
        return self.dir / "logs" / "audit.jsonl"

    def entries(self) -> list[dict]:
        return read_entries(self.audit_path)

    def clear_audit(self) -> None:
        self.audit_path.unlink(missing_ok=True)
        backup = self.audit_path.with_name(self.audit_path.name + ".1")
        backup.unlink(missing_ok=True)

    def switch_state(self, **overrides) -> None:
        self.state = self.make_state(**overrides)
        server.DEPLOY = self.state
        self.cookie = self.login()

    def start_httpd(self) -> None:
        handler = type(
            "QuietAuditHandler", (server.Handler,), {"log_message": lambda *a: None}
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
        cookie: str | None = None,
    ) -> tuple[int, bytes, dict]:
        connection = HTTPConnection("127.0.0.1", self.httpd.server_port, timeout=5)
        try:
            headers: dict[str, str] = {}
            raw = body.encode("utf-8") if isinstance(body, str) else body
            if cookie:
                headers["Cookie"] = cookie
            if raw is not None:
                headers["Content-Type"] = "application/json"
            connection.request(method, raw_path, raw, headers)
            response = connection.getresponse()
            return response.status, response.read(), dict(response.getheaders())
        finally:
            connection.close()

    def json_request(self, method: str, raw_path: str, body: object = None, cookie=None):
        if cookie is None:
            cookie = getattr(self, "cookie", "")
        raw = None if body is None else json.dumps(body, ensure_ascii=False)
        status, data, headers = self.request(method, raw_path, raw, cookie)
        return status, json.loads(data.decode("utf-8")), headers

    def login(self, password: str = PASSWORD) -> str:
        status, payload, headers = self.json_request(
            "POST", "/api/deploy/login", {"password": password}
        )
        if status == 200:
            return headers["Set-Cookie"].split(";", 1)[0]
        return ""

    def chat(self, body: dict, cookie: str | None = None):
        return self.json_request(
            "POST", "/api/chat", body, cookie if cookie is not None else self.cookie
        )

    # ------------------------------------------------------------ 通过门的行
    def test_login_success_and_failure_are_audited(self) -> None:
        self.clear_audit()
        status, _, headers = self.json_request(
            "POST", "/api/deploy/login", {"password": PASSWORD}
        )
        self.assertEqual(status, 200)
        entries = self.entries()
        self.assertEqual(len(entries), 1)
        # Cookie 会话 token 不得进审计文件。
        session_token = headers["Set-Cookie"].split("=", 1)[1].split(";", 1)[0]
        self.assertNotIn(
            session_token, self.audit_path.read_text(encoding="utf-8")
        )

        self.clear_audit()
        status, payload, _ = self.json_request(
            "POST", "/api/deploy/login", {"password": "wrong-password"}
        )
        self.assertEqual(status, 401, payload)
        entries = self.entries()
        self.assertEqual(len(entries), 1)
        entry = entries[0]
        self.assertEqual(list(entry), AUDIT_KEYS)
        self.assertIsNone(entry["template"])
        self.assertIsNone(entry["model"])
        self.assertIsNone(entry["usage"])
        self.assertIs(entry["byok"], False)

    def test_non_chat_request_has_null_context(self) -> None:
        self.clear_audit()
        status, payload, _ = self.json_request("GET", "/api/health")
        self.assertEqual(status, 200, payload)
        entries = self.entries()
        self.assertEqual(len(entries), 1)
        entry = entries[0]
        self.assertEqual(list(entry), AUDIT_KEYS)
        self.assertRegex(entry["ts"], TS_RE)
        self.assertEqual(entry["ip"], "127.0.0.1")
        self.assertIsNone(entry["template"])
        self.assertIsNone(entry["model"])
        self.assertIsNone(entry["usage"])
        self.assertIs(entry["byok"], False)
        self.assertIsInstance(entry["duration_ms"], float)

    def test_chat_request_records_template_model_and_usage(self) -> None:
        self.clear_audit()
        status, payload, _ = self.chat({"text": TEXT_MARKER})
        self.assertEqual(status, 200, payload)
        entries = self.entries()
        self.assertEqual(len(entries), 1)
        entry = entries[0]
        self.assertEqual(entry["template"], "deepseek")
        self.assertEqual(entry["model"], "deepseek-chat")
        self.assertEqual(
            entry["usage"],
            {"prompt_tokens": 7, "completion_tokens": 5, "total_tokens": 12},
        )
        self.assertIs(entry["byok"], False)
        content = self.audit_path.read_text(encoding="utf-8")
        self.assertNotIn(TEXT_MARKER, content)
        self.assertNotIn(REPLY_MARKER, content)

    def test_byok_chat_marks_byok_and_never_writes_key(self) -> None:
        self.clear_audit()
        status, payload, _ = self.chat({"text": "你好", "byok_key": KEY_MARKER})
        self.assertEqual(status, 200, payload)
        entry = self.entries()[0]
        self.assertIs(entry["byok"], True)
        self.assertEqual(entry["template"], "deepseek")
        self.assertEqual(entry["model"], "deepseek-chat")
        self.assertNotIn(KEY_MARKER, self.audit_path.read_text(encoding="utf-8"))

    def test_quota_402_is_audited_without_usage(self) -> None:
        self.switch_state(daily_token_budget=0)
        self.clear_audit()
        status, payload, _ = self.chat({"text": "你好"})
        self.assertEqual(status, 402, payload)
        entries = self.entries()
        self.assertEqual(len(entries), 1)
        entry = entries[0]
        self.assertEqual(entry["template"], "deepseek")
        self.assertIsNone(entry["model"])
        self.assertIsNone(entry["usage"])
        self.assertIs(entry["byok"], False)
        content = self.audit_path.read_text(encoding="utf-8")
        self.assertNotIn("今日免费额度已用完", content)

    def test_byok_unsupported_400_is_audited(self) -> None:
        self.switch_state(active_template=lambda: "openai")
        self.clear_audit()
        status, payload, _ = self.chat({"text": "你好", "byok_key": KEY_MARKER})
        self.assertEqual(status, 400, payload)
        self.assertEqual(payload["type"], "DeployBYOKUnsupported")
        entries = self.entries()
        self.assertEqual(len(entries), 1)
        entry = entries[0]
        self.assertEqual(entry["template"], "openai")
        self.assertIs(entry["byok"], True)
        self.assertIsNone(entry["model"])
        self.assertIsNone(entry["usage"])
        content = self.audit_path.read_text(encoding="utf-8")
        self.assertNotIn(KEY_MARKER, content)
        self.assertNotIn("当前模型模板不支持 BYOK", content)

    def test_llm_error_response_is_audited(self) -> None:
        self.fake_app.error = LLMError(ERROR_MARKER)
        self.clear_audit()
        status, payload, _ = self.chat({"text": "你好"})
        self.assertEqual(status, 502, payload)
        entries = self.entries()
        self.assertEqual(len(entries), 1)
        self.assertIsNone(entries[0]["model"])
        self.assertIsNone(entries[0]["usage"])
        self.assertNotIn(ERROR_MARKER, self.audit_path.read_text(encoding="utf-8"))

    # ---------------------------------------------------------- 被门拒绝不记
    def test_401_is_not_audited(self) -> None:
        self.clear_audit()
        status, payload, _ = self.json_request("GET", "/api/health", cookie="")
        self.assertEqual(status, 401, payload)
        self.assertEqual(self.entries(), [])

    def test_429_is_not_audited(self) -> None:
        self.switch_state(rate_limit_per_minute=2)
        self.clear_audit()
        self.assertEqual(self.json_request("GET", "/api/health")[0], 200)
        self.assertEqual(self.json_request("GET", "/api/health")[0], 429)
        self.assertEqual(len(self.entries()), 1)

    def test_non_api_request_is_not_audited(self) -> None:
        self.clear_audit()
        status, _, _ = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertEqual(self.entries(), [])

    # -------------------------------------------------------------- 失败兜底
    def test_unwritable_audit_path_does_not_fail_request(self) -> None:
        (self.dir / "blocked").mkdir()
        self.switch_state(audit_log="blocked")
        captured = io.StringIO()
        with contextlib.redirect_stdout(captured):
            status, payload, _ = self.json_request("GET", "/api/health")
        self.assertEqual(status, 200, payload)
        output = captured.getvalue()
        self.assertIn("审计写入失败", output)
        for marker in (TEXT_MARKER, KEY_MARKER):
            with self.subTest(marker=marker):
                self.assertNotIn(marker, output)

    def test_status_exposes_live_audit_switch_and_path(self) -> None:
        status, payload, _ = self.json_request("GET", "/api/deploy/status")
        self.assertEqual(status, 200, payload)
        self.assertEqual(
            payload["audit"],
            {"enabled": True, "path": str(Path("logs") / "audit.jsonl")},
        )


if __name__ == "__main__":
    unittest.main()
