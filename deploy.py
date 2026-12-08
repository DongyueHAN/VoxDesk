"""受控演示的部署边界：口令会话、限流/额度/审计的挂载点。

本模块是 **D 线唯一新增模块**（stdlib only，不 import 仓内其他模块）：

- 配置：`data/deploy.json`。文件**不存在** = 演示模式关闭（行为与 v3.3.1
  完全一致）；文件存在但坏 / `password` 缺失或空 = `DeployConfigError`，
  启动期 fail-fast（不允许"配置写错就静默不鉴权"）。
- 会话：`POST /api/deploy/login` 换 HttpOnly Cookie，内存表 + TTL（默认
  12 小时），重启清零；口令与 token 都用 `hmac.compare_digest` 比较。
- 门：`check_request(info)` 按 **限流（D3）→ 鉴权（D1）→ 额度（D2）** 顺序
  调用三个钩子，返回统一 `Denial` 或 None。D1 只实现鉴权；`_check_rate` /
  `_check_quota` 是留给 D2/D3 的空钩子。
- 状态：`status()` 由 `_quota_status()`（D2）、`_rate_status()`（D3）、
  `_audit_status()`（D3）拼装；D1 填契约 §3 的 null/disabled 形状。
- 计量：`record_usage(usage, byok=...)` 在 D1 是空实现，D2 填。

D2/D3 只改各自钩子/状态函数体，不动本模块的会话与门形状，减少合并冲突。
"""

from __future__ import annotations

import hmac
import json
import secrets
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

#: contracts.md §2 的默认值（spec 未定项，lead 已取定；实现不另行发挥）。
DEFAULT_DAILY_TOKEN_BUDGET = 200_000
DEFAULT_RATE_LIMIT_PER_MINUTE = 60
DEFAULT_SESSION_TTL_HOURS = 12
DEFAULT_AUDIT_LOG = "data/audit.jsonl"
DEFAULT_AUDIT_MAX_BYTES = 5_242_880
DEFAULT_COOKIE_NAME = "voxdesk_deploy"

#: 唯一免鉴权的 `/api/*` 路由（契约 §3；server 的鉴权门也按它豁免）。
LOGIN_PATH = "/api/deploy/login"

#: v1 只接受 DeepSeek 作 BYOK（条款允许中转；见 spec「BYOK」节，D2 消费）。
BYOK_TEMPLATES = frozenset({"deepseek"})

SHANGHAI_TZ = timezone(timedelta(hours=8))


class DeployConfigError(Exception):
    """部署配置存在但不可用（启动期 fail-fast，不允许静默关闭鉴权）。"""


@dataclass(frozen=True)
class DeployConfig:
    """`data/deploy.json` 的解析结果；缺省值即 contracts.md §2 的数值。"""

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


@dataclass(frozen=True)
class RequestInfo:
    """一次 `/api/*` 请求进入门时可见的事实（D2/D3 按需扩展）。"""

    ip: str = ""
    method: str = ""
    path: str = ""
    cookie_token: str | None = None
    byok: bool = False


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
    ) -> None:
        self._config = config
        self._now = now
        self._active_template = active_template
        self._sessions: dict[str, float] = {}
        self._lock = threading.Lock()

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
        """依次跑限流（D3）→ 鉴权（D1）→ 额度（D2），首个拒绝即短路。"""
        if self._config is None:
            return None
        for check in (self._check_rate, self._check_auth, self._check_quota):
            denial = check(info)
            if denial is not None:
                return denial
        return None

    def _check_rate(self, info: RequestInfo) -> Denial | None:  # noqa: ARG002 - D3 扩展缝
        """D3 扩展缝：单 IP 固定窗口限流（超限 → 429 + `Retry-After`）。恒放行。"""
        return None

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

    def _check_quota(self, info: RequestInfo) -> Denial | None:  # noqa: ARG002 - D2 扩展缝
        """D2 扩展缝：免费额度耗尽 → 402（BYOK 请求不查额度、不扣池）。恒放行。"""
        return None

    # -------------------------------------------------------------- 状态
    def status(self) -> dict:
        """`GET /api/deploy/status` 的 body（契约为 F1 的只读数据面）。"""
        if self._config is None:
            return {
                "enabled": False,
                "used_tokens": None,
                "budget_tokens": None,
                "remaining_tokens": None,
                "resets_at": None,
                "rate_limit": None,
                "byok_templates": self._byok_templates(),
                "audit": self._audit_status(),
            }
        return {
            "enabled": True,
            **self._quota_status(),
            "rate_limit": self._rate_status(),
            "byok_templates": self._byok_templates(),
            "audit": self._audit_status(),
        }

    def _quota_status(self) -> dict:
        """D2 扩展缝：已用/预算/剩余/日界。D1 返回契约 §3 的 null 形状。"""
        return {
            "used_tokens": None,
            "budget_tokens": None,
            "remaining_tokens": None,
            "resets_at": None,
        }

    def _rate_status(self) -> dict | None:
        """D3 扩展缝：限流窗口剩余次数。D1 无计数，返回 null。"""
        return None

    def _audit_status(self) -> dict:
        """D3 扩展缝：审计开关/路径。D1 未实现审计，报 disabled 形状。"""
        return {"enabled": False}

    def _byok_templates(self) -> list[str]:
        """当前服务真的会接受 BYOK 的模板名（D1 按活动 LLM 模板只认 DeepSeek）。"""
        if self._active_template is None:
            return []
        try:
            template = self._active_template()
        except Exception:  # noqa: BLE001 - 状态面不因模板配置坏而 500
            return []
        name = getattr(template, "name", template)
        return [name] if isinstance(name, str) and name in BYOK_TEMPLATES else []

    # -------------------------------------------------------------- 计量
    def record_usage(self, usage: dict | None, *, byok: bool) -> None:  # noqa: ARG002 - D2 扩展缝
        """D2 扩展缝：成功 `/api/chat` 的 usage 计入免费池（BYOK 不计）。空实现。"""
        return None
