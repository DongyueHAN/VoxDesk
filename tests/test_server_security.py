"""S1 安全票：`/static/*` 目录包含性与显式 bool 解析的 seam 测试。

接缝（ticket S1 指定）：
- HTTP 面：stdlib ``ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)``
  + 临时目录（造 ``static/`` 与静态目录外的敏感文件），用 ``http.client``
  发原始请求路径。断言穿越变体（``..``、反斜杠、百分号编码、绝对路径、
  符号链接）一律 404 且响应体不含敏感内容；合法文件仍 200。
- 解析面：直接测 ``server._as_bool``（JSON 布尔/字符串/数字/缺失/未知），
  再接缝验证 ``/api/chat`` 的 speak/web/track_playback 与 archived 查询。

不加载模型、不发网络请求、不碰真实数据目录。
"""

from __future__ import annotations

from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import paths  # noqa: E402

paths.install_sys_path()
import server  # noqa: E402

SECRET = "TOP-SECRET-CONTENT-7f3a"
PNG = b"\x89PNG\r\n\x1a\n" + b"fake-png-body"


class HttpTestCase(unittest.TestCase):
    """起一个端口 0 的本地 handler，收尾保证线程与监听都关掉。"""

    def start_httpd(self) -> None:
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

    def request(self, method: str, raw_path: str, body: str | None = None) -> tuple[int, bytes, dict]:
        connection = HTTPConnection("127.0.0.1", self.httpd.server_port, timeout=5)
        try:
            headers = {"Content-Type": "application/json"} if body is not None else {}
            connection.request(method, raw_path, body, headers)
            response = connection.getresponse()
            return response.status, response.read(), dict(response.getheaders())
        finally:
            connection.close()


class StaticContainmentTests(HttpTestCase):
    """`/static/*` 只服务 STATIC 内的文件；越界一律 404 且不回显。"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.static = self.root / "static"
        self.static.mkdir()
        (self.static / "hello.png").write_bytes(PNG)
        self.secret = self.root / "secret.txt"
        self.secret.write_text(SECRET, encoding="utf-8")
        old_static = server.STATIC
        server.STATIC = self.static
        self.addCleanup(setattr, server, "STATIC", old_static)
        self.start_httpd()

    def assert_blocked(self, raw_path: str) -> None:
        status, body, _ = self.request("GET", raw_path)
        self.assertEqual(status, 404, f"{raw_path} 越界必须 404")
        text = body.decode("utf-8", "replace")
        self.assertNotIn(SECRET, text, f"{raw_path} 泄漏了静态目录外的内容")
        self.assertNotIn(self.secret.name, text, f"{raw_path} 回显了文件路径")

    def test_parent_traversal_is_404(self) -> None:
        self.assert_blocked("/static/../secret.txt")

    def test_nested_parent_traversal_is_404(self) -> None:
        self.assert_blocked("/static/./../secret.txt")

    def test_percent_encoded_traversal_is_404(self) -> None:
        self.assert_blocked("/static/..%2fsecret.txt")
        self.assert_blocked("/static/..%5csecret.txt")

    def test_backslash_traversal_is_404(self) -> None:
        self.assert_blocked("/static/..\\secret.txt")
        self.assert_blocked("/static/..\\..\\secret.txt")

    def test_absolute_path_is_404(self) -> None:
        absolute = self.secret.as_posix()
        self.assert_blocked(f"/static/{absolute}")
        self.assert_blocked(f"/static/\\{absolute}")

    def test_symlink_escape_is_404(self) -> None:
        link = self.static / "escape.txt"
        try:
            os.symlink(self.secret, link)
        except (OSError, NotImplementedError) as exc:
            # Windows 默认无 SeCreateSymbolicLinkPrivilege；退而验证目录
            # junction——同样是 resolve() 必须跟随的链接逃逸面。
            self._assert_junction_escape_blocked(exc)
            return
        self.assert_blocked("/static/escape.txt")

    def _assert_junction_escape_blocked(self, symlink_error: Exception) -> None:
        if os.name != "nt":
            self.skipTest(f"当前环境不允许创建符号链接：{symlink_error}")
        junction = self.static / "jump"
        result = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(junction), str(self.root)],
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            self.skipTest(f"符号链接与 junction 均不可用：{symlink_error} / {result.stderr.strip()}")
        self.addCleanup(os.rmdir, junction)
        self.assert_blocked("/static/jump/secret.txt")

    def test_legit_static_file_is_200(self) -> None:
        status, body, headers = self.request("GET", "/static/hello.png")
        self.assertEqual(status, 200)
        self.assertEqual(body, PNG)
        self.assertEqual(headers.get("Content-Type"), "image/png")

    def test_missing_static_file_is_404(self) -> None:
        status, _, _ = self.request("GET", "/static/missing.png")
        self.assertEqual(status, 404)


class AsBoolTests(unittest.TestCase):
    """`server._as_bool`：显式 bool 解析的单元契约（旧 API.md §8 #3）。"""

    def test_json_booleans_round_trip(self) -> None:
        self.assertIs(server._as_bool(True, False), True)
        self.assertIs(server._as_bool(False, True), False)

    def test_true_strings_are_case_insensitive(self) -> None:
        for value in ("true", "TRUE", "True", "1", "yes", "YES", " yes "):
            with self.subTest(value=value):
                self.assertTrue(server._as_bool(value, False))

    def test_false_strings_are_case_insensitive(self) -> None:
        for value in ("false", "FALSE", "False", "0", "no", "NO", " false "):
            with self.subTest(value=value):
                self.assertFalse(server._as_bool(value, True))

    def test_numbers_0_and_1(self) -> None:
        self.assertTrue(server._as_bool(1, False))
        self.assertFalse(server._as_bool(0, True))
        self.assertTrue(server._as_bool(1.0, False))
        self.assertFalse(server._as_bool(0.0, True))

    def test_missing_uses_default(self) -> None:
        self.assertTrue(server._as_bool(None, True))
        self.assertFalse(server._as_bool(None, False))

    def test_unknown_value_falls_back_to_default(self) -> None:
        for value in ("maybe", "", 2, -1, [], {}, object()):
            with self.subTest(value=repr(value)):
                self.assertTrue(server._as_bool(value, True))
                self.assertFalse(server._as_bool(value, False))


class BoolEndpointTests(HttpTestCase):
    """bool 入口接缝：`/api/chat` 的 speak/web/track_playback 与 archived 查询。"""

    def setUp(self) -> None:
        self.calls: list[dict] = []
        self.archived_calls: list[bool] = []
        calls, archived_calls = self.calls, self.archived_calls

        class FakeStore:
            def list(self, archived: bool = False) -> dict:
                archived_calls.append(archived)
                return {"items": []}

        class FakeApp:
            store = FakeStore()

            def chat(self, **kwargs) -> dict:
                calls.append(kwargs)
                return {"reply": "ok"}

        old_app = server.APP
        server.APP = FakeApp()
        self.addCleanup(setattr, server, "APP", old_app)
        self.start_httpd()

    def _chat(self, **flags) -> dict:
        status, _, _ = self.request("POST", "/api/chat", json.dumps({"text": "hi", **flags}))
        self.assertEqual(status, 200)
        return self.calls[-1]

    def test_string_flags_are_parsed(self) -> None:
        call = self._chat(speak="false", web="no", track_playback="1")
        self.assertIs(call["speak"], False)
        self.assertIs(call["web"], False)
        self.assertIs(call["track_playback"], True)

    def test_missing_and_unknown_flags_use_defaults(self) -> None:
        call = self._chat(speak="maybe", web=None, track_playback="banana")
        self.assertIs(call["speak"], True)
        self.assertIs(call["web"], True)
        self.assertIs(call["track_playback"], False)
        self.assertIs(self._chat()["web"], True)

    def test_archived_query_parses_explicit_bool(self) -> None:
        cases = (("false", False), ("TRUE", True), ("0", False), ("yes", True), ("bogus", False))
        for query, expected in cases:
            with self.subTest(query=query):
                self.archived_calls.clear()
                status, _, _ = self.request("GET", f"/api/chats?archived={query}")
                self.assertEqual(status, 200)
                self.assertEqual(self.archived_calls, [expected])


if __name__ == "__main__":
    unittest.main()
