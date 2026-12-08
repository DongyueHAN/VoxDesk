"""S2 SSRF 校验测试：`search.py` web_fetch 的校验层。

测试面 = 可注入的校验 seam（ticket S2）：
- `_validate_fetch_url(url, *, resolver=...)`：scheme/凭据/长度 + 解析后全部
  A/AAAA 必须为公网地址；resolver 注入，测试**零真实 DNS 公网查询**。
- `_validate_redirect_chain(url, *, resolver=..., opener=...)`：不跟随重定向的
  探测链，每一跳 Location 重新校验；opener 注入 fake。
- `_post` 响应体上限与显式超时：本机 `http.server`（127.0.0.1:0）验证，不发
  真实公网请求。
- `fetch()` 生产接线：默认接入本地重定向链校验（`FETCH_PROBE_TIMEOUT` 3s、
  最多 `MAX_REDIRECTS` 跳）；私网 URL / 危险重定向目标在调用 DeepSeek API
  之前就被拒；探测基础设施失败（`RedirectProbeError`）只告警、继续抓取。

跑法（仓库根）：
    & 'D:\\VoxDesk\\.agents\\impl-venv\\Scripts\\python.exe' -m pytest tests/test_search_ssrf.py -q
"""

from __future__ import annotations

import contextlib
import http.server
import io
import socket
import sys
import threading
import time
import unittest
import urllib.error
from pathlib import Path
from unittest import mock
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import search  # noqa: E402
from search import (  # noqa: E402
    DeepSeekSearch,
    RedirectProbeError,
    SearchError,
    _validate_fetch_url,
)

PUBLIC_IPV4 = "93.184.216.34"
PUBLIC_IPV6 = "2001:4860:4860::8888"


def resolver_returning(*records):
    """fake resolver：返回固定 A/AAAA 记录，并记录调用参数。"""

    def resolve(host, port):
        resolve.calls.append((host, port))
        return list(records)

    resolve.calls = []
    return resolve


def fake_opener(table):
    """fake 不跟随重定向 opener：url -> (status, location)。"""

    def probe(url, *, timeout=None):
        probe.calls.append(url)
        return table.get(url, (200, None))

    probe.calls = []
    return probe


class UrlShapeValidationTests(unittest.TestCase):
    """校验第 1 层：只允许公网 http/https、无凭据、长度受限。"""

    def test_public_https_url_passes_and_is_stripped(self):
        resolver = resolver_returning(PUBLIC_IPV4)
        validated = _validate_fetch_url(" https://example.com/news?q=1 ", resolver=resolver)
        self.assertEqual(validated, "https://example.com/news?q=1")
        self.assertEqual(resolver.calls, [("example.com", 443)])

    def test_public_ipv6_record_passes(self):
        _validate_fetch_url("https://example.com/", resolver=resolver_returning(PUBLIC_IPV6))

    def test_default_ports_are_passed_to_resolver(self):
        https = resolver_returning(PUBLIC_IPV4)
        _validate_fetch_url("https://example.com/x", resolver=https)
        self.assertEqual(https.calls, [("example.com", 443)])
        http = resolver_returning(PUBLIC_IPV4)
        _validate_fetch_url("http://example.com/x", resolver=http)
        self.assertEqual(http.calls, [("example.com", 80)])

    def test_explicit_port_is_passed_to_resolver(self):
        resolver = resolver_returning(PUBLIC_IPV4)
        _validate_fetch_url("https://example.com:8443/x", resolver=resolver)
        self.assertEqual(resolver.calls, [("example.com", 8443)])

    def test_rejects_non_http_scheme(self):
        for url in ("file:///C:/Windows/win.ini", "ftp://example.com/f", "javascript:alert(1)"):
            with self.subTest(url=url):
                with self.assertRaises(SearchError) as ctx:
                    _validate_fetch_url(url, resolver=resolver_returning(PUBLIC_IPV4))
                self.assertIn("http/https", str(ctx.exception))

    def test_rejects_missing_host(self):
        for url in ("", "   ", "https://", "http:///only-path"):
            with self.subTest(url=url):
                with self.assertRaises(SearchError):
                    _validate_fetch_url(url, resolver=resolver_returning(PUBLIC_IPV4))

    def test_rejects_userinfo_credentials(self):
        for url in (
            "http://user:pass@example.com/",
            "https://token@example.com/",
        ):
            with self.subTest(url=url):
                with self.assertRaises(SearchError) as ctx:
                    _validate_fetch_url(url, resolver=resolver_returning(PUBLIC_IPV4))
                self.assertIn("用户名密码", str(ctx.exception))

    def test_rejects_too_long_url(self):
        url = "https://example.com/" + "a" * search.MAX_URL_LENGTH
        with self.assertRaises(SearchError) as ctx:
            _validate_fetch_url(url, resolver=resolver_returning(PUBLIC_IPV4))
        self.assertIn("过长", str(ctx.exception))


class AddressPolicyTests(unittest.TestCase):
    """校验第 2 层：解析后的全部 A/AAAA 记录必须为公网地址。"""

    def test_rejects_private_loopback_link_local_reserved_ipv4(self):
        addresses = (
            "10.0.0.1",  # 10/8
            "172.16.5.4",  # 172.16/12
            "192.168.1.10",  # 192.168/16
            "127.0.0.1",  # 回环
            "169.254.169.254",  # 链路本地 / 云元数据
            "0.0.0.0",  # 未指定
            "100.64.0.1",  # 运营商级 NAT
            "224.0.0.1",  # 多播
            "240.0.0.1",  # 保留
            "192.0.2.10",  # TEST-NET
        )
        for address in addresses:
            with self.subTest(address=address):
                with self.assertRaises(SearchError) as ctx:
                    _validate_fetch_url("https://example.com/", resolver=resolver_returning(address))
                self.assertIn("非公网", str(ctx.exception))

    def test_rejects_ipv6_loopback_link_local_ula_unspecified_mapped(self):
        addresses = (
            "::1",
            "fe80::1",
            "fc00::1",
            "fd12:3456:789a::1",
            "::",
            "::ffff:127.0.0.1",
            "::ffff:10.0.0.1",
            "::ffff:224.0.0.1",
            "::ffff:169.254.169.254",
        )
        for address in addresses:
            with self.subTest(address=address):
                with self.assertRaises(SearchError) as ctx:
                    _validate_fetch_url("https://example.com/", resolver=resolver_returning(address))
                self.assertIn("非公网", str(ctx.exception))

    def test_any_non_public_record_rejects_whole_answer_set(self):
        # DNS rebinding 形状：同一次解析返回 [公网, 私网]（或反序）→ 整组拒绝。
        for records in (
            (PUBLIC_IPV4, "10.0.0.1"),
            ("10.0.0.1", PUBLIC_IPV4),
            (PUBLIC_IPV4, PUBLIC_IPV6, "fe80::1"),
        ):
            with self.subTest(records=records):
                with self.assertRaises(SearchError) as ctx:
                    _validate_fetch_url("https://example.com/", resolver=resolver_returning(*records))
                self.assertIn("非公网", str(ctx.exception))

    def test_ip_literal_private_rejected_without_dns(self):
        resolver = mock.Mock(side_effect=AssertionError("字面量 IP 不应触发 DNS 解析"))
        for url in (
            "http://127.0.0.1:8800/admin",
            "http://169.254.169.254/latest/meta-data/",
            "http://10.1.2.3/",
            "http://[::1]:8800/",
        ):
            with self.subTest(url=url):
                with self.assertRaises(SearchError):
                    _validate_fetch_url(url, resolver=resolver)
        resolver.assert_not_called()

    def test_ip_literal_public_passes_without_dns(self):
        resolver = mock.Mock(side_effect=AssertionError("字面量 IP 不应触发 DNS 解析"))
        _validate_fetch_url("http://93.184.216.34:8080/x", resolver=resolver)
        resolver.assert_not_called()

    def test_localhost_rejected_with_default_resolver(self):
        # 默认 resolver = socket.getaddrinfo；localhost 走本机 hosts，不访问公网。
        with self.assertRaises(SearchError):
            _validate_fetch_url("http://localhost:8800/")

    def test_resolution_failure_is_search_error(self):
        def broken(host, port):
            raise socket.gaierror("no such host")

        with self.assertRaises(SearchError) as ctx:
            _validate_fetch_url("https://nope.invalid/", resolver=broken)
        self.assertIn("解析失败", str(ctx.exception))

    def test_empty_answer_set_is_search_error(self):
        with self.assertRaises(SearchError) as ctx:
            _validate_fetch_url("https://nope.invalid/", resolver=lambda host, port: [])
        self.assertIn("解析失败", str(ctx.exception))

    def test_unrecognized_record_is_rejected(self):
        with self.assertRaises(SearchError) as ctx:
            _validate_fetch_url("https://example.com/", resolver=lambda host, port: ["not-an-ip"])
        self.assertIn("非公网", str(ctx.exception))

    def test_unicode_error_from_resolver_is_search_error(self):
        # Windows 上 getaddrinfo 对不可 IDNA 编码的域名抛 UnicodeError，不是 OSError。
        def broken(host, port):
            raise UnicodeError("idna")

        with self.assertRaises(SearchError) as ctx:
            _validate_fetch_url("https://例子.测试/", resolver=broken)
        self.assertIn("解析失败", str(ctx.exception))

    def test_proxy_fake_ip_answer_set_allowed(self):
        # 本机代理（Clash/sing-box 等）fake-ip DNS 会把所有外网域名解析到
        # 198.18.0.0/15（IANA benchmarking 段），本地无法得知真实 A/AAAA。
        # 整组答案都在该段时视为「无法判定」放行，否则 fake-ip 环境下 web_fetch
        # 全部不可用。这是显式记录在 search 模块注释里的已知限制。
        _validate_fetch_url("https://example.com/", resolver=resolver_returning("198.18.0.207"))

    def test_proxy_fake_ip_mixed_with_private_record_rejected(self):
        with self.assertRaises(SearchError) as ctx:
            _validate_fetch_url(
                "https://example.com/", resolver=resolver_returning("198.18.0.207", "10.0.0.1")
            )
        self.assertIn("非公网", str(ctx.exception))

    def test_proxy_fake_ip_literal_still_rejected(self):
        # 只有「域名解析结果」可能是 fake-ip；字面量 URL 不享受放行。
        with self.assertRaises(SearchError):
            _validate_fetch_url("http://198.18.0.207/")


class RedirectChainValidationTests(unittest.TestCase):
    """校验第 3 层：不跟随重定向的探测链，每一跳 Location 重新校验。"""

    START = "https://example.com/page"

    def all_public(self):
        def resolve(host, port):
            return [PUBLIC_IPV6 if host.endswith("example.net") else PUBLIC_IPV4]

        return resolve

    def test_public_redirect_chain_followed_and_final_url_returned(self):
        probe = fake_opener(
            {
                self.START: (302, "https://cdn.example.net/moved"),
                "https://cdn.example.net/moved": (301, "https://cdn.example.net/final"),
                "https://cdn.example.net/final": (200, None),
            }
        )
        final = search._validate_redirect_chain(self.START, resolver=self.all_public(), opener=probe)
        self.assertEqual(final, "https://cdn.example.net/final")
        self.assertEqual(
            probe.calls,
            [self.START, "https://cdn.example.net/moved", "https://cdn.example.net/final"],
        )

    def test_non_redirect_response_returns_start_url(self):
        probe = fake_opener({self.START: (200, None)})
        self.assertEqual(
            search._validate_redirect_chain(self.START, resolver=self.all_public(), opener=probe),
            self.START,
        )

    def test_relative_location_is_resolved(self):
        probe = fake_opener({self.START: (302, "/elsewhere"), "https://example.com/elsewhere": (200, None)})
        final = search._validate_redirect_chain(self.START, resolver=self.all_public(), opener=probe)
        self.assertEqual(final, "https://example.com/elsewhere")

    def test_redirect_to_private_ip_literal_rejected(self):
        probe = fake_opener({self.START: (302, "http://169.254.169.254/latest/meta-data/")})
        resolver = mock.Mock(return_value=[PUBLIC_IPV4])
        with self.assertRaises(SearchError) as ctx:
            search._validate_redirect_chain(self.START, resolver=resolver, opener=probe)
        self.assertIn("非公网", str(ctx.exception))
        # 起始域名解析一次；私网字面量目标不再触发 DNS。探测到一跳后即被拒。
        self.assertEqual(resolver.call_count, 1)
        self.assertEqual(len(probe.calls), 1)

    def test_redirect_to_host_resolving_private_rejected(self):
        # 重定向重新校验：公网 URL 302 到解析为内网的域名 → 拒绝。
        def resolve(host, port):
            return {"example.com": [PUBLIC_IPV4], "intranet.example": ["10.0.0.7"]}[host]

        probe = fake_opener({self.START: (302, "https://intranet.example/admin")})
        with self.assertRaises(SearchError) as ctx:
            search._validate_redirect_chain(self.START, resolver=resolve, opener=probe)
        self.assertIn("10.0.0.7", str(ctx.exception))

    def test_redirect_to_non_http_scheme_rejected(self):
        probe = fake_opener({self.START: (302, "file:///C:/Windows/win.ini")})
        with self.assertRaises(SearchError) as ctx:
            search._validate_redirect_chain(self.START, resolver=self.all_public(), opener=probe)
        self.assertIn("http/https", str(ctx.exception))

    def test_redirect_to_userinfo_url_rejected(self):
        probe = fake_opener({self.START: (302, "https://user:pass@example.com/")})
        with self.assertRaises(SearchError) as ctx:
            search._validate_redirect_chain(self.START, resolver=self.all_public(), opener=probe)
        self.assertIn("用户名密码", str(ctx.exception))

    def test_redirect_without_location_rejected(self):
        probe = fake_opener({self.START: (302, None)})
        with self.assertRaises(SearchError) as ctx:
            search._validate_redirect_chain(self.START, resolver=self.all_public(), opener=probe)
        self.assertIn("Location", str(ctx.exception))

    def test_redirect_loop_rejected_after_limit(self):
        probe = mock.Mock(return_value=(302, self.START))
        with self.assertRaises(SearchError) as ctx:
            search._validate_redirect_chain(self.START, resolver=self.all_public(), opener=probe)
        self.assertIn("重定向次数", str(ctx.exception))
        # 起始 URL + 最多 max_redirects 次探测后停止，不能无限循环。
        self.assertLessEqual(probe.call_count, search.MAX_REDIRECTS + 1)

    def test_all_3xx_statuses_are_treated_as_redirects(self):
        for status in (301, 302, 303, 307, 308):
            with self.subTest(status=status):
                probe = fake_opener({self.START: (status, "https://example.com/next"), "https://example.com/next": (200, None)})
                final = search._validate_redirect_chain(self.START, resolver=self.all_public(), opener=probe)
                self.assertEqual(final, "https://example.com/next")

    def test_private_start_url_rejected_before_probing(self):
        probe = fake_opener({})
        with self.assertRaises(SearchError):
            search._validate_redirect_chain("http://127.0.0.1:8800/x", resolver=self.all_public(), opener=probe)
        self.assertEqual(probe.calls, [])


class _QuietServer(http.server.ThreadingHTTPServer):
    """测试服务器：客户端提前断开（超时用例）时不打印 handler 栈。"""

    daemon_threads = True

    def handle_error(self, request, client_address):  # noqa: ANN001 - 对齐 stdlib 签名
        pass


class _JsonHandler(http.server.BaseHTTPRequestHandler):
    response_body = b'{"ok": true}'
    delay = 0.0

    def do_POST(self):  # noqa: N802 - stdlib 命名
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        if self.delay:
            time.sleep(self.delay)
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(self.response_body)))
        self.end_headers()
        self.wfile.write(self.response_body)

    def log_message(self, *args):  # noqa: ANN002 - stdlib 命名
        pass


def start_json_server(*, body=b'{"ok": true}', delay=0.0):
    handler = type("Handler", (_JsonHandler,), {"response_body": body, "delay": delay})
    server = _QuietServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


def stop_server(server):
    server.shutdown()
    server.server_close()


class _ProbeHandler(http.server.BaseHTTPRequestHandler):
    redirect_target = None
    head_status = None
    paths = None

    def _handle(self):  # noqa: ANN202 - stdlib 命名
        parsed = urlparse(self.path)
        self.paths.append((self.command, parsed.path))
        if self.command == "HEAD" and self.head_status is not None:
            self.send_response(self.head_status)
            self.end_headers()
            return
        if parsed.path == "/start" and self.redirect_target:
            self.send_response(302)
            self.send_header("Location", self.redirect_target)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(b"ok")

    do_GET = _handle
    do_HEAD = _handle

    def log_message(self, *args):  # noqa: ANN002 - stdlib 命名
        pass


def start_probe_server(*, redirect_target=None, head_status=None):
    handler = type(
        "ProbeHandler",
        (_ProbeHandler,),
        {"redirect_target": redirect_target, "head_status": head_status, "paths": []},
    )
    server = _QuietServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}", handler.paths


class ResponseLimitAndTimeoutTests(unittest.TestCase):
    """校验第 4 层：DeepSeek 响应体上限与显式超时（本机 http.server，零公网）。"""

    def _post(self, base_url, *, timeout=5.0):
        client = DeepSeekSearch(api_key="test-key", timeout=timeout)
        with mock.patch.object(search, "BASE_URL", base_url):
            return client._post(search.SEARCH_PATH, {"query": "x"})

    def test_small_json_response_parses(self):
        server, base = start_json_server(body=b'{"results": []}')
        self.addCleanup(stop_server, server)
        self.assertEqual(self._post(base), {"results": []})

    def test_response_body_at_limit_is_allowed(self):
        padding = b"a" * (search.MAX_RESPONSE_BYTES - len(b'{"x":""}'))
        server, base = start_json_server(body=b'{"x":"' + padding + b'"}')
        self.addCleanup(stop_server, server)
        data = self._post(base)
        self.assertEqual(len(data["x"]), search.MAX_RESPONSE_BYTES - len(b'{"x":""}'))

    def test_oversize_response_body_rejected(self):
        server, base = start_json_server(body=b"x" * (search.MAX_RESPONSE_BYTES + 1))
        self.addCleanup(stop_server, server)
        with self.assertRaises(SearchError) as ctx:
            self._post(base)
        self.assertIn("响应体", str(ctx.exception))

    def test_response_read_timeout_is_search_error(self):
        server, base = start_json_server(delay=2.0)
        self.addCleanup(stop_server, server)
        with self.assertRaises(SearchError) as ctx:
            self._post(base, timeout=0.2)
        self.assertIn("超时", str(ctx.exception))


class FetchProductionWiringTests(unittest.TestCase):
    """生产路径接线：`fetch()` 在调用 DeepSeek API 之前完成 URL + 重定向链校验。

    默认契约：本地重定向预检开启（3s / 最多 5 跳）。探测基础设施失败只告警，
    继续交给服务端抓取；重定向目标危险才拒绝。
    """

    def test_fetch_rejects_private_literal_before_api_call(self):
        client = DeepSeekSearch(api_key="test-key")
        with mock.patch.object(DeepSeekSearch, "_post") as post:
            with self.assertRaises(SearchError):
                client.fetch("http://127.0.0.1:8800/admin")
        post.assert_not_called()

    def test_fetch_rejects_private_resolution_before_api_call(self):
        client = DeepSeekSearch(api_key="test-key", resolver=lambda host, port: ["10.0.0.7"])
        with mock.patch.object(DeepSeekSearch, "_post") as post:
            with self.assertRaises(SearchError) as ctx:
                client.fetch("https://intranet.example/admin")
        self.assertIn("非公网", str(ctx.exception))
        post.assert_not_called()

    def test_fetch_rejects_old_shape_violations(self):
        client = DeepSeekSearch(api_key="test-key", resolver=lambda host, port: [PUBLIC_IPV4])
        for url in ("file:///C:/Windows/win.ini", "https://user:pass@example.com/"):
            with self.subTest(url=url):
                with mock.patch.object(DeepSeekSearch, "_post") as post:
                    with self.assertRaises(SearchError):
                        client.fetch(url)
                post.assert_not_called()

    def test_fetch_allows_public_url_and_keeps_response_shape(self):
        client = DeepSeekSearch(api_key="test-key", resolver=lambda host, port: [PUBLIC_IPV4])
        with (
            mock.patch.object(search, "_default_probe", return_value=(200, None)),
            mock.patch.object(
                DeepSeekSearch, "_post", return_value={"title": "t", "content": "c"}
            ) as post,
        ):
            page = client.fetch(" https://example.com/now ")
        self.assertEqual(page, {"title": "t", "content": "c"})
        path, payload = post.call_args.args
        self.assertEqual(path, search.FETCH_PATH)
        self.assertTrue(payload["url"].startswith("https://example.com/now?"))
        self.assertIn("_voxdesk_ts=", payload["url"])  # 原有反缓存参数保留

    def test_fetch_probes_redirects_by_default(self):
        # 评审 E 项契约：默认即启用本地重定向链校验（不再需要 probe_redirects=True）。
        client = DeepSeekSearch(api_key="test-key", resolver=lambda host, port: [PUBLIC_IPV4])
        self.assertTrue(client.probe_redirects)
        with (
            mock.patch.object(search, "_default_probe", return_value=(200, None)) as probe,
            mock.patch.object(DeepSeekSearch, "_post", return_value={"content": "x"}) as post,
        ):
            self.assertEqual(client.fetch("https://example.com/now"), {"content": "x"})
        probe.assert_called_once()
        post.assert_called_once()
        # fetch 探测使用 3s 短超时，不复用 10s 的 PROBE_TIMEOUT（生产延迟上限）。
        self.assertEqual(search.FETCH_PROBE_TIMEOUT, 3.0)
        self.assertEqual(probe.call_args.kwargs["timeout"], search.FETCH_PROBE_TIMEOUT)

    def test_probe_redirects_can_still_be_disabled_explicitly(self):
        # 保留开关：显式 False 时完全不做本地探测（离线/降级路径）。
        client = DeepSeekSearch(
            api_key="test-key",
            resolver=lambda host, port: [PUBLIC_IPV4],
            probe_redirects=False,
        )
        with (
            mock.patch.object(
                search, "_default_probe", side_effect=AssertionError("不应探测")
            ) as probe,
            mock.patch.object(DeepSeekSearch, "_post", return_value={"content": "x"}) as post,
        ):
            self.assertEqual(client.fetch("https://example.com/now"), {"content": "x"})
        probe.assert_not_called()
        post.assert_called_once()

    def test_fetch_blocks_private_redirect_before_api_call_by_default(self):
        client = DeepSeekSearch(api_key="test-key", resolver=lambda host, port: [PUBLIC_IPV4])
        with (
            mock.patch.object(
                search, "_default_probe", return_value=(302, "http://169.254.169.254/latest/meta-data/")
            ),
            mock.patch.object(DeepSeekSearch, "_post") as post,
        ):
            with self.assertRaises(SearchError) as ctx:
                client.fetch("https://example.com/go")
        self.assertIn("非公网", str(ctx.exception))
        # 危险目标必须是策略拒绝，不能被当成「探测基础设施失败」降级放行。
        self.assertNotIsInstance(ctx.exception, RedirectProbeError)
        post.assert_not_called()

    def test_fetch_follows_public_redirect_chain_by_default(self):
        client = DeepSeekSearch(api_key="test-key", resolver=lambda host, port: [PUBLIC_IPV4])
        with (
            mock.patch.object(
                search,
                "_default_probe",
                side_effect=[(302, "https://cdn.example.net/final"), (200, None)],
            ) as probe,
            mock.patch.object(DeepSeekSearch, "_post", return_value={"content": "x"}) as post,
        ):
            self.assertEqual(client.fetch("https://example.com/now"), {"content": "x"})
        self.assertEqual(probe.call_count, 2)
        post.assert_called_once()

    def test_fetch_probe_infrastructure_failure_warns_and_fetches(self):
        # 探测基础设施失败（连接失败/超时/DNS 临时故障）≠ 目标危险：告警后继续抓取。
        client = DeepSeekSearch(api_key="test-key", resolver=lambda host, port: [PUBLIC_IPV4])
        stdout = io.StringIO()
        with (
            mock.patch.object(
                search,
                "_default_probe",
                side_effect=RedirectProbeError("重定向预检失败：连接被拒绝"),
            ) as probe,
            mock.patch.object(DeepSeekSearch, "_post", return_value={"content": "ok"}) as post,
            contextlib.redirect_stdout(stdout),
        ):
            page = client.fetch("https://example.com/now")
        self.assertEqual(page, {"content": "ok"})
        probe.assert_called_once()
        post.assert_called_once()
        output = stdout.getvalue()
        self.assertIn("[search]", output)
        self.assertIn("跳过本地校验继续抓取", output)
        self.assertIn("连接被拒绝", output)

    def test_fetch_tolerates_real_probe_network_error_shape(self):
        # 端到端形状：真实 `_default_probe` 把 URLError 翻成 RedirectProbeError，
        # fetch 告警后继续（不是 mock 直接塞异常）。
        client = DeepSeekSearch(api_key="test-key", resolver=lambda host, port: [PUBLIC_IPV4])
        broken_opener = mock.Mock()
        broken_opener.open.side_effect = urllib.error.URLError("connection refused")
        stdout = io.StringIO()
        with (
            mock.patch.object(search.urllib.request, "build_opener", return_value=broken_opener),
            mock.patch.object(DeepSeekSearch, "_post", return_value={"content": "ok"}) as post,
            contextlib.redirect_stdout(stdout),
        ):
            page = client.fetch("https://example.com/now")
        self.assertEqual(page, {"content": "ok"})
        post.assert_called_once()
        self.assertIn("跳过本地校验继续抓取", stdout.getvalue())

    def test_fetch_allows_proxy_fake_ip_with_default_probe(self):
        # fake-ip 例外（lead 批准）在默认接入探测后的 fetch 生产路径仍放行。
        client = DeepSeekSearch(api_key="test-key", resolver=lambda host, port: ["198.18.0.207"])
        with (
            mock.patch.object(search, "_default_probe", return_value=(200, None)),
            mock.patch.object(DeepSeekSearch, "_post", return_value={"content": "x"}) as post,
        ):
            self.assertEqual(client.fetch("https://example.com/now"), {"content": "x"})
        post.assert_called_once()


class RedirectProbeAdapterTests(unittest.TestCase):
    """默认探测器的机械行为（本机 server）：不跟随、HEAD 优先、405 回退 GET。"""

    def _probe(self, base, path="/start", timeout=5.0):
        return search._default_probe(base + path, timeout=timeout)

    def test_does_not_follow_redirect(self):
        server, base, paths = start_probe_server(redirect_target="/start")
        self.addCleanup(stop_server, server)
        self.assertEqual(self._probe(base), (302, "/start"))
        self.assertEqual(paths, [("HEAD", "/start")])

    def test_non_redirect_returns_status_without_location(self):
        server, base, paths = start_probe_server()
        self.addCleanup(stop_server, server)
        self.assertEqual(self._probe(base, "/plain"), (200, None))
        self.assertEqual(paths, [("HEAD", "/plain")])

    def test_head_rejected_falls_back_to_get(self):
        server, base, paths = start_probe_server(redirect_target="/next", head_status=405)
        self.addCleanup(stop_server, server)
        self.assertEqual(self._probe(base), (302, "/next"))
        self.assertEqual([method for method, _path in paths], ["HEAD", "GET"])

    def test_timeout_is_redirect_probe_error(self):
        # 探测基础设施失败用独立异常类型：fetch 会告警放行，而不是当成危险目标拒绝。
        broken = mock.Mock()
        broken.open.side_effect = TimeoutError("timed out")
        with mock.patch.object(search.urllib.request, "build_opener", return_value=broken):
            with self.assertRaises(RedirectProbeError) as ctx:
                search._default_probe("https://example.com/x", timeout=0.01)
        self.assertIn("预检超时", str(ctx.exception))
        self.assertIsInstance(ctx.exception, SearchError)  # 兼容旧契约：仍是 SearchError

    def test_connection_error_is_redirect_probe_error(self):
        broken = mock.Mock()
        broken.open.side_effect = urllib.error.URLError("connection refused")
        with mock.patch.object(search.urllib.request, "build_opener", return_value=broken):
            with self.assertRaises(RedirectProbeError) as ctx:
                search._default_probe("https://example.com/x", timeout=0.01)
        self.assertIn("预检失败", str(ctx.exception))

    def test_connection_refused_loopback_is_redirect_probe_error(self):
        # 真实 socket 失败路径（仅回环，零公网）：连接被拒 → 探测基础设施失败。
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        with self.assertRaises(RedirectProbeError) as ctx:
            search._default_probe(f"http://127.0.0.1:{port}/", timeout=2.0)
        self.assertIn("预检失败", str(ctx.exception))


class ExecuteToolSemanticsTests(unittest.TestCase):
    """既有语义保持：校验失败只回填工具错误文本，不抛穿。"""

    def test_web_fetch_private_url_becomes_tool_error_content(self):
        client = DeepSeekSearch(api_key="test-key")
        content, sources = client.execute_tool("web_fetch", {"url": "http://192.168.0.1/"})
        self.assertIn("工具调用失败", content)
        self.assertIn("非公网", content)
        self.assertEqual(sources, [])

    def test_web_fetch_resolution_failure_becomes_tool_error_content(self):
        client = DeepSeekSearch(api_key="test-key", resolver=lambda host, port: [])
        content, sources = client.execute_tool("web_fetch", {"url": "https://nope.invalid/x"})
        self.assertIn("工具调用失败", content)
        self.assertIn("解析失败", content)
        self.assertEqual(sources, [])
