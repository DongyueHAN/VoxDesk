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
import re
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


# ============================================================ DSML 标记清洗
# DeepSeek 把工具调用序列化成自己内部的 DSML 标记（不是 API 文档面）。正常由
# 服务端解析成 structured `tool_calls`；但在「工具轮预算耗尽、强制无工具末轮」
# 形状下，模型仍可能把标记写进 content（旧 PITFALLS #55 已知缺陷）。这些标记
# 从来不是用户可读文本，泄漏进 `Reply.text` 会原样显示/朗读出来。
#
# 支持形态（规范形 + 网关重解码后的畸变；测试 tests/test_dsml_sanitize.py 写死）：
#   - 竖线：全角 ｜(U+FF5C) / ASCII |，可成双、可带空白：
#     `<｜DSML｜tool_calls>`、`<|DSML|tool_calls>`、`<｜｜DSML｜｜ calls>`
#   - 大小写：`<|dsml|invoke ...>`；标记前可能多一个竖线：`|<|DSML|invoke ...>`
#   - 标签：外层 `tool_calls` / `function_calls` / `calls`；
#     内层 `invoke` / `parameter`（带 name/string 属性）。
#
# 清洗规则**窄**：只认「竖线包住 DSML」的标记标签；从外层开放标签删到对应闭合
# 标签（含内层 invoke/parameter；跨多行），文本里多个块逐个删。没有外层标签
# （只有 invoke/parameter）时按前缀截到 EOF 处理——「只有开头被截断」的形态。
# 正常文本里的尖括号（HTML、`a < b`、其他 `|<...|>` 标记）不动；无标记时原样
# 返回（字节级不变）。清洗后为空不在这里 raise：transport 只返回空 text，由
# `providers.run_tool_loop` 的既有空文本契约抛 `LLMError`（单一错误出口）。

_DSML_PIPE = "[|｜]"  # ASCII | 与全角 ｜(U+FF5C)
# 一个 DSML 标记标签：可选前缀竖线 + `<` + 可选 `/` + 竖线包住的 DSML +
# 已知标签名 + 任意属性到 `>`。
_DSML_TAG_RE = re.compile(
    rf"[|｜]*\s*<\s*(?P<close>/\s*)?{_DSML_PIPE}+\s*DSML\s*{_DSML_PIPE}+\s*"
    r"(?P<tag>tool_calls|function_calls|calls|invoke|parameter)\b[^>]*>",
    re.IGNORECASE,
)
# 截断的标记前缀（没有收尾 `>`）：一旦出现，后面都不再是用户文本。
_DSML_PREFIX_RE = re.compile(
    rf"[|｜]*\s*<\s*/?\s*{_DSML_PIPE}+\s*DSML", re.IGNORECASE
)
_DSML_ENVELOPE_TAGS = frozenset({"tool_calls", "function_calls", "calls"})


def _dsml_block_ranges(text: str) -> list[tuple[int, int]]:
    """定位要删除的 DSML 标记区间 `[start, end)`；正常文本一个字符都不动。

    按出现顺序扫描标记标签：外层开放标签开一个块，匹配的闭合标签收块；
    只有 invoke/parameter 的「缺外层标签」形态同样从第一个标签起算；块在
    EOF 前未闭合（截断）则删到 EOF。
    """
    ranges: list[tuple[int, int]] = []
    active_start: int | None = None
    stack: list[str] = []
    for match in _DSML_TAG_RE.finditer(text):
        tag = match.group("tag").lower()
        if match.group("close"):
            if active_start is None:
                # 孤立闭合标签（截断残留）：只删标签本身。
                ranges.append((match.start(), match.end()))
                continue
            if tag not in stack:
                continue  # 与已开标签不匹配的闭合：留在块内一起删
            while stack and stack.pop() != tag:
                pass
            if not stack:
                ranges.append((active_start, match.end()))
                active_start = None
        else:
            if active_start is None:
                active_start = match.start()
            stack.append(tag)
    if active_start is not None:  # 截断：块没收尾，删到文末
        ranges.append((active_start, len(text)))
    return ranges


def sanitize_dsml(text: str) -> str:
    """删掉文本里的 DeepSeek DSML 工具调用标记块，保留正常文本。

    无标记时原样返回（不 strip、不改空白），所以普通回答逐字不变；有标记时
    删除标记块并清理由删除产生的空行/行尾空白。清洗后可能为空字符串，调用方
    必须按空文本契约报错，不得静默返回空回答。
    """
    if not text or "DSML" not in text.upper():
        return text
    ranges = _dsml_block_ranges(text)
    if ranges:
        pieces: list[str] = []
        cursor = 0
        for start, end in ranges:
            if start > cursor:
                pieces.append(text[cursor:start])
            cursor = max(cursor, end)
        pieces.append(text[cursor:])
        cleaned = "".join(pieces)
    else:
        cleaned = text
    leftover = _DSML_PREFIX_RE.search(cleaned)
    if leftover:  # 截断到连标签都没闭合：标记前缀之后都不是用户文本
        cleaned = cleaned[: leftover.start()]
    elif not ranges:
        return text  # 没有标记：逐字原样返回，不 strip、不改空白
    cleaned = re.sub(r"[ \t]+\n", "\n", cleaned)
    cleaned = re.sub(r"\n[ \t]*\n(?:[ \t]*\n)+", "\n\n", cleaned)
    return cleaned.strip()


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
        # DSML 标记不是用户可读文本（PITFALLS #55）；清洗后可能为空，
        # 空文本契约由 `providers.run_tool_loop` 统一抛 LLMError。
        text = sanitize_dsml((message.get("content") or "").strip())
        tool_calls = message.get("tool_calls") or []
        return ChatReply(
            text=text,
            tool_calls=tool_calls,
            first_token_ms=None,  # 非流式只能测总耗时
            total_ms=total_ms,
            model=data.get("model", self.model),
            usage=data.get("usage"),
        )


    def stream_chat(
        self,
        messages: list[dict],
        *,
        max_tokens: int = 900,
        temperature: float = 0.7,
    ) -> Iterator[str]:
        """流式对话：逐段 yield `content` 增量（首段即"首 token"）。

        与 `chat` 同一条 endpoint，只是 `stream: true`。**不承载工具调用**：
        工具循环的唯一实现在 `providers.run_tool_loop`（非流式），流式这一路
        是给通话页用的（`web=False`、单轮）。SSE 以 `data: [DONE]` 结束。
        模板差异（如 deepseek 的 thinking disabled）走 `extra_payload`。
        调用方负责计时（第一次 `next()` 的耗时就是首 token 延迟）。
        """
        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": True,
            **self.template.extra_payload,
        }
        req = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
                "Accept": "text/event-stream",
            },
            method="POST",
        )
        label = self.template.label
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:  # noqa: S310 - 固定域名/可配端点
                for raw in resp:
                    line = raw.decode("utf-8", "replace").strip()
                    if not line or line.startswith(":") or not line.startswith("data:"):
                        continue
                    chunk = line[5:].strip()
                    if chunk == "[DONE]":
                        return
                    try:
                        obj = json.loads(chunk)
                    except json.JSONDecodeError:
                        continue
                    choices = obj.get("choices") or []
                    if not choices:
                        continue
                    delta = choices[0].get("delta") or {}
                    piece = delta.get("content")
                    if piece:
                        yield piece
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:400]
            raise DeepSeekError(f"{label} HTTP {exc.code}：{detail}") from exc
        except urllib.error.URLError as exc:
            raise DeepSeekError(f"{label} 网络错误：{exc.reason}") from exc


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
