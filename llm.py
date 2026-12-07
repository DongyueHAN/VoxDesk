"""LLM 单轮 transport（OpenAI 兼容族 + Claude）与模板化 key 解析。

C1（五厂商模板，`docs/spec/llm-providers.md`）起「厂商」是数据：
`llm_templates.TEMPLATES` 登记协议族 / 端点 / key 环境变量 / 默认模型 /
缓存命中原始字段；`build_transport()` 按当前选择构造单轮 transport。
OpenAI 兼容族（openai / qwen / deepseek / glm）共用本模块 `OpenAIChat`；
claude 走 `llm_claude.ClaudeChat`（Anthropic 协议差异独立适配）。

≤3 轮工具循环**唯一实现**在 `providers.run_tool_loop`（ADR-0012，写一次、
模型无关），本模块只做单轮 transport；错误族 `DeepSeekError` 由
`providers.DeepSeekLLM` 翻译成 `LLMError`，server 502 映射不变。

公开名兼容（旧调用方/测试依赖）：`ChatReply` / `DeepSeekError` /
`get_api_key` / `load_env` / `DeepSeekChat`。`DeepSeekChat` 是
`OpenAIChat(deepseek 模板)` 的兼容子类，请求 payload（含 `thinking: disabled`
与键序）与错误文案**逐字不变**，作为回归基线。

配置优先级：
    1) 构造参数
    2) 环境变量（模板选择 `VOXDESK_LLM_TEMPLATE`；deepseek 模板的
       `DEEPSEEK_MODEL` / `DEEPSEEK_BASE_URL` 旧覆盖）
    3) 本目录 .env
    4) D:\\VoxDesk\\demo\\.env（只读兜底）
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

import llm_templates
from paths import ENV_FILES

DEEPSEEK_TEMPLATE = llm_templates.BY_NAME["deepseek"]
"""DeepSeek 兼容类/旧常量的单一数据源（默认模型、端点、key 环境变量）。"""

# 旧公开常量保留（`DeepSeekChat` / search / 既有测试依赖），值来自模板表。
DEFAULT_BASE_URL = DEEPSEEK_TEMPLATE.default_base_url
DEFAULT_MODEL = DEEPSEEK_TEMPLATE.default_model
KEY_ENV = DEEPSEEK_TEMPLATE.key_env
MODEL_ENV = "DEEPSEEK_MODEL"
BASE_URL_ENV = "DEEPSEEK_BASE_URL"


class DeepSeekError(RuntimeError):
    pass


@dataclass
class ChatReply:
    text: str
    tool_calls: list[dict] = field(default_factory=list)
    first_token_ms: float | None = None
    total_ms: float = 0.0
    model: str = DEFAULT_MODEL
    usage: dict | None = None


def load_env() -> None:
    """读取 .env（已有环境变量不覆盖）。不打印任何密钥。"""
    for path in ENV_FILES:
        try:
            text = Path(path).read_text(encoding="utf-8")
        except OSError:
            continue
        for raw in text.splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = value


# ---------------------------------------------------------------------- 模板解析


def resolve_template(
    template: llm_templates.Template | str | None = None,
) -> llm_templates.Template:
    """Template 对象 → 本身；名字/None → 注册表（None 读当前选择配置）。

    未知模板名抛 `DeepSeekError`（配置错误，人类可读；不静默兜底）。
    """
    if isinstance(template, llm_templates.Template):
        return template
    try:
        return llm_templates.get_template(template)
    except llm_templates.UnknownTemplate as exc:
        raise DeepSeekError(str(exc)) from exc


def active_template() -> llm_templates.Template:
    """当前选择的模板（先读 .env；配置错误抛 `DeepSeekError`）。"""
    load_env()
    return resolve_template(None)


def get_api_key_for(template: llm_templates.Template | str) -> str:
    """某个模板的 key（读 .env；各模板 key 环境变量名见模板表）。"""
    load_env()
    return os.environ.get(resolve_template(template).key_env, "")


def get_api_key() -> str:
    """旧语义（公开名保留）：DeepSeek key；search.py 与 /api/health 现状依赖。

    当前选择切到别的模板时，health 的 api_key 仍报告 DeepSeek key 是否存在
    （现状契约，本票不改 health）；transport 的 key 由 `get_api_key_for` 按
    模板解析。
    """
    load_env()
    return os.environ.get(KEY_ENV, "")


def _legacy_override(template: llm_templates.Template, name: str) -> str | None:
    """旧 `DEEPSEEK_MODEL` / `DEEPSEEK_BASE_URL` 覆盖：只对 deepseek 模板生效。"""
    if template.name != DEEPSEEK_TEMPLATE.name:
        return None
    return os.environ.get(name) or None


# ------------------------------------------------------------------ 单轮 transport


class OpenAIChat:
    """OpenAI 兼容族共享的单轮 transport（实现 `providers.ChatTransport`）。

    构造参数覆盖模板数据；`template=None` 时按当前选择配置。请求/响应解析
    从旧 `DeepSeekChat` 抽出，模板差异（端点 / key / model / `extra_payload`）
    全部来自数据表。错误统一抛 `DeepSeekError`（历史公开错误族名）。
    """

    def __init__(
        self,
        template: llm_templates.Template | str | None = None,
        *,
        api_key: str | None = None,
        model: str | None = None,
        base_url: str | None = None,
        timeout: float = 90.0,
    ) -> None:
        load_env()
        self.template = resolve_template(template)
        self.api_key = api_key or get_api_key_for(self.template)
        if not self.api_key:
            raise DeepSeekError(
                f"没有 API key：请在 {ENV_FILES[0]} 写 {self.template.key_env}=sk-..."
            )
        self.model = (
            model
            or _legacy_override(self.template, MODEL_ENV)
            or self.template.default_model
        )
        self.base_url = (
            base_url
            or _legacy_override(self.template, BASE_URL_ENV)
            or self.template.default_base_url
        ).rstrip("/")
        self.timeout = timeout

    # ------------------------------------------------------------------ 单次

    def chat(
        self,
        messages: list[dict],
        *,
        tools: list[dict] | None = None,
        max_tokens: int = 900,
        temperature: float = 0.7,
    ) -> ChatReply:
        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": False,
        }
        # 厂商专属字段（deepseek: thinking disabled；其余模板为空）。
        payload.update(self.template.extra_payload)
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"

        start = time.perf_counter()
        req = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
                "Accept": "application/json",
            },
            method="POST",
        )
        label = self.template.label
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:  # noqa: S310 - 固定域名/可配端点
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:400]
            raise DeepSeekError(f"{label} HTTP {exc.code}：{detail}") from exc
        except urllib.error.URLError as exc:
            raise DeepSeekError(f"{label} 网络错误：{exc.reason}") from exc
        except json.JSONDecodeError as exc:
            raise DeepSeekError(f"{label} 返回的不是 JSON") from exc
        total_ms = (time.perf_counter() - start) * 1000

        choices = data.get("choices") or []
        if not choices:
            raise DeepSeekError(f"{label} 没有 choices：{str(data)[:300]}")
        message = choices[0].get("message") or {}
        text = (message.get("content") or "").strip()
        tool_calls = message.get("tool_calls") or []
        return ChatReply(
            text=text,
            tool_calls=tool_calls,
            first_token_ms=None,  # 非流式只能测总耗时
            total_ms=total_ms,
            model=data.get("model", self.model),
            usage=data.get("usage"),
        )


class DeepSeekChat(OpenAIChat):
    """DeepSeek transport 兼容类：等价 `OpenAIChat(deepseek 模板)`。

    旧公开名与构造参数保留（`api_key` / `model` / `base_url` / `timeout`）；
    行为（payload 键序与字节、错误文案、`ChatReply` 字段）逐字不变。新代码
    走 `build_transport()` 按配置选模板，不直接 import 本类。
    """

    def __init__(
        self,
        api_key: str | None = None,
        model: str | None = None,
        base_url: str | None = None,
        timeout: float = 90.0,
    ) -> None:
        super().__init__(
            DEEPSEEK_TEMPLATE,
            api_key=api_key,
            model=model,
            base_url=base_url,
            timeout=timeout,
        )


def build_transport(
    *,
    template: llm_templates.Template | str | None = None,
    api_key: str | None = None,
    model: str | None = None,
    base_url: str | None = None,
    timeout: float = 90.0,
):
    """按当前配置构造单轮 transport（C1 工厂；组合根 adapter 懒调用它）。

    `template=None` → `VOXDESK_LLM_TEMPLATE`（默认 deepseek）。OpenAI 兼容族 →
    `OpenAIChat`；claude → `llm_claude.ClaudeChat`。缺 key / 未知模板抛
    `DeepSeekError`——`DeepSeekLLM` 首次 `complete()` 才走到这里，因此
    构造 adapter / health 不报错（懒构造时序保持）。
    """
    load_env()
    resolved = resolve_template(template)
    if resolved.family == "claude":
        from llm_claude import ClaudeChat  # noqa: PLC0415 - 懒 import，OpenAI 路径保持轻

        return ClaudeChat(
            resolved,
            api_key=api_key,
            model=model,
            base_url=base_url,
            timeout=timeout,
        )
    return OpenAIChat(
        resolved,
        api_key=api_key,
        model=model,
        base_url=base_url,
        timeout=timeout,
    )
