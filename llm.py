"""DeepSeek Chat 客户端：单轮 transport（OpenAI-compatible，非流式）。

ticket 04（LLM expand）起本模块缩为 **transport**：≤3 轮工具循环的唯一
共享实现在 `providers.run_tool_loop`（ADR-0012，写一次、模型无关）；
`complete_with_tools` 是兼容 wrapper（委托共享循环，ticket 05 contract 删除）。

模型默认 `deepseek-flash`（官方版本 DeepSeek-V4.1-Flash-1017；`deepseek-v4.1`
不是 API 接受的模型 ID）。不注入当前时间，实时信息由模型调用工具获得。

配置优先级：
    1) 构造参数
    2) 环境变量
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

from paths import ENV_FILES

DEFAULT_BASE_URL = "https://api.deepseek.com"
DEFAULT_MODEL = "deepseek-flash"
KEY_ENV = "DEEPSEEK_API_KEY"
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


@dataclass
class AgentReply:
    text: str
    sources: list[dict] = field(default_factory=list)
    tool_rounds: int = 0
    first_token_ms: float | None = None
    llm_ms: float = 0.0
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


def get_api_key() -> str:
    load_env()
    return os.environ.get(KEY_ENV, "")


class DeepSeekChat:
    def __init__(
        self,
        api_key: str | None = None,
        model: str | None = None,
        base_url: str | None = None,
        timeout: float = 90.0,
    ) -> None:
        load_env()
        self.api_key = api_key or os.environ.get(KEY_ENV, "")
        if not self.api_key:
            raise DeepSeekError(f"没有 API key：请在 {ENV_FILES[0]} 写 {KEY_ENV}=sk-...")
        self.model = model or os.environ.get(MODEL_ENV) or DEFAULT_MODEL
        self.base_url = (base_url or os.environ.get(BASE_URL_ENV) or DEFAULT_BASE_URL).rstrip("/")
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
            # 语音链路优先低延迟；需要思考时可在配置里关掉这一行。
            "thinking": {"type": "disabled"},
        }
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
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:  # noqa: S310 - 固定域名
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:400]
            raise DeepSeekError(f"DeepSeek HTTP {exc.code}：{detail}") from exc
        except urllib.error.URLError as exc:
            raise DeepSeekError(f"DeepSeek 网络错误：{exc.reason}") from exc
        except json.JSONDecodeError as exc:
            raise DeepSeekError("DeepSeek 返回的不是 JSON") from exc
        total_ms = (time.perf_counter() - start) * 1000

        choices = data.get("choices") or []
        if not choices:
            raise DeepSeekError(f"DeepSeek 没有 choices：{str(data)[:300]}")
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

    # ------------------------------------------------------------------ 工具循环（兼容 wrapper）

    def complete_with_tools(
        self,
        messages: list[dict],
        *,
        tools: list[dict] | None = None,
        execute_tool=None,
        max_rounds: int = 3,
        max_tokens: int = 900,
    ) -> AgentReply:
        """兼容 wrapper（expand–contract；**ticket 05 删除**）。

        ≤3 轮工具循环的**唯一共享实现**在 `providers.run_tool_loop`
        （ADR-0012：循环写一次、模型无关，内部 seam = 单轮 transport）。
        本方法只做三件事：旧签名（execute_tool callable + schemas 列表）
        适配到 `ToolExecutor` port；`LLMError` 翻回 `DeepSeekError` 保旧
        错误契约；`Reply` 映射回 `AgentReply`。不自带循环体。

        `execute_tool(name, arguments) -> (content: str, sources: list[dict])`
        """
        if execute_tool is None:
            raise ValueError("execute_tool 不能为空")

        import providers  # noqa: PLC0415 - 懒 import，transport 模块保持轻、避免环

        executor = providers.CallableTools(execute_tool, schemas=tools)
        try:
            reply = providers.run_tool_loop(
                self,
                messages,
                tools=executor,
                max_rounds=max_rounds,
                max_tokens=max_tokens,
            )
        except providers.LLMError as exc:
            raise DeepSeekError(str(exc)) from exc
        return AgentReply(
            text=reply.text,
            sources=reply.sources,
            tool_rounds=reply.tool_rounds,
            first_token_ms=reply.first_token_ms,
            llm_ms=reply.llm_ms,
            model=reply.model,
            usage=reply.usage,
        )
