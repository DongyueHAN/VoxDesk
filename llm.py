"""DeepSeek Chat 客户端：**纯单轮 transport**（OpenAI-compatible，非流式）。

ticket 04（LLM expand）起本模块缩为 transport；ticket 05（contract）删除
`complete_with_tools` 兼容 wrapper 与 `AgentReply`——≤3 轮工具循环的
**唯一实现**在 `providers.run_tool_loop`（ADR-0012，写一次、模型无关），
本模块只剩 `DeepSeekChat.chat` / `ChatReply` / `DeepSeekError` / `get_api_key`。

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
import re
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
