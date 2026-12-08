"""Claude（Anthropic）单轮 transport：C1 五厂商模板的独立 adapter。

与 OpenAI 兼容族的协议差异（spec：`docs/spec/llm-providers.md`）：

- 路径 `POST {base}/messages`（模板默认端点已含 `/v1`）；
- 鉴权头 `x-api-key` + `anthropic-version: 2023-06-01`，不是 `Authorization: Bearer`；
- system 是**顶层字符串**：本 adapter 把 `messages` 里 `role=system` 的消息抽出
  （按出现顺序以空行拼接），其余消息原样进 `messages`；
- 响应正文在 `content[*].text`（拼接成 `ChatReply.text`），usage 原样带出
  （归一化是 C2 的事，缓存字段名见 `llm_templates.Template.cache_hit_field`）。

v1 不映射工具调用：`chat(tools=...)` 抛清晰的 `DeepSeekError`（本 adapter 与
`providers.run_tool_loop` 的 transport seam 对工具形状不兼容），不静默忽略。
**编排层已兜底**：`providers.DeepSeekLLM.complete` 检测到 claude 模板时，把带
工具的一轮**降级为单轮无工具**调用并记一行告警（联网关闭语义），所以把
`VOXDESK_LLM_TEMPLATE` 改成 claude 仍可正常聊天（spec「改一行配置就能聊」）。
本 adapter 的 `chat(tools=...)` 抛错保留为**防御性 seam 守卫**：直接调用
transport 的代码不应拿到静默忽略工具的错误形状。
错误族沿用 `llm.DeepSeekError`：`providers.DeepSeekLLM` 照旧翻译成 `LLMError`，
server 的 502 映射不变。
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request

import llm
from llm import ChatReply

ANTHROPIC_VERSION = "2023-06-01"
"""Anthropic Messages API 版本头（v1 固定值）。"""


def _split_system(messages: list[dict]) -> tuple[list[str], list[dict]]:
    """抽出 `role=system` 消息（保持顺序）→ 顶层 system；其余消息原样保留。"""
    system_parts: list[str] = []
    chat_messages: list[dict] = []
    for message in messages:
        if message.get("role") == "system":
            content = message.get("content")
            if content:
                system_parts.append(str(content))
        else:
            chat_messages.append(message)
    return system_parts, chat_messages


class ClaudeChat:
    """Anthropic Messages transport（单轮、非流式；实现 `providers.ChatTransport` 的 chat 形状）。

    构造参数覆盖模板数据；`template=None` 时按当前选择配置（`VOXDESK_LLM_TEMPLATE`）。
    缺 key 抛 `DeepSeekError`，与 OpenAI 兼容族同一错误族/文案风格。

    `supports_tools = False` 是给编排层的**能力声明**：`providers.DeepSeekLLM`
    据此把带工具的轮次降级为单轮无工具（不抛错、记告警），保证切 claude 可聊。
    """

    supports_tools = False
    """claude 模板 v1 不支持工具调用（联网关闭语义）；编排层据此优雅降级。"""

    def __init__(
        self,
        template=None,
        *,
        api_key: str | None = None,
        model: str | None = None,
        base_url: str | None = None,
        timeout: float = 90.0,
    ) -> None:
        llm.load_env()
        self.template = llm.resolve_template(template)
        self.api_key = api_key or llm.get_api_key_for(self.template)
        if not self.api_key:
            raise llm.DeepSeekError(
                f"没有 API key：请在 {llm.ENV_FILES[0]} 写 {self.template.key_env}=sk-..."
            )
        self.model = model or self.template.default_model
        self.base_url = (base_url or self.template.default_base_url).rstrip("/")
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
        if tools:
            raise llm.DeepSeekError(
                f"{self.template.label} 模板 v1 不支持工具调用：未实现 Anthropic tools "
                "映射（请改用 OpenAI 兼容模板，或关闭联网工具）"
            )

        system_parts, chat_messages = _split_system(messages)
        payload: dict = {
            "model": self.model,
            "messages": chat_messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if system_parts:
            payload["system"] = "\n\n".join(system_parts)

        start = time.perf_counter()
        req = urllib.request.Request(
            f"{self.base_url}/messages",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "x-api-key": self.api_key,
                "anthropic-version": ANTHROPIC_VERSION,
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
            raise llm.DeepSeekError(f"{label} HTTP {exc.code}：{detail}") from exc
        except urllib.error.URLError as exc:
            raise llm.DeepSeekError(f"{label} 网络错误：{exc.reason}") from exc
        except json.JSONDecodeError as exc:
            raise llm.DeepSeekError(f"{label} 返回的不是 JSON") from exc
        total_ms = (time.perf_counter() - start) * 1000

        blocks = data.get("content") or []
        if not blocks:
            raise llm.DeepSeekError(f"{label} 没有 content：{str(data)[:300]}")
        text = "".join(
            str(block.get("text") or "")
            for block in blocks
            if isinstance(block, dict) and block.get("type", "text") == "text"
        ).strip()
        return ChatReply(
            text=text,
            tool_calls=[],  # v1 不映射工具调用（请求侧已明确拒绝 tools）
            first_token_ms=None,  # 非流式只能测总耗时
            total_ms=total_ms,
            model=data.get("model", self.model),
            usage=data.get("usage"),
        )
