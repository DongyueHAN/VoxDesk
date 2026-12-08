"""受控演示的部署边界：口令会话、限流/额度/审计的挂载点。

本模块是 **D 线唯一新增模块**（stdlib only，不 import 仓内其他模块）：

- 配置：`data/deploy.json`。文件**不存在** = 演示模式关闭（行为与 v3.3.1
  完全一致）；文件存在但坏 / `password` 缺失或空 = `DeployConfigError`，
  启动期 fail-fast（不允许"配置写错就静默不鉴权"）。
- 会话：`POST /api/deploy/login` 换 HttpOnly Cookie，内存表 + TTL（默认
  12 小时），重启清零；口令与 token 都用 `hmac.compare_digest` 比较。
- 门：`check_request(info)` 按 **限流（D3）→ 鉴权（D1）** 顺序调用钩子，返回
  统一 `Denial` 或 None。**额度不在门链里**（D2 设计修正）：门在解析 body 之前
  运行，看不到 `byok_key`，无法区分免费池与 BYOK；`server._chat_post` 在解析
  body 之后调用公开方法 `quota_denial(byok=...)`。
- 状态：`status(ip=...)` 由 `_quota_status()`（D2）、`_rate_status()`（D3）、
  `_audit_status()`（D3）拼装；D2 填额度四键，D3 填限流窗口与审计开关/路径。
- 限流（D3）：`_check_rate()` 单 IP 固定窗口（默认 60 次/60 秒，窗口按
  `self._now()` 对齐），超限 429 + `Retry-After`；login 路由同样受限。
- 审计（D3）：`AuditWriter` 写 JSONL，字段白名单是 `AUDIT_FIELDS`（7 个，多一个
  都不行），超 `audit_max_bytes` 滚动 `<path>.1`；`write_audit()` 由 server 在
  响应前调用，写失败只打印一行警告、**绝不影响请求**。相对 `audit_log` 需要
  `audit_root` 才能解析（server 传 `paths.ROOT`），否则审计停写以免落进 cwd。
- 计量：`record_usage(usage, byok=...)` 由 server 在**成功的** `/api/chat` 后
  调用，按归一化 token 累计免费池（BYOK 与演示模式关闭都不计）。

D3 只改限流钩子与审计写入；额度（D2）是公开方法 `quota_denial()` /
`record_usage()`，由 server 在解析 body 后调用。门形状
（`check_request(RequestInfo)`）保持不变，减少合并冲突。
"""

from __future__ import annotations

import hmac
import json
import math
import os
import secrets
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

#: `docs/spec/deployment-demo.md`「默认值」的数值（spec 未定项，lead 已取定；实现不另行发挥）。
DEFAULT_DAILY_TOKEN_BUDGET = 200_000
DEFAULT_RATE_LIMIT_PER_MINUTE = 60
DEFAULT_SESSION_TTL_HOURS = 12
DEFAULT_AUDIT_LOG = "data/audit.jsonl"
DEFAULT_AUDIT_MAX_BYTES = 5_242_880
DEFAULT_COOKIE_NAME = "voxdesk_deploy"

#: 唯一免鉴权的 `/api/*` 路由（`docs/spec/deployment-demo.md`「方案」鉴权条；server 的鉴权门也按它豁免）。
LOGIN_PATH = "/api/deploy/login"

#: v1 只接受 DeepSeek 作 BYOK（条款允许中转；见 `docs/spec/deployment-demo.md`「方案」BYOK 条，D2 消费）。
BYOK_TEMPLATES = frozenset({"deepseek"})

SHANGHAI_TZ = timezone(timedelta(hours=8))

#: 限流窗口长度（spec：单 IP 固定窗口 60 请求/分钟）；窗口起点按 epoch 对齐。
RATE_WINDOW_SECONDS = 60

#: 审计行字段白名单（`docs/spec/deployment-demo.md`「方案」审计条）：**多一个字段都不能写**，顺序即 JSONL 键顺序。
AUDIT_FIELDS = ("ts", "ip", "template", "model", "usage", "byok", "duration_ms")


class DeployConfigError(Exception):
    """部署配置存在但不可用（启动期 fail-fast，不允许静默关闭鉴权）。"""


@dataclass(frozen=True)
class DeployConfig:
    """`data/deploy.json` 的解析结果；缺省值即 `docs/spec/deployment-demo.md`「默认值」的数值。"""

    password: str
    daily_token_budget: int = DEFAULT_DAILY_TOKEN_BUDGET
    rate_limit_per_minute: int = DEFAULT_RATE_LIMIT_PER_MINUTE
    session_ttl_hours: float = DEFAULT_SESSION_TTL_HOURS
    audit_log: str = DEFAULT_AUDIT_LOG
    audit_max_bytes: int = DEFAULT_AUDIT_MAX_BYTES
    cookie_name: str = DEFAULT_COOKIE_NAME


def _require_int(payload: dict, key: str, default: int, path: Path) -> int:
    value = payload.get(key)
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise DeployConfigError(f"部署配置字段 {key} 必须是非负整数（{path}）")
    return value


def _require_number(payload: dict, key: str, default: float, path: Path) -> float:
    value = payload.get(key)
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        raise DeployConfigError(f"部署配置字段 {key} 必须是正数（{path}）")
    return value


def _require_text(payload: dict, key: str, default: str, path: Path) -> str:
    value = payload.get(key)
    if value is None:
        return default
    if not isinstance(value, str) or not value.strip():
        raise DeployConfigError(f"部署配置字段 {key} 必须是非空字符串（{path}）")
    return value


def load_deploy_config(path: str | Path) -> DeployConfig | None:
    """读取部署配置：不存在 → None（演示模式关闭）；存在但坏 → 抛错。

    读取用 ``utf-8-sig``：Windows 记事本另存的 BOM 不应让 JSON 解析失败。
    错误文案只带文件路径与字段名，**绝不带文件内容**（可能含口令）。
    """
    target = Path(path)
    try:
        text = target.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise DeployConfigError(f"部署配置不可读（{target}）：{exc}") from exc
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise DeployConfigError(
            f"部署配置不是合法 JSON（{target}）：第 {exc.lineno} 行第 {exc.colno} 列"
        ) from exc
    if not isinstance(payload, dict):
        raise DeployConfigError(f"部署配置必须是 JSON 对象（{target}）")
    password = payload.get("password")
    if not isinstance(password, str) or not password.strip():
        raise DeployConfigError(f"部署配置缺少非空字符串 password（{target}）")
    return DeployConfig(
        password=password,
        daily_token_budget=_require_int(
            payload, "daily_token_budget", DEFAULT_DAILY_TOKEN_BUDGET, target
        ),
        rate_limit_per_minute=_require_int(
            payload, "rate_limit_per_minute", DEFAULT_RATE_LIMIT_PER_MINUTE, target
        ),
        session_ttl_hours=_require_number(
            payload, "session_ttl_hours", DEFAULT_SESSION_TTL_HOURS, target
        ),
        audit_log=_require_text(payload, "audit_log", DEFAULT_AUDIT_LOG, target),
        audit_max_bytes=_require_int(
            payload, "audit_max_bytes", DEFAULT_AUDIT_MAX_BYTES, target
        ),
        cookie_name=_require_text(payload, "cookie_name", DEFAULT_COOKIE_NAME, target),
    )


def iso8601(timestamp: float) -> str:
    """epoch 秒 → `2026-12-09T00:00:00+08:00`（契约时区 Asia/Shanghai）。"""
    return datetime.fromtimestamp(timestamp, SHANGHAI_TZ).isoformat(timespec="seconds")


def _day_key(timestamp: float) -> str:
    """epoch 秒 → Asia/Shanghai 的 `YYYY-MM-DD`（额度日界的键）。"""
    return datetime.fromtimestamp(timestamp, SHANGHAI_TZ).strftime("%Y-%m-%d")


def _next_reset_at(timestamp: float) -> float:
    """epoch 秒 → **下一个** Asia/Shanghai 00:00 的 epoch 秒。"""
    local = datetime.fromtimestamp(timestamp, SHANGHAI_TZ)
    midnight = datetime(local.year, local.month, local.day, tzinfo=SHANGHAI_TZ)
    return (midnight + timedelta(days=1)).timestamp()


def _rate_window_start(timestamp: float) -> float:
    """epoch 秒 → 所属固定窗口的起点（60 秒对齐，`docs/spec/deployment-demo.md`「方案」的限流窗口）。"""
    return math.floor(timestamp / RATE_WINDOW_SECONDS) * RATE_WINDOW_SECONDS


def _rate_retry_after(now: float, window_start: float) -> int:
    """窗口剩余秒数向上取整，至少 1（`Retry-After` 与 body 的 `retry_after`）。"""
    return max(1, math.ceil(window_start + RATE_WINDOW_SECONDS - now))


def _as_non_negative_int(value: object) -> int | None:
    """值 → 非负 int；坏值返回 None（bool 不算数字，与 `usage.py` 同口径）。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, float) and value.is_integer() and value >= 0:
        return int(value)
    return None


def usage_tokens(usage: object) -> int:
    """归一化 usage → 本次应计的 token 数；坏值/缺失按 0（不抛）。

    `total_tokens` 有效时优先；否则 `prompt_tokens + completion_tokens`（各段
    缺失/坏值按 0）。与 `docs/spec/deployment-demo.md`「方案」免费额度条的 token 口径一致：都没有 → 不扣。
    """
    if not isinstance(usage, dict):
        return 0
    total = _as_non_negative_int(usage.get("total_tokens"))
    if total is not None:
        return total
    prompt = _as_non_negative_int(usage.get("prompt_tokens")) or 0
    completion = _as_non_negative_int(usage.get("completion_tokens")) or 0
    return prompt + completion


@dataclass(frozen=True)
class RequestInfo:
    """一次 `/api/*` 请求**进入门时**可见的事实（D3 按需扩展）。

    刻意**不含** `byok`：门在解析 body 之前运行，拿不到 `byok_key`；额度检查
    由 `DeployState.quota_denial()` 在 `server._chat_post` 解析 body 后调用，
    由调用方传 `byok`。
    """

    ip: str = ""
    path: str = ""
    cookie_token: str | None = None


@dataclass(frozen=True)
class Denial:
    """门的统一拒绝形状：状态码 + 既有 `{error, type}` body + 额外响应头。"""

    status: int
    payload: dict
    headers: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Session:
    """一次成功登录的会话（`expires_at` 是 epoch 秒，格式化用 `iso8601`）。"""

    token: str
    expires_at: float


class AuditWriter:
    """JSONL 审计写入器：一行一 JSON、滚动 `<path>.1`（只留一份备份）。

    - 追加写、`encoding="utf-8"`、`ensure_ascii=False`（不转义中文）；
    - 写前若 `当前字节数 + 本行字节数 > max_bytes` 且文件非空，先把现有
      文件 `os.replace` 成 `<path>.1`（覆盖旧备份）再新建；
    - 父目录自动创建；线程锁串行化并发写；
    - 写入失败**向上抛**，由 `DeployState.write_audit` 吞掉并打印一行警告：
      审计是旁路，绝不拖垮请求。测试用临时目录，生产由 server 传仓根。
    """

    def __init__(self, path: Path, max_bytes: int) -> None:
        self.path = Path(path)
        self.max_bytes = max(0, int(max_bytes))
        self._lock = threading.Lock()

    def write(self, payload: dict) -> None:
        line = json.dumps(payload, ensure_ascii=False) + "\n"
        line_bytes = len(line.encode("utf-8"))
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            try:
                current_bytes = self.path.stat().st_size
            except FileNotFoundError:
                current_bytes = 0
            if current_bytes > 0 and current_bytes + line_bytes > self.max_bytes:
                backup = self.path.with_name(self.path.name + ".1")
                os.replace(self.path, backup)
            with self.path.open("a", encoding="utf-8", newline="\n") as handle:
                handle.write(line)


class DeployState:
    """部署边界的单进程内存状态（会话表、TTL、时区/时钟可注入）。

    `config is None` 表示演示模式关闭（`DeployState.disabled()`）：所有检查
    放行、状态报 `enabled=false`。`now` 可注入（测试用假时钟），TTL 与
    `expires_at` 都由它推导，模块里不散落 `time.time()`。
    """

    def __init__(
        self,
        config: DeployConfig | None = None,
        *,
        now: Callable[[], float] = time.time,
        active_template: Callable[[], object] | None = None,
        audit_root: Path | None = None,
    ) -> None:
        self._config = config
        self._now = now
        self._active_template = active_template
        self._sessions: dict[str, float] = {}
        self._lock = threading.Lock()
        # 审计（D3）：相对 `audit_log` 按注入的仓根解析；未注入根时不落盘
        # （避免相对路径随进程 cwd 漂移到仓库外，server 组装必传 paths.ROOT）。
        self._audit_root = Path(audit_root) if audit_root is not None else None
        self._audit = self._make_audit_writer(config)
        # 限流（D3）：单 IP 固定窗口，ip -> (窗口起点, 窗口内请求数)。
        self._rate: dict[str, tuple[float, int]] = {}
        # 额度（D2）：免费池按 Asia/Shanghai 日界懒清零；单进程内存、重启清零。
        self._used_tokens = 0
        self._usage_day: str | None = None
        # 按日计数（US4）：与额度同一 day key、同一把锁、同一时钟，跨日清零。
        self._rate_limited_count = 0
        self._byok_requests_count = 0

    @classmethod
    def disabled(
        cls,
        *,
        now: Callable[[], float] = time.time,
        active_template: Callable[[], object] | None = None,
    ) -> DeployState:
        """演示模式关闭：不鉴权、不限流、不限额（本地单用户现状）。"""
        return cls(None, now=now, active_template=active_template)

    # ------------------------------------------------------------ 基本信息
    @property
    def enabled(self) -> bool:
        return self._config is not None

    @property
    def config(self) -> DeployConfig | None:
        return self._config

    @property
    def cookie_name(self) -> str:
        return self._config.cookie_name if self._config is not None else DEFAULT_COOKIE_NAME

    @property
    def session_ttl_seconds(self) -> float:
        if self._config is None:
            return 0.0
        return float(self._config.session_ttl_hours) * 3600.0

    # -------------------------------------------------------------- 会话
    def login(self, password: object) -> Session | None:
        """口令正确 → 新会话；错误/缺失 → None（演示模式关闭时无从校验）。

        口令按 UTF-8 编码后 `hmac.compare_digest` 比较：中文口令是合法配置，
        不能走只支持 ASCII 的 str 比较。
        """
        config = self._config
        if config is None or not isinstance(password, str):
            return None
        if not hmac.compare_digest(
            password.encode("utf-8"), config.password.encode("utf-8")
        ):
            return None
        now = self._now()
        session = Session(token=secrets.token_urlsafe(32), expires_at=now + self.session_ttl_seconds)
        with self._lock:
            self._purge_locked(now)
            self._sessions[session.token] = session.expires_at
        return session

    def authenticate(self, cookie_token: object) -> bool:
        """Cookie token 是否对应未过期会话；演示模式关闭时恒放行。"""
        if self._config is None:
            return True
        if not isinstance(cookie_token, str) or not cookie_token:
            return False
        now = self._now()
        with self._lock:
            self._purge_locked(now)
            return any(
                hmac.compare_digest(cookie_token.encode("utf-8"), token.encode("utf-8"))
                for token in self._sessions
            )

    def logout(self, cookie_token: object) -> None:
        """注销会话；未知/伪造 token 静默忽略（登出是幂等的）。"""
        if not isinstance(cookie_token, str) or not cookie_token:
            return
        with self._lock:
            self._sessions.pop(cookie_token, None)

    def _purge_locked(self, now: float) -> None:
        """调用方必须持锁：清掉 `expires_at <= now` 的会话。"""
        expired = [token for token, expires_at in self._sessions.items() if expires_at <= now]
        for token in expired:
            del self._sessions[token]

    # ---------------------------------------------------------------- 门
    def check_request(self, info: RequestInfo) -> Denial | None:
        """依次跑限流（D3）→ 鉴权（D1），首个拒绝即短路。

        **额度（D2）刻意不在本链里**：门在解析 HTTP body 之前运行，看不到
        `byok_key`，无法判断 BYOK；额度检查由 `server._chat_post` 解析 body 后
        调用 `quota_denial(byok=...)`。门只做与 body 无关的检查。
        """
        if self._config is None:
            return None
        for check in (self._check_rate, self._check_auth):
            denial = check(info)
            if denial is not None:
                return denial
        return None

    def _check_rate(self, info: RequestInfo) -> Denial | None:
        """D3：单 IP 固定窗口限流；超限 → 429 + `Retry-After`（`docs/spec/deployment-demo.md`「方案」限流条）。

        窗口起点按 `self._now()` 对齐到 60 秒边界，窗口过去自动恢复。IP 只取
        `info.ip`（server 传 `client_address[0]`，**不信任** `X-Forwarded-For`）。
        login 路由同样受限：免鉴权只在 `_check_auth` 里，本钩子先跑。
        """
        config = self._config
        if config is None or not info.path.startswith("/api/"):
            return None
        now = self._now()
        window_start = _rate_window_start(now)
        with self._lock:
            self._roll_day_locked(now)
            stale = [ip for ip, (start, _) in self._rate.items() if start < window_start]
            for ip in stale:
                del self._rate[ip]
            start, count = self._rate.get(info.ip, (window_start, 0))
            if start != window_start:
                start, count = window_start, 0
            count += 1
            self._rate[info.ip] = (start, count)
            if count > config.rate_limit_per_minute:
                self._rate_limited_count += 1
        if count <= config.rate_limit_per_minute:
            return None
        retry_after = _rate_retry_after(now, window_start)
        return Denial(
            status=429,
            payload={
                "error": "请求过于频繁，请稍后再试",
                "type": "DeployRateLimited",
                "retry_after": retry_after,
            },
            headers={"Retry-After": str(retry_after)},
        )

    def _check_auth(self, info: RequestInfo) -> Denial | None:
        """D1：除 `POST /api/deploy/login` 外的 `/api/*` 需要有效会话 Cookie。"""
        if not info.path.startswith("/api/") or info.path == LOGIN_PATH:
            return None
        if self.authenticate(info.cookie_token):
            return None
        return Denial(
            status=401,
            payload={"error": "需要演示口令登录", "type": "DeployAuthRequired"},
        )

    # ---------------------------------------------------------------- 额度
    def quota_denial(self, byok: bool = False) -> Denial | None:
        """免费池耗尽 → 402；BYOK 与演示模式关闭恒放行（`docs/spec/deployment-demo.md`「方案」免费额度条）。

        由 `server._chat_post` 在**解析 body 之后**调用（门里看不到 byok_key）。
        只读检查，不改用量；`used >= budget` 即拒绝（预算 0 立即拒绝）。
        """
        config = self._config
        if config is None or byok:
            return None
        now = self._now()
        with self._lock:
            self._roll_day_locked(now)
            used = self._used_tokens
        if used < config.daily_token_budget:
            return None
        return Denial(
            status=402,
            payload={
                "error": "今日免费额度已用完，请填写自己的 API key 继续",
                "type": "DeployQuotaExceeded",
                "budget_tokens": config.daily_token_budget,
                "used_tokens": used,
                "resets_at": iso8601(_next_reset_at(now)),
            },
        )

    def _roll_day_locked(self, now: float) -> None:
        """调用方必须持锁：跨过 Asia/Shanghai 日界时清零当日用量与两项计数。"""
        day = _day_key(now)
        if day != self._usage_day:
            self._usage_day = day
            self._used_tokens = 0
            self._rate_limited_count = 0
            self._byok_requests_count = 0

    # -------------------------------------------------------------- 状态
    def status(self, ip: str | None = None) -> dict:
        """`GET /api/deploy/status` 的 body（契约为 F1 的只读数据面）。

        `ip` 是调用方（server）传的 `client_address[0]`，只用于读取该 IP 的
        限流窗口剩余次数；未传时按"窗口未开始"报整窗上限，不记录计数。
        """
        if self._config is None:
            return {
                "enabled": False,
                "used_tokens": None,
                "budget_tokens": None,
                "remaining_tokens": None,
                "resets_at": None,
                "rate_limited_count": None,
                "byok_requests_count": None,
                "rate_limit": self._rate_status(ip),
                "byok_templates": self._byok_templates(),
                "audit": self._audit_status(),
            }
        return {
            "enabled": True,
            **self._quota_status(),
            "rate_limit": self._rate_status(ip),
            "byok_templates": self._byok_templates(),
            "audit": self._audit_status(),
        }

    def _quota_status(self) -> dict:
        """D2/D3：已用量、预算、剩余、下一日界与两项按日计数。

        计数与免费池共用同一个 day key、同一把锁、同一个注入时钟：`remaining_tokens`
        下限 0；`rate_limited_count` / `byok_requests_count` 是今日累计（US4）。
        """
        config = self._config
        if config is None:
            return {
                "used_tokens": None,
                "budget_tokens": None,
                "remaining_tokens": None,
                "resets_at": None,
                "rate_limited_count": None,
                "byok_requests_count": None,
            }
        now = self._now()
        with self._lock:
            self._roll_day_locked(now)
            used = self._used_tokens
            rate_limited_count = self._rate_limited_count
            byok_requests_count = self._byok_requests_count
        return {
            "used_tokens": used,
            "budget_tokens": config.daily_token_budget,
            "remaining_tokens": max(0, config.daily_token_budget - used),
            "resets_at": iso8601(_next_reset_at(now)),
            "rate_limited_count": rate_limited_count,
            "byok_requests_count": byok_requests_count,
        }

    def _rate_status(self, ip: str | None = None) -> dict | None:
        """D3：该 IP 当前窗口的 `{limit, window_seconds, remaining, retry_after}`。

        演示模式关闭 → None（`docs/spec/deployment-demo.md`「方案」的 null 形状）。`remaining` 是窗口内还剩
        多少次可放行（下限 0）；`retry_after` 只在已超限时为正（窗口剩余秒数
        向上取整、至少 1），否则 0。未指定 IP 不读取也不创建计数。
        """
        config = self._config
        if config is None:
            return None
        now = self._now()
        window_start = _rate_window_start(now)
        with self._lock:
            count = 0
            if ip is not None:
                start, count = self._rate.get(ip, (window_start, 0))
                if start != window_start:
                    count = 0
        limit = config.rate_limit_per_minute
        return {
            "limit": limit,
            "window_seconds": RATE_WINDOW_SECONDS,
            "remaining": max(0, limit - count),
            "retry_after": (
                _rate_retry_after(now, window_start) if count > limit else 0
            ),
        }

    def _audit_status(self) -> dict:
        """D3：审计开关/路径（形状稳定：关闭时 `{"enabled": False, "path": None}`）。

        开关以 writer 是否可用为准：演示模式关闭、或相对路径没有解析根时不写，
        避免把审计落到进程 cwd 的任意位置。路径按配置原样字符串化（相对/绝对
        都如实呈现），F1 只做展示。
        """
        config = self._config
        if config is None or self._audit is None:
            return {"enabled": False, "path": None}
        return {"enabled": True, "path": str(Path(config.audit_log))}

    def _byok_templates(self) -> list[str]:
        """当前服务真的会接受 BYOK 的模板名（v1 只认 DeepSeek）。"""
        name = self.active_template_name()
        return [name] if name in BYOK_TEMPLATES else []

    def supports_byok(self) -> bool:
        """活动 LLM 模板是否在 `BYOK_TEMPLATES` 里（v1 仅 deepseek）。

        `server._chat_post` 用它把「带 key 但模板不支持」变成 400
        `DeployBYOKUnsupported`；模板配置坏/未注入一律 False（不 500）。
        """
        return self.active_template_name() in BYOK_TEMPLATES

    def active_template_name(self) -> str | None:
        """活动 LLM 模板名（审计与 BYOK 口径共用）；未注入/读取失败 → None。

        模板对象取 `.name`（也接受直接返回的字符串）；任何模板配置异常都收敛
        成 None，状态面不因模板配置坏而 500。
        """
        if self._active_template is None:
            return None
        try:
            template = self._active_template()
        except Exception:  # noqa: BLE001 - 状态面不因模板配置坏而 500
            return None
        name = getattr(template, "name", template)
        return name if isinstance(name, str) else None

    # -------------------------------------------------------------- 计量
    def note_byok_request(self) -> None:
        """US4：通过额度检查的 BYOK 聊天请求计数 +1（今日，演示关闭 no-op）。

        由 `server._chat_post` 在解析 `byok_key` 并通过额度检查之后调用——BYOK
        不扣免费池，但仍计入今日 BYOK 使用次数。与免费池共用同一 day key、
        同一把锁、同一个注入时钟，跨日随 `_roll_day_locked` 清零。
        """
        if self._config is None:
            return
        now = self._now()
        with self._lock:
            self._roll_day_locked(now)
            self._byok_requests_count += 1

    def record_usage(self, usage: dict | None, *, byok: bool) -> None:
        """成功 `/api/chat` 的归一化 usage 计入免费池；BYOK/禁用不计。

        token 数按 `docs/spec/deployment-demo.md`「方案」免费额度条：`total_tokens`，缺失则 `prompt_tokens +
        completion_tokens`；缺失/坏值按 0（bool 不算数字），坏 usage 不抛。
        跨日先懒清零；线程安全（复用会话锁）。
        """
        if self._config is None or byok:
            return
        tokens = usage_tokens(usage)
        if tokens <= 0:
            return
        now = self._now()
        with self._lock:
            self._roll_day_locked(now)
            self._used_tokens += tokens

    # -------------------------------------------------------------- 审计
    def _make_audit_writer(self, config: DeployConfig | None) -> AuditWriter | None:
        """按配置解析审计路径：绝对路径直接可用，相对路径必须有解析根。"""
        if config is None:
            return None
        path = Path(config.audit_log)
        if not path.is_absolute():
            if self._audit_root is None:
                return None
            path = self._audit_root / path
        return AuditWriter(path, config.audit_max_bytes)

    def write_audit(self, entry: dict) -> None:
        """写一行审计：只保留 `docs/spec/deployment-demo.md`「方案」审计条的 7 个字段（顺序固定），演示关闭 no-op。

        调用方给的其他键（正文/key/path/query/Cookie/错误文案/状态码）一律丢弃；
        `ts` 一律由注入时钟生成。写失败只打印一行类型警告，**绝不影响请求**。
        """
        if self._config is None or self._audit is None:
            return
        try:
            self._audit.write(self._audit_entry(entry))
        except Exception as exc:  # noqa: BLE001 - 审计是旁路，失败不拖垮请求
            print(f"[deploy] 审计写入失败（已忽略）：{type(exc).__name__}", flush=True)

    def _audit_entry(self, entry: dict) -> dict:
        """把调用方的 dict 裁剪/归一成白名单行（字段顺序 = `AUDIT_FIELDS`）。"""
        duration = entry.get("duration_ms")
        if isinstance(duration, bool) or not isinstance(duration, (int, float)):
            duration_ms = 0.0
        else:
            duration_ms = max(0.0, round(float(duration), 1))
        template = entry.get("template")
        model = entry.get("model")
        usage = entry.get("usage")
        ip_address = entry.get("ip")
        byok = entry.get("byok")
        values = {
            "ts": iso8601(self._now()),
            "ip": ip_address if isinstance(ip_address, str) else "",
            "template": template if isinstance(template, str) and template else None,
            "model": model if isinstance(model, str) and model else None,
            "usage": dict(usage) if isinstance(usage, dict) else None,
            "byok": byok if isinstance(byok, bool) else False,
            "duration_ms": float(duration_ms),
        }
        return {field: values[field] for field in AUDIT_FIELDS}
