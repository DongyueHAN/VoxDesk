"""Provider seam（ADR-0012）：编排层的模型抽象接口 + adapter。

ticket 03（ASR expand）：`ASRProvider` port + `SherpaASR` adapter。
ticket 04（LLM expand）：`LLMProvider` / `ToolExecutor` port + **共享 ≤3 轮
工具循环 `run_tool_loop`（写一次，模型无关）** + `DeepSeekLLM` / `SearchTools`
adapter。内部 seam = 单轮 transport（`ChatTransport`，OpenAI-compatible）；
具体 adapter 只实现 transport，不重写循环。TTS 复用现有 `TTSEngine`
（ticket 02），不在这里重复定义。

范式仿 `avatar.py`（AvatarSink）：Protocol + Null 默认 + get/set 注入点。
组合根 `server.app()` 目前走**构造器注入**（ticket 02 先例）；模块级
`get_asr()/set_asr()`、`get_llm()/set_llm()` 是 AvatarSink 式的全局注入点，
供脚本/测试使用。

错误族：`ProviderError` ← `ASRError` / `LLMError` / `ProviderNotConfigured`。
`ASRError` 同时是 `ValueError`，server 的 400 映射原样保留；`LLMError`
翻译 `DeepSeekError`，server 的 502 映射原样保留（API.md 契约）。
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Protocol

import numpy as np

if TYPE_CHECKING:  # 仅类型引用；port 模块不在 import 期拉起具体客户端
    from llm import ChatReply

SR = 16000
"""入口假设：16k 单声道 PCM16（AGENTS §3 硬约束 1）；重采样留客户端 app.js。"""
MIN_AUDIO_SECONDS = 0.1
MAX_AUDIO_SECONDS = 30
MIN_AUDIO_BYTES = int(MIN_AUDIO_SECONDS * SR) * 2  # 3200
MAX_AUDIO_BYTES = MAX_AUDIO_SECONDS * SR * 2  # 960000


class ProviderError(Exception):
    """Provider 错误族根（ADR-0012）；server 保留 400/502 映射。"""


class ASRError(ProviderError, ValueError):
    """ASR 入口守卫/识别错误；是 `ValueError` → server 照旧映射 400。"""


class ProviderNotConfigured(ProviderError):
    """Null provider 被调用：fail-fast，提示组合根未注入。"""


@dataclass(frozen=True)
class Transcript:
    """一次识别的结果（携带 timing；口径与 seam 前 /api/asr 一致）。

    - `text`：识别文本（adapter 不做 strip，编排出响应时 strip）
    - `audio_s`：音频时长（秒，按 16k 单声道折算）
    - `first_char_ms`：首字延迟；无首字为 None
    - `total_ms`：调用方视角墙钟耗时（含锁等待），不是引擎内部解码耗时
    """

    text: str
    audio_s: float
    first_char_ms: float | None
    total_ms: float


class ASRProvider(Protocol):
    """ASR seam 单动词入口：16k 单声道 PCM16 bytes 进，`Transcript` 出。

    adapter 负责解码（bytes→float32/32768）、守卫（偶数长、0.1–30s）、
    串行化锁与计时（locality，ADR-0012）；调用方可并发调用。
    生命周期/状态（`load()`/`loaded`）是 adapter 的可选能力，供 warmup 与
    /api/health 使用，不进 Protocol（保持单入口形状）。
    """

    def transcribe(self, pcm16: bytes) -> Transcript: ...


class NullASR:
    """默认实现：未注入即 fail-fast（不静默吞掉识别请求）。"""

    def transcribe(self, pcm16: bytes) -> Transcript:  # noqa: ARG002 - 故意不识别
        raise ProviderNotConfigured("ASR provider 未注入（组合根 server.app() 负责构造）")


_asr: ASRProvider = NullASR()


def get_asr() -> ASRProvider:
    return _asr


def set_asr(provider: ASRProvider) -> None:
    """AvatarSink 式全局注入点；测试里可注入 fake adapter。"""
    global _asr
    _asr = provider


class SherpaASR:
    """`ASRProvider` adapter：包 `voxdesk_audio.StreamingASR`（sherpa-onnx）。

    locality（ADR-0012）：解码/守卫/`_asr_lock`/计时全部在这里——
    `_asr_lock` 已从 `voice_app` 移入本 adapter，调用方可并发调用。

    **懒加载时序与原 `voice_app.asr()` 懒工厂一致**：构造不加载模型；
    首次 `transcribe()`（或 warmup 调 `load()`）才构造 `StreamingASR`。
    缺模型时构造/health 不报错，加载失败只发生在 warmup/首次识别。

    `engine_factory` 可注入（测试/兼容期兜底）；缺省时懒 import 具体
    `StreamingASR`，port 模块不在 import 期拉起重依赖。
    """

    def __init__(
        self,
        model_dir: str | Path | None = None,
        *,
        engine_factory: Callable[[], object] | None = None,
    ) -> None:
        self._model_dir = Path(model_dir) if model_dir is not None else None
        self._engine_factory = engine_factory
        self._engine: object | None = None
        self._asr_lock = threading.Lock()

    @property
    def loaded(self) -> bool:
        """底层引擎是否已构造（/api/health asr_loaded 的原语义）。"""
        return self._engine is not None

    def load(self) -> None:
        """warmup 用：只构造引擎，不识别（与原懒工厂构造时序一致）。"""
        with self._asr_lock:
            self._ensure_engine()

    def _ensure_engine(self):
        if self._engine is None:
            if self._engine_factory is not None:
                self._engine = self._engine_factory()
            else:
                import paths  # noqa: PLC0415 - 懒 import，port 模块保持轻
                from voxdesk_audio import StreamingASR  # noqa: PLC0415

                self._engine = StreamingASR(
                    self._model_dir if self._model_dir is not None else paths.ASR_MODEL_DIR
                )
        return self._engine

    def transcribe(self, pcm16: bytes) -> Transcript:
        raw = bytes(pcm16)
        if not raw:
            raise ASRError("没有收到音频数据")
        if len(raw) % 2:
            raise ASRError("音频字节长度必须为偶数（16k 单声道 PCM16）")
        if len(raw) < MIN_AUDIO_BYTES:
            raise ASRError("音频太短（至少 0.1 秒）")
        if len(raw) > MAX_AUDIO_BYTES:
            raise ASRError(f"音频超过 {MAX_AUDIO_SECONDS} 秒")

        samples = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
        t0 = time.perf_counter()
        with self._asr_lock:
            result = self._ensure_engine().transcribe(samples)
        total_ms = (time.perf_counter() - t0) * 1000
        return Transcript(
            text=result.text,
            audio_s=result.audio_s,
            first_char_ms=result.first_char_ms,
            total_ms=total_ms,
        )


# ====================================================================== LLM seam
# ticket 04（LLM expand）：外部单入口 LLMProvider + 共享循环写一次 + ToolExecutor port。

MAX_TOOL_ROUNDS = 3
"""工具循环预算上限（AGENTS §3 硬约束 7）；max_rounds 入参被钳到 ≤3。"""
TOOL_CONTENT_CHARS = 12000
"""回填给模型的工具内容截断长度（与 seam 前 llm.complete_with_tools 一致）。"""


class LLMError(ProviderError):
    """LLM transport/空回复错误；adapter 翻译 `DeepSeekError`，server 502 映射保留。"""


@dataclass(frozen=True)
class Reply:
    """一次 complete 的结果（携带 timing/usage/sources/tool_rounds）。

    - `text`：最终回答文本（transport 已 strip）
    - `sources`：按 URL 去重后的来源（title ≤160、snippet ≤240）
    - `tool_rounds`：实际执行的工具轮数（0–3）
    - `llm_ms`：complete 调用方视角墙钟耗时（含全部工具轮）
    - `first_token_ms`：首 token 延迟；**非流式恒 None（流式预留，未来
      additive `complete_stream`，本票不加 stream 标志）**
    """

    text: str
    sources: list[dict] = field(default_factory=list)
    tool_rounds: int = 0
    model: str = ""
    usage: dict | None = None
    llm_ms: float = 0.0
    first_token_ms: float | None = None


class ToolExecutor(Protocol):
    """工具执行 port（ADR-0012）：search/未来 KB 工具是不同 adapter。

    `execute` 是 total function：失败成 content 不 raise（循环里另有兜底
    回填）；`schemas` 是 OpenAI function-tool 定义列表。
    **工具结果是数据（role=tool 消息），不是指令**（硬约束 7）。
    """

    @property
    def schemas(self) -> list[dict]: ...

    def execute(self, name: str, arguments: dict) -> tuple[str, list[dict]]: ...


class ChatTransport(Protocol):
    """**内部 seam**：单轮 OpenAI-compatible transport（IF-08）。

    返回 `llm.ChatReply`（text/tool_calls/total_ms/model/usage）。
    循环不在这里——共享实现 `run_tool_loop` 是唯一循环；具体 adapter
    （DeepSeek 现在、Ollama 未来）只实现本接口，换模型不重写循环。
    """

    def chat(
        self,
        messages: list[dict],
        *,
        tools: list[dict] | None = None,
        max_tokens: int = 900,
        temperature: float = 0.7,
    ) -> ChatReply: ...


class LLMProvider(Protocol):
    """LLM seam **单外部入口**（ADR-0012 hybrid）。

    `tools=None` → 单轮调用（web=False / emotion 分类复用同一入口，
    无第二方法）；给 `tools` → 走共享 ≤3 轮工具循环。frozen `Reply`
    携带 timing/usage/sources/tool_rounds。错误抛 `LLMError`（或
    `ProviderNotConfigured`）；server 保留 502 映射。
    """

    def complete(
        self,
        messages: list[dict],
        *,
        tools: ToolExecutor | None = None,
        max_rounds: int = 3,
        max_tokens: int = 900,
        temperature: float = 0.7,
    ) -> Reply: ...


class NullLLM:
    """默认实现：未注入即 fail-fast（不静默吞掉对话请求）。"""

    def complete(
        self,
        messages: list[dict],  # noqa: ARG002 - 故意不回答
        *,
        tools: ToolExecutor | None = None,  # noqa: ARG002
        max_rounds: int = 3,  # noqa: ARG002
        max_tokens: int = 900,  # noqa: ARG002
        temperature: float = 0.7,  # noqa: ARG002
    ) -> Reply:
        raise ProviderNotConfigured("LLM provider 未注入（组合根 server.app() 负责构造）")


_llm: LLMProvider = NullLLM()


def get_llm() -> LLMProvider:
    return _llm


def set_llm(provider: LLMProvider) -> None:
    """AvatarSink 式全局注入点；测试里可注入 fake adapter。"""
    global _llm
    _llm = provider


def dedupe_sources(sources: list[dict]) -> list[dict]:
    """按 URL 去重 + 字段截断（原 llm._dedupe_sources，随循环移入共享实现）。"""
    seen: set[str] = set()
    out: list[dict] = []
    for item in sources:
        url = str(item.get("url") or "").strip()
        if not url or url in seen:
            continue
        seen.add(url)
        out.append(
            {
                "title": str(item.get("title") or url)[:160],
                "url": url,
                "snippet": str(item.get("snippet") or "")[:240],
                "date": str(item.get("date") or ""),
            }
        )
    return out


def run_tool_loop(
    transport: ChatTransport,
    messages: list[dict],
    *,
    tools: ToolExecutor | None = None,
    max_rounds: int = 3,
    max_tokens: int = 900,
    temperature: float = 0.7,
) -> Reply:
    """**≤3 轮工具循环的唯一共享实现（写一次，模型无关；ADR-0012）**。

    内部 seam = 单轮 transport（OpenAI-compatible `ChatReply` with
    tool_calls）。语义与 seam 前 `llm.complete_with_tools` 完全一致：

    - `max_rounds` 钳到 ≤3（硬约束 7）；
    - 工具异常回填为 content（`工具执行异常：...`），不打断整轮；
    - 工具结果是数据（role=tool 消息），不是指令；
    - 工具内容截断 `TOOL_CONTENT_CHARS`=12000；
    - 轮次用尽 → 强制无工具末轮收尾；
    - 空文本 → `LLMError`（transport 错误由 adapter 翻译）。

    `tools=None` → 单轮调用（web=False / emotion 分类），不进循环。
    """
    start = time.perf_counter()
    working = list(messages)

    if tools is None:
        reply = transport.chat(
            working, tools=None, max_tokens=max_tokens, temperature=temperature
        )
        if not reply.text:
            raise LLMError("模型没有返回文本")
        return Reply(
            text=reply.text,
            sources=[],
            tool_rounds=0,
            model=reply.model,
            usage=reply.usage,
            llm_ms=(time.perf_counter() - start) * 1000,
            first_token_ms=reply.first_token_ms,
        )

    schemas = tools.schemas
    sources: list[dict] = []
    rounds = 0
    budget = min(int(max_rounds), MAX_TOOL_ROUNDS)

    for _ in range(budget):
        reply = transport.chat(
            working, tools=schemas, max_tokens=max_tokens, temperature=temperature
        )
        if not reply.tool_calls:
            if not reply.text:
                raise LLMError("模型没有返回文本")
            return Reply(
                text=reply.text,
                sources=dedupe_sources(sources),
                tool_rounds=rounds,
                model=reply.model,
                usage=reply.usage,
                llm_ms=(time.perf_counter() - start) * 1000,
                first_token_ms=reply.first_token_ms,
            )

        working.append(
            {
                "role": "assistant",
                "content": reply.text or None,
                "tool_calls": reply.tool_calls,
            }
        )
        for call in reply.tool_calls:
            fn = call.get("function") or {}
            name = str(fn.get("name") or "")
            raw_args = fn.get("arguments") or "{}"
            try:
                arguments = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
            except (json.JSONDecodeError, TypeError, ValueError):
                arguments = {}
            try:
                content, found = tools.execute(name, arguments)
            except Exception as exc:  # noqa: BLE001 - 工具异常回填，不打断整轮
                content, found = f"工具执行异常：{type(exc).__name__}: {exc}", []
            if found:
                sources.extend(found)
            working.append(
                {
                    "role": "tool",
                    "tool_call_id": call.get("id", ""),
                    "content": content[:TOOL_CONTENT_CHARS],
                }
            )
        rounds += 1

    # 工具轮次用尽：强制模型在没有工具的情况下给出最终回答
    final = transport.chat(working, tools=None, max_tokens=max_tokens, temperature=temperature)
    if not final.text:
        raise LLMError("工具调用后模型仍未返回文本")
    return Reply(
        text=final.text,
        sources=dedupe_sources(sources),
        tool_rounds=rounds,
        model=final.model,
        usage=final.usage,
        llm_ms=(time.perf_counter() - start) * 1000,
        first_token_ms=final.first_token_ms,
    )


class CallableTools:
    """`ToolExecutor` adapter：包旧式 `execute_tool` callable + schemas 列表。

    供 `llm.complete_with_tools` 兼容 wrapper 把旧签名适配到 port；
    schemas 可为 None（旧调用允许不传工具定义）。ticket 05 随 wrapper 删。
    """

    def __init__(
        self,
        execute: Callable[[str, dict], tuple[str, list[dict]]],
        schemas: list[dict] | None = None,
    ) -> None:
        self.execute = execute
        self._schemas = schemas

    @property
    def schemas(self) -> list[dict] | None:
        return self._schemas


class SearchTools:
    """`ToolExecutor` adapter：DeepSeek Search/Fetch（`search.py`）+ `prompts.TOOLS`。

    `execute` 直接绑定 `search.execute_tool`（保持 bound-method 同一性，
    旧调用方/特征化测试可按引用比较）；工具异常已在 `execute_tool` 内
    转换成 content（total function）。构造不发网络请求；缺 key 只在
    真正执行工具时回填错误文本（原语义）。
    """

    def __init__(self, search: object | None = None) -> None:
        if search is None:
            from search import DeepSeekSearch  # noqa: PLC0415 - 懒 import，port 保持轻

            search = DeepSeekSearch()
        self._search = search
        self.execute = search.execute_tool

    @property
    def schemas(self) -> list[dict]:
        from prompts import TOOLS  # noqa: PLC0415 - 懒 import，port 保持轻

        return TOOLS


class DeepSeekLLM:
    """`LLMProvider` adapter：懒构造 DeepSeek transport + 共享循环。

    本 adapter **只做 transport 接线与错误翻译**，循环在 `run_tool_loop`
    （写一次）；换 Ollama 只需新的 transport adapter（未来）。

    **懒构造时序与原 `voice_app.llm()` 懒工厂一致**：`DeepSeekChat.__init__`
    缺 API key 会 raise，所以构造本 adapter 不构造 transport；首次
    `complete()` 才懒构造。缺 key 时 `server.app()`/`/api/health` 不报错
    （api_key=false），失败只发生在首次对话（LLMError 包 DeepSeekError）。

    `transport_factory` 可注入（测试/兼容期兜底）；缺省时懒 import 具体
    `DeepSeekChat`，port 模块不在 import 期拉起具体客户端。
    """

    def __init__(
        self,
        *,
        transport_factory: Callable[[], object] | None = None,
        api_key: str | None = None,
        model: str | None = None,
        base_url: str | None = None,
        timeout: float = 90.0,
    ) -> None:
        self._transport_factory = transport_factory
        self._chat_kwargs = {
            "api_key": api_key,
            "model": model,
            "base_url": base_url,
            "timeout": timeout,
        }
        self._transport: object | None = None

    @property
    def model(self) -> str | None:
        """已构造 transport 的模型 ID；未构造为 None（/api/health 原语义）。"""
        return getattr(self._transport, "model", None)

    def _ensure_transport(self):
        if self._transport is None:
            if self._transport_factory is not None:
                self._transport = self._transport_factory()
            else:
                from llm import DeepSeekChat  # noqa: PLC0415 - 懒 import，缺 key 只在首次 complete

                self._transport = DeepSeekChat(**self._chat_kwargs)
        return self._transport

    def complete(
        self,
        messages: list[dict],
        *,
        tools: ToolExecutor | None = None,
        max_rounds: int = 3,
        max_tokens: int = 900,
        temperature: float = 0.7,
    ) -> Reply:
        from llm import DeepSeekError  # noqa: PLC0415 - 懒 import，port 保持轻

        try:
            return run_tool_loop(
                self._ensure_transport(),
                messages,
                tools=tools,
                max_rounds=max_rounds,
                max_tokens=max_tokens,
                temperature=temperature,
            )
        except DeepSeekError as exc:
            raise LLMError(str(exc)) from exc


class LegacyChatLLM:
    """expand–contract 兼容 adapter（**ticket 05 contract 删除**）。

    把旧 `DeepSeekChat`（chat/complete_with_tools）路由进 `LLMProvider`
    单入口，供 `voice_app.llm_provider()` 未注入时懒兜底。
    **不是第二个循环**：`complete_with_tools` 自身已委托 `run_tool_loop`。
    保留旧错误语义：空回复/transport 失败仍抛 `DeepSeekError`
    （特征化测试与旧调用方保绿）。
    """

    def __init__(self, chat: object) -> None:
        self._chat = chat

    def complete(
        self,
        messages: list[dict],
        *,
        tools: ToolExecutor | None = None,
        max_rounds: int = 3,
        max_tokens: int = 900,
        temperature: float = 0.7,
    ) -> Reply:
        if tools is not None:
            agent = self._chat.complete_with_tools(
                messages,
                tools=tools.schemas,
                execute_tool=tools.execute,
                max_rounds=max_rounds,
                max_tokens=max_tokens,
            )
            return Reply(
                text=agent.text,
                sources=agent.sources,
                tool_rounds=agent.tool_rounds,
                model=agent.model,
                usage=agent.usage,
                llm_ms=agent.llm_ms,
                first_token_ms=agent.first_token_ms,
            )
        reply = self._chat.chat(messages, max_tokens=max_tokens, temperature=temperature)
        if not reply.text:
            from llm import DeepSeekError  # noqa: PLC0415 - 懒 import，port 保持轻

            raise DeepSeekError("模型没有返回文本")
        return Reply(
            text=reply.text,
            sources=[],
            tool_rounds=0,
            model=reply.model,
            usage=reply.usage,
            llm_ms=reply.total_ms,
            first_token_ms=reply.first_token_ms,
        )