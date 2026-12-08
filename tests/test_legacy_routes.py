"""旧路由退役测试（v3.3.0）：`/voice` 与 `/voice.html` 302 到主应用。

背景：`static/voice.html` 是 w0.4 遗留的声纹可视化页，与主应用 `app.html` 脱节
（页脚仍写 w0.4、说明仍写「ASR 未接入」）。v3.3.0 删除该页并把两个旧路径
302 到 `/`，避免读者/书签落到废弃页面。

接缝：stdlib ``ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)`` + 真实
`static/` 目录（只读，不写仓库）。不加载模型、不发网络请求。
"""

from __future__ import annotations

from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
import sys
import threading
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import paths  # noqa: E402

paths.install_sys_path()
import server  # noqa: E402


class LegacyVoiceRouteTests(unittest.TestCase):
    def setUp(self) -> None:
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

    def request(self, path: str) -> tuple[int, bytes, dict]:
        connection = HTTPConnection("127.0.0.1", self.httpd.server_port, timeout=5)
        try:
            connection.request("GET", path)
            response = connection.getresponse()
            return response.status, response.read(), dict(response.getheaders())
        finally:
            connection.close()

    def test_voice_page_redirects_to_app(self) -> None:
        for path in ("/voice", "/voice.html"):
            status, body, headers = self.request(path)
            self.assertEqual(status, 302, path)
            self.assertEqual(headers.get("Location"), "/", path)
            self.assertEqual(body, b"", f"{path} 重定向不应带正文")

    def test_legacy_voice_page_file_removed(self) -> None:
        self.assertFalse((ROOT / "static" / "voice.html").exists(), "static/voice.html 应已删除")
        status, _body, _headers = self.request("/static/voice.html")
        self.assertEqual(status, 404)

    def test_main_app_still_served(self) -> None:
        status, body, _headers = self.request("/app.html")
        self.assertEqual(status, 200)
        self.assertIn(b"<!doctype html>", body[:64].lower())


if __name__ == "__main__":
    unittest.main()
