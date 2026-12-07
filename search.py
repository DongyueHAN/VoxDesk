"""DeepSeek 官方 Search / Fetch API 的工具执行层。

只做只读网络请求，不保存网页。模型通过函数工具调用：
    web_search(query) -> 标题/摘要/日期/URL
    web_fetch(url)    -> 网页 Markdown 正文（用于核实实时时钟等）
"""

from __future__ import annotations

import ipaddress
import json
import socket
import time
import urllib.error
import urllib.request
from collections import OrderedDict
from urllib.parse import urljoin, urlparse

from llm import get_api_key, load_env

BASE_URL = "https://api.deepseek.com"
SEARCH_PATH = "/v1/tools/search"
FETCH_PATH = "/v1/tools/fetch"
CACHE_TTL = 300.0
CACHE_MAX = 64
MAX_CONTENT = 6000
MAX_URL_LENGTH = 8192
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_REDIRECTS = 5
PROBE_TIMEOUT = 10.0
# fetch() 生产路径的重定向预检短超时：预检是附加防线，不能给每次 fetch 加太多延迟。
FETCH_PROBE_TIMEOUT = 3.0
_REDIRECT_STATUS = frozenset({301, 302, 303, 307, 308})
_REDIRECT_METHOD_FALLBACK = frozenset({405, 501})
# Clash/sing-box 等代理的 TUN/fake-ip 模式默认 fake-ip 池（IANA benchmarking 段）。
_PROXY_FAKE_IP_RANGE = ipaddress.ip_network("198.18.0.0/15")


class SearchError(RuntimeError):
    pass


class RedirectProbeError(SearchError):
    """本地重定向探测的**基础设施失败**（连接失败/超时/DNS 临时故障等）。

    与「重定向目标危险」的 `SearchError` 分开：`fetch()` 对本类只打一行告警，
    继续交给 DeepSeek Fetch API 服务端抓取；危险目标（私网/非法 scheme/凭据/
    跳数超限/缺 Location）则直接拒绝、不调用 `_post`。
    """


# ---------------------------------------------------------------------- SSRF 校验
#
# `web_fetch` 的 URL 来自模型（可能受搜索/网页内容诱导），必须当不可信输入处理。
# 校验分层（S2）：
#   1. `_validate_fetch_url`：scheme/凭据/长度 + host 解析后的**全部** A/AAAA
#      记录，任一私网/回环/链路本地/保留/未指定/多播地址即拒绝。
#   2. `_validate_redirect_chain`：不跟随重定向的本地探测（`fetch` 默认接入），
#      每一跳 Location 重新走 1 的校验。目标危险 → `SearchError` 拒绝；探测
#      基础设施失败 → `RedirectProbeError`，fetch 告警后降级放行。
#   3. `_post`：响应体上限 + 显式超时。
#
# 限制（必须写清）：真正抓取网页的是 DeepSeek Fetch API 服务端；本地 DNS 校验
# 与重定向预检防的是「把明显的内网地址交给第三方抓取」这一类，它无法校验服务端
# 侧的解析结果与重定向（TOCTOU/DNS rebinding 在服务端仍可能发生）。预检本身是
# 一次本机出站 HEAD/GET（不跟随、正文最多 1 字节且不读），失败只告警不阻断。
#
# 已知例外：本机代理（Clash/sing-box 等）的 TUN/fake-ip DNS 会把所有外网域名
# 解析到 198.18.0.0/15，本地拿不到真实 A/AAAA；整组答案都落在该段时放行（字面量
# IP、混合私网答案仍拒绝），否则 fake-ip 环境下 web_fetch 会全部不可用。


def _is_public_ip(value: str) -> bool:
    """判断一条 A/AAAA 记录是否为可访问的公网地址。

    ipaddress 的 `is_global` 已覆盖私网/回环/链路本地/保留/未指定/文档网段；
    多播额外判断（IPv4 多播的 is_global 为 True），IPv4-mapped IPv6 先拆包
    再判（`::ffff:224.0.0.1` 的 IPv6 层不是多播，但拆包后是）。
    """
    try:
        address = ipaddress.ip_address(str(value).strip())
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    if (
        address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_reserved
        or address.is_unspecified
        or address.is_multicast
    ):
        return False
    return bool(address.is_global)


def _is_proxy_fake_ip(value: str) -> bool:
    """是否为本地代理 fake-ip DNS 的占位地址（198.18.0.0/15）。"""
    try:
        address = ipaddress.ip_address(str(value).strip())
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return address in _PROXY_FAKE_IP_RANGE


def _resolve_host(host: str, port: int) -> list[str]:
    """默认 resolver：取 host 的全部 A/AAAA 记录（去重保序）。"""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as exc:
        raise SearchError(f"域名解析失败：{host}") from exc
    addresses: list[str] = []
    for _family, _socktype, _proto, _canonname, sockaddr in infos:
        address = str(sockaddr[0])
        if address not in addresses:
            addresses.append(address)
    return addresses


def _validate_fetch_url(url: str, *, resolver=None) -> str:
    """校验 web_fetch URL：形状（S2 第 1 步）+ 解析后的全部地址（第 2 步）。

    resolver(host, port) -> 地址字符串列表；生产路径默认 `_resolve_host`
    （socket.getaddrinfo），测试注入 fake 以保证零真实网络。返回去空白后的 URL。
    """
    url = str(url or "").strip()
    if not url:
        raise SearchError("web_fetch 需要 http/https URL")
    if len(url) > MAX_URL_LENGTH:
        raise SearchError(f"URL 过长（上限 {MAX_URL_LENGTH} 字符）")
    try:
        parsed = urlparse(url)
    except ValueError as exc:
        raise SearchError("URL 格式非法") from exc
    if parsed.scheme not in ("http", "https"):
        raise SearchError("web_fetch 只接受 http/https URL")
    if not parsed.netloc:
        raise SearchError("web_fetch URL 缺少域名")
    if "@" in parsed.netloc:
        raise SearchError("web_fetch URL 不能包含用户名密码")
    host = parsed.hostname or ""
    if not host:
        raise SearchError("web_fetch URL 缺少域名")
    try:
        port = parsed.port
    except ValueError as exc:
        raise SearchError("web_fetch URL 端口非法") from exc

    try:
        ipaddress.ip_address(host)
        literal = True
    except ValueError:
        literal = False
    if literal:
        # 字面量 IP 无需 DNS；仍统一走地址策略。
        records = [host]
    else:
        resolve = resolver or _resolve_host
        default_port = 443 if parsed.scheme == "https" else 80
        try:
            records = [str(item) for item in resolve(host, port or default_port)]
        except SearchError:
            raise
        except (OSError, UnicodeError) as exc:
            raise SearchError(f"域名解析失败：{host}") from exc
        if not records:
            raise SearchError(f"域名解析失败：{host}（没有 A/AAAA 记录）")
    if not literal and all(_is_proxy_fake_ip(record) for record in records):
        # **有意偏离（lead 2026-12-08 批准）**：整组解析结果都落在本地代理
        # fake-ip 池 198.18.0.0/15 时放行。理由：本机 FlClash 等代理的 TUN/
        # fake-ip DNS 对外网域名只返回该段占位地址，本地拿不到真实 A/AAAA；
        # 若按私网拒绝，web_fetch 在 fake-ip 环境下 100% 不可用。边界：只对
        # 「域名解析结果」生效，字面量 IP 不享受；答案集混入任何非 fake-ip
        # 私网记录仍整体拒绝；真实抓取由 DeepSeek 服务端重新解析，本例外不
        # 放宽服务端侧校验。
        return url
    for record in records:
        if not _is_public_ip(record):
            raise SearchError(f"web_fetch 拒绝非公网地址：{host} -> {record}")
    return url


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """urllib 重定向 handler 的「不跟随」版本：3xx 原样交给调用方看 Location。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001 - 对齐 stdlib 签名
        return None


def _default_probe(url: str, *, timeout: float = PROBE_TIMEOUT) -> tuple[int, str | None]:
    """不跟随重定向地探测 URL：返回 (HTTP 状态码, Location 或 None)。

    HEAD 优先；站点以 405/501 拒绝 HEAD 时回退 GET + `Range: bytes=0-0`
    （只取 1 字节，不读正文）。网络失败/超时统一翻成 `RedirectProbeError`
    （`SearchError` 子类，表示探测基础设施失败，不是目标危险）。
    """
    opener = urllib.request.build_opener(_NoRedirectHandler)
    headers = {"User-Agent": "VoxDesk/0.9 (web_fetch redirect probe)"}

    def once(method: str, extra_headers: dict) -> tuple[int, str | None]:
        request = urllib.request.Request(url, method=method, headers={**headers, **extra_headers})
        try:
            with opener.open(request, timeout=timeout) as response:
                return response.status, response.headers.get("Location")
        except urllib.error.HTTPError as exc:
            location = exc.headers.get("Location") if exc.headers is not None else None
            return exc.code, location

    try:
        status, location = once("HEAD", {})
        if status in _REDIRECT_METHOD_FALLBACK:
            status, location = once("GET", {"Range": "bytes=0-0"})
        return status, location
    except TimeoutError as exc:
        raise RedirectProbeError(f"重定向预检超时（>{timeout:g} 秒）：{url}") from exc
    except urllib.error.URLError as exc:  # HTTPError 已在 once 内转成返回值
        raise RedirectProbeError(f"重定向预检失败：{exc.reason}") from exc
    except OSError as exc:
        # 兜底其余网络层错误（连接重置、未被包装成 URLError 的 OSError 等）；
        # 同属探测基础设施失败，不能当成「重定向目标危险」。
        raise RedirectProbeError(f"重定向预检失败：{exc}") from exc


def _validate_redirect_chain(
    url: str,
    *,
    resolver=None,
    opener=None,
    max_redirects: int = MAX_REDIRECTS,
    timeout: float = PROBE_TIMEOUT,
) -> str:
    """不跟随重定向地探测 URL 的跳转链，每一跳都重新走 `_validate_fetch_url`。

    opener(url, *, timeout) -> (status, location)，默认 `_default_probe`；
    测试注入 fake opener 做到零真实网络。返回链上最终（非 3xx）URL。

    `DeepSeekSearch.fetch()` 默认接入（`probe_redirects=True`）：探测超时用
    fetch 专用的 `FETCH_PROBE_TIMEOUT`（3s），最多 `MAX_REDIRECTS` 跳。本函数
    对两类失败原样上抛，由 fetch 区分：目标危险 → `SearchError`（拒绝）；探测
    基础设施失败 → `RedirectProbeError`（告警后降级放行，抓取仍在服务端完成）。
    """
    probe = opener or _default_probe
    current = _validate_fetch_url(url, resolver=resolver)
    redirects = 0
    while True:
        status, location = probe(current, timeout=timeout)
        if status not in _REDIRECT_STATUS:
            return current
        if not location:
            raise SearchError(f"重定向响应缺少 Location：{current}")
        redirects += 1
        if redirects > max_redirects:
            raise SearchError(f"重定向次数超过 {max_redirects} 次：{url}")
        current = _validate_fetch_url(urljoin(current, str(location).strip()), resolver=resolver)


def _read_limited(response, limit: int = MAX_RESPONSE_BYTES) -> bytes:
    """读取 HTTP 响应体并强制上限；超限抛 SearchError（S2 第 4 步）。"""
    body = response.read(limit + 1)
    if len(body) > limit:
        raise SearchError(f"响应体超过 {limit} 字节上限")
    return body


class DeepSeekSearch:
    def __init__(
        self,
        api_key: str | None = None,
        timeout: float = 30.0,
        *,
        resolver=None,
        probe_redirects: bool = True,
    ) -> None:
        load_env()
        self.api_key = api_key or get_api_key()
        self.timeout = timeout
        # resolver 仅测试注入（fake DNS）；生产路径为 None → `_resolve_host`。
        self._resolver = resolver
        # 本地重定向预检：默认开启（FETCH_PROBE_TIMEOUT 超时、MAX_REDIRECTS 跳）；
        # 显式 False 可关闭（离线/降级场景），见 `fetch` 与 `_validate_redirect_chain`。
        self.probe_redirects = probe_redirects
        self._cache: OrderedDict[tuple[str, str], tuple[float, dict]] = OrderedDict()

    # ------------------------------------------------------------------ 网络

    def _post(self, path: str, payload: dict) -> dict:
        if not self.api_key:
            raise SearchError("没有 API key，无法联网搜索")
        req = urllib.request.Request(
            f"{BASE_URL}{path}",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:  # noqa: S310 - 固定 https；测试注入本地 BASE_URL
                body = _read_limited(resp)
        except urllib.error.HTTPError as exc:
            detail = exc.read(300).decode("utf-8", "replace")
            raise SearchError(f"搜索 HTTP {exc.code}：{detail}") from exc
        except urllib.error.URLError as exc:
            raise SearchError(f"搜索网络错误：{exc.reason}") from exc
        except TimeoutError as exc:
            raise SearchError(f"搜索超时（超过 {self.timeout:g} 秒）") from exc
        try:
            data = json.loads(body.decode("utf-8"))
        except json.JSONDecodeError as exc:
            raise SearchError("搜索返回的不是 JSON") from exc
        except UnicodeDecodeError as exc:
            raise SearchError("搜索返回的不是 UTF-8 文本") from exc
        if not isinstance(data, dict):
            raise SearchError("搜索返回格式异常")
        return data

    def _cached(self, kind: str, key: str, producer) -> dict:
        now = time.monotonic()
        hit = self._cache.get((kind, key))
        if hit and now - hit[0] < CACHE_TTL:
            self._cache.move_to_end((kind, key))
            return hit[1]
        value = producer()
        self._cache[(kind, key)] = (now, value)
        self._cache.move_to_end((kind, key))
        while len(self._cache) > CACHE_MAX:
            self._cache.popitem(last=False)
        return value

    # ------------------------------------------------------------------ API

    def search(self, query: str, count: int = 5) -> list[dict]:
        query = " ".join(str(query or "").split())
        if not query:
            raise SearchError("搜索词为空")
        query = query[:128]
        count = max(1, min(5, int(count or 5)))

        def run() -> dict:
            return self._post(
                SEARCH_PATH,
                {"query": query, "count": count, "need_content": False},
            )

        data = self._cached("search", f"{count}:{query}", run)
        results = data.get("results") or []
        return [r for r in results if isinstance(r, dict)][:count]

    def fetch(self, url: str) -> dict:
        # S2：scheme/凭据/长度 + 解析后全部 A/AAAA 必须是公网地址；随后默认做
        # 本地重定向链预检（逐跳重新校验 scheme+DNS）。
        # 真正抓取在 DeepSeek 服务端完成；本地校验拦住明显的 SSRF 形状（见模块顶部限制）。
        url = _validate_fetch_url(url, resolver=self._resolver)
        parsed = urlparse(url)

        # 实时时钟页面常被上游缓存。加一个一次性查询参数，抓取仍显示原始 URL。
        from urllib.parse import parse_qsl, urlencode, urlunparse

        query = [(k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=True) if k != "_voxdesk_ts"]
        query.append(("_voxdesk_ts", str(int(time.time() * 1000))))
        request_url = urlunparse(parsed._replace(query=urlencode(query)))
        if self.probe_redirects:
            # 默认接入：本地不跟随重定向探测，逐跳重新校验 scheme + DNS。
            # 两类失败分开处理：探测基础设施失败 → 告警后继续；目标危险 →
            # SearchError 直接上抛，不调用 `_post`。
            try:
                _validate_redirect_chain(
                    request_url,
                    resolver=self._resolver,
                    timeout=FETCH_PROBE_TIMEOUT,
                )
            except RedirectProbeError as exc:
                print(
                    f"[search] 重定向预检失败，跳过本地校验继续抓取：{exc}",
                    flush=True,
                )
        # 不缓存 fetch：实时页面必须每次重新抓取。
        return self._post(FETCH_PATH, {"url": request_url})

    # ------------------------------------------------------------------ 工具

    def execute_tool(self, name: str, arguments: dict) -> tuple[str, list[dict]]:
        """返回 (给模型的工具结果文本, 来源列表)。异常会转换成工具错误文本。"""
        try:
            if name == "web_search":
                query = str(arguments.get("query") or "").strip()
                results = self.search(query, 5)
                if not results:
                    return "搜索没有返回结果。", []
                lines = []
                sources = []
                for i, item in enumerate(results, 1):
                    title = str(item.get("title") or "").strip()
                    url = str(item.get("url") or "").strip()
                    summary = str(item.get("summary") or item.get("snippet") or "").strip()
                    date = str(item.get("date") or "").strip()
                    lines.append(
                        f"[{i}] 标题：{title}\n日期：{date or '未知'}\n摘要：{summary[:600]}\nURL：{url}"
                    )
                    if url:
                        sources.append(
                            {
                                "title": title or url,
                                "url": url,
                                "snippet": summary[:240],
                                "date": date,
                            }
                        )
                return "\n\n".join(lines), sources

            if name == "web_fetch":
                url = str(arguments.get("url") or "").strip()
                page = self.fetch(url)
                title = str(page.get("title") or "").strip()
                content = str(page.get("content") or "").strip()
                if not content:
                    return f"页面没有可读正文：{url}", [{"title": title or url, "url": url, "snippet": ""}]
                return (
                    f"页面标题：{title or '(无标题)'}\nURL：{url}\n\n{content[:MAX_CONTENT]}",
                    [{"title": title or url, "url": url, "snippet": content[:240]}],
                )

            return f"未知工具：{name}", []
        except SearchError as exc:
            return f"工具调用失败：{exc}", []
        except Exception as exc:  # noqa: BLE001 - 工具错误应回填给模型而不是打断整轮
            return f"工具调用异常：{type(exc).__name__}: {exc}", []


def dedupe_sources(sources: list[dict]) -> list[dict]:
    seen: set[str] = set()
    out: list[dict] = []
    for item in sources:
        url = str(item.get("url") or "").strip()
        if not url or url in seen:
            continue
        seen.add(url)
        out.append(item)
    return out
