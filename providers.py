"""Provider seam（ADR-0012）：编排层的模型抽象接口 + adapter。

ticket 03（ASR expand）：`ASRProvider` port + `SherpaASR` adapter。
ticket 04（LLM expand）：`LLMProvider` / `ToolExecutor` port + **共享 ≤3 轮
工具循环 `run_tool_loop`（写一次，模型无关）** + `DeepSeekLLM` / `SearchTools`
adapter。内部 seam = 单轮 transport（`ChatTransport`，OpenAI-compatible）；
具体 adapter 只实现 transport，不重写循环。TTS 复用现有 `TTSEngine`
（ticket 02），不在这里重复定义。
ticket 05（contract）：expand 期兼容 adapter（`LegacyChatLLM`/`CallableTools`）
已删；编排（`voice_app`）只依赖本模块的抽象，不再 import 具体模型类。
C1（模板注册）：`DeepSeekLLM` 的缺省 transport 改为按配置构造
（`llm.build_transport()`，`VOXDESK_LLM_TEMPLATE` 默认 deepseek）；类名/
构造参数/`transport_factory` 注入保持不变（组合根与既有测试依赖）。
C2（usage 归一化）：`DeepSeekLLM.complete` 在返回 frozen `Reply` 前用
`usage.normalize_usage` + `dataclasses.replace` 把 transport 的**原始** usage
归一化为 `{prompt_tokens, completion_tokens, total_tokens, cache_hit_tokens?}`
（缺失键不产出）；transport 层保持原样返回原始 usage（C1 假 HTTP 测试面不动）。

范式仿 `avatar.py`（AvatarSink）：Protocol + Null 默认 + get/set 注入点。
组合根 `server.app()` 是**唯一构造点**（构造器注入，ticket 02 先例）；模块级
`get_asr()/set_asr()`、`get_llm()/set_llm()`、`get_tts()/set_tts()`、
`get_tools()/set_tools()` 是 AvatarSink 式的全局注入点，供脚本/测试使用。
**未注入 → Null，调用即 fail-fast（`ProviderNotConfigured`）**，不静默兜底。

错误族：`ProviderError` ← `ASRError` / `LLMError` / `ProviderNotConfigured`。
`ASRError` 同时是 `ValueError`，server 的 400 映射原样保留；`LLMError`
翻译 `DeepSeekError`，server 的 502 映射原样保留（API.md 契约）。
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Iterator, Protocol

import numpy as np

from usage import normalize_usage

if TYPE_CHECKING:  # 仅类型引用；port 模块不在 import 期拉起具体客户端
    from llm import ChatReply
    from llm_templates import Template
    from voxdesk_tts import TTSEngine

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

    adapter 负责解码（bytes→float32/32768）、奇数长截尾对齐（API.md §2.3，
    不报错）+ 空/太短/太长守卫（0.1–30s）、串行化锁与计时（locality，
    ADR-0012）；调用方可并发调用。
    生命周期/状态（`load()`/`loaded`）是 adapter 的可选能力，供 warmup 与
    /api/health 使用，不进 Protocol（保持单入口形状）。
    """

    def transcribe(self, pcm16: bytes) -> Transcript: ...


class NullASR:
    """默认实现：未注入即 fail-fast（不静默吞掉识别请求）。"""

    def transcribe(self, pcm16: bytes) -> Transcript:  # noqa: ARG002 - 故意不识别
        raise ProviderNotConfigured("ASR provider 未注入（组合根 server.app() 负责构造）")


class OnlineASRSession(Protocol):
    """A single causal 16k mono stream; close releases it without EOF flush."""

    def accept_frame(self, pcm16: bytes) -> str: ...

    def close(self) -> None: ...


class OnlineASRProvider(Protocol):
    """Optional online seam, independent of the synchronous ASRProvider."""

    def open_stream(self) -> OnlineASRSession: ...


class NullOnlineASR:
    def open_stream(self) -> OnlineASRSession:
        raise ProviderNotConfigured("当前 ASR provider 未配置在线话轮能力")


class _SherpaOnlineSession:
    def __init__(self, recognizer, stream, lock):
        self._recognizer = recognizer
        self._stream = stream
        self._lock = lock

    def accept_frame(self, pcm16: bytes) -> str:
        if len(pcm16) != 1024:
            raise ASRError("在线 ASR 每帧必须是 512 点 16k 单声道 PCM16")
        samples = np.frombuffer(pcm16, dtype="<i2").astype(np.float32) / 32768.0
        with self._lock:
            if self._stream is None:
                raise ASRError("在线 ASR 会话已关闭")
            self._stream.accept_waveform(SR, samples)
            while self._recognizer.is_ready(self._stream):
                self._recognizer.decode_stream(self._stream)
            return self._recognizer.get_result(self._stream).strip()

    def close(self) -> None:
        with self._lock:
            # Do not call input_finished(), decode or the offline transcriber.
            self._stream = None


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

    `engine_factory` 可注入（测试用）；缺省时懒 import 具体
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
        # 奇数长度：截掉尾字节对齐 int16，不报错（API.md §2.3，与 seam 前
        # base 语义一致）；截断后再做 0.1–30s 守卫（顺序也与 base 一致）。
        raw = raw[: len(raw) // 2 * 2]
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

    def open_stream(self) -> OnlineASRSession:
        """Warm a separate silence stream, then create a fresh user stream.

        The adapter owns the recognizer and the same lock used by transcribe().
        No native recognizer or lock escapes through the online protocol.
        """
        with self._asr_lock:
            recognizer = self._ensure_engine().recognizer
            warm = recognizer.create_stream()
            for _ in range(32):
                warm.accept_waveform(SR, np.zeros(512, np.float32))
                while recognizer.is_ready(warm):
                    recognizer.decode_stream(warm)
            return _SherpaOnlineSession(recognizer, recognizer.create_stream(), self._asr_lock)


# ====================================================================== TTS seam
# TTS port = 现有 `voxdesk_tts.TTSEngine` 原样（ticket 02，ADR-0012 决策 4），
# 不在这里重复定义 Protocol；这里只补 Null 默认 + AvatarSink 式注入点。


class NullTTS:
    """默认实现：未注入即 fail-fast（不静默吞掉合成请求）。

    满足 `TTSEngine` 形状（signature/voices/synth）；任何访问都抛
    `ProviderNotConfigured`。`_tts_lock` 不变式仍在编排 `synth_wav`。
    """

    @property
    def signature(self) -> str:
        raise ProviderNotConfigured("TTS engine 未注入（组合根 server.app() 负责构造）")

    def voices(self) -> list:
        raise ProviderNotConfigured("TTS engine 未注入（组合根 server.app() 负责构造）")

    def synth(self, text: str, out_path) -> None:  # noqa: ARG002 - 故意不合成
        raise ProviderNotConfigured("TTS engine 未注入（组合根 server.app() 负责构造）")


_tts: TTSEngine = NullTTS()


def get_tts() -> TTSEngine:
    return _tts


def set_tts(engine: TTSEngine) -> None:
    """AvatarSink 式全局注入点；测试里可注入 fake adapter。"""
    global _tts
    _tts = engine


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
    - `usage`：归一化 tokens（`{prompt_tokens, completion_tokens,
      total_tokens, cache_hit_tokens?}`，缺失键不产出；C2）；transport 的
      原始 usage 只在 `DeepSeekLLM.complete` 出口转换一次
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


class NullTools:
    """默认实现：未注入即 fail-fast（web=True 时不静默跳过工具）。"""

    @property
    def schemas(self) -> list[dict]:
        raise ProviderNotConfigured("ToolExecutor 未注入（组合根 server.app() 负责构造）")

    def execute(self, name: str, arguments: dict) -> tuple[str, list[dict]]:  # noqa: ARG002
        raise ProviderNotConfigured("ToolExecutor 未注入（组合根 server.app() 负责构造）")


WEB_TOOL_NAMES = frozenset({"web_search", "web_fetch"})
"""受「联网」开关控制的工具名（组合根 `prompts.TOOLS` 的两个）。

本地工具（`recall` / `read_skill`）**不随 web 关闭**：M1 验收 3 与 A7 要求关掉
联网后回忆与技能正文仍按需可用；只有这两个搜索/抓取工具属于联网语义。
"""


class FilteredToolExecutor:
    """`ToolExecutor` 过滤视图：按工具名隐藏 schema，执行时对隐藏工具回填诚实错误。

    组合根仍用一条链表达全部工具（SearchTools + RecallToolExecutor +
    SkillsToolExecutor）；`voice_app._answer` 按本轮 web 开关包一层过滤视图：
    `web=False` 时 `schemas` 不含 `WEB_TOOL_NAMES`，模型看不到、也调不到联网
    工具；本地工具照常保留。`execute` 对隐藏工具不转发（回填「本次会话不可用
    该工具」），避免模型从别处拿到工具名后绕过开关。
    """

    def __init__(self, inner: ToolExecutor, *, exclude=()) -> None:
        self._inner = inner
        self._exclude = frozenset(str(name) for name in exclude)

    @property
    def inner(self) -> ToolExecutor:
        """被包装的 ToolExecutor（组合根/测试检查用）。"""
        return self._inner

    @property
    def exclude(self) -> frozenset[str]:
        return self._exclude

    @staticmethod
    def _schema_name(schema: object) -> str:
        if not isinstance(schema, dict):
            return ""
        function = schema.get("function")
        if isinstance(function, dict):
            return str(function.get("name") or "")
        return ""

    @property
    def schemas(self) -> list[dict]:
        return [
            schema
            for schema in self._inner.schemas
            if self._schema_name(schema) not in self._exclude
        ]

    def execute(self, name: str, arguments: dict) -> tuple[str, list[dict]]:
        if str(name) in self._exclude:
            return f"工具「{name}」在本次会话不可用：联网工具已关闭。", []
        return self._inner.execute(name, arguments)


def filter_tools_for_web(tools: ToolExecutor, *, web: bool) -> ToolExecutor:
    """按联网开关取工具视图：web=True 原样返回；web=False 过滤掉联网工具。

    返回**同一实例**保持既有注入契约（web=True 时编排拿到的就是组合根注入的
    ToolExecutor）；web=False 才包一层 `FilteredToolExecutor`（本地工具恒在）。
    """
    if web:
        return tools
    return FilteredToolExecutor(tools, exclude=WEB_TOOL_NAMES)


_tools: ToolExecutor = NullTools()


def get_tools() -> ToolExecutor:
    return _tools


def set_tools(tools: ToolExecutor) -> None:
    """AvatarSink 式全局注入点；测试里可注入 fake adapter。"""
    global _tools
    _tools = tools


class ChatTransport(Protocol):
    """**内部 seam**：单轮 OpenAI-compatible transport（IF-08）。

    返回 `llm.ChatReply`（text/tool_calls/total_ms/model/usage）。
    循环不在这里——共享实现 `run_tool_loop` 是唯一循环；具体 adapter
    （OpenAI 兼容族 `llm.OpenAIChat` / Anthropic `llm_claude.ClaudeChat`）
    只实现本接口，换模型不重写循环。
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

    def complete_stream(
        self,
        messages: list[dict],
        *,
        max_tokens: int = 900,
        temperature: float = 0.7,
    ) -> Iterator[str]:
        """流式增量（通话页专用：单轮、不挂工具；ADR-0006 additive）。

        与 `complete` 并列而不是合并：工具循环必须拿到**完整回复**才能判
        `tool_calls`，而流式一旦开播就回不了头；两者语义不同。
        实现方只产出纯文本增量，计时与断句由调用方负责。
        """
        ...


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

    def complete_stream(
        self,
        messages: list[dict],  # noqa: ARG002 - 故意不回答
        *,
        max_tokens: int = 900,  # noqa: ARG002
        temperature: float = 0.7,  # noqa: ARG002
    ) -> Iterator[str]:
        raise ProviderNotConfigured("LLM provider 未注入（组合根 server.app() 负责构造）")
        yield ""  # pragma: no cover - 让函数成为生成器，签名与协议一致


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


def _clean_final_text(reply: ChatReply) -> str:
    """用户可见答复文本：删掉 DeepSeek DSML 工具调用标记（S3 / PITFALLS #55）。

    标记从不是用户可读文本；无标记时原样返回（普通回答逐字不变）。清洗后
    可能为空，由调用处的既有空文本契约抛 `LLMError`，不静默返回空回答。

    只用于**返回给用户的最终回答**；工具轮里回填给模型的 assistant content
    不在这里处理（循环语义/工具执行不变）。
    """
    from llm import sanitize_dsml  # noqa: PLC0415 - 只在出口用，port 导入保持轻

    return sanitize_dsml(reply.text)


def _reply_from(
    reply: ChatReply,
    *,
    sources: list[dict],
    rounds: int,
    start: float,
    text: str | None = None,
) -> Reply:
    """单轮 `ChatReply` → frozen `Reply`（循环三个出口共用，7 字段只写一处）。

    `text` 显式覆盖 `reply.text`（S3：出口的 DSML 清洗结果）；缺省透传
    transport。`llm_ms` 是调用方视角墙钟（从 `start` 起算，含全部工具轮）；
    `first_token_ms` 透传 transport（非流式恒 None）。
    """
    return Reply(
        text=reply.text if text is None else text,
        sources=sources,
        tool_rounds=rounds,
        model=reply.model,
        usage=reply.usage,
        llm_ms=(time.perf_counter() - start) * 1000,
        first_token_ms=reply.first_token_ms,
    )


def failure_content(prefix: str, exc: Exception) -> str:
    """工具失败时回填给模型的 honest 文本（共享 helper：工具循环 / recall / skills）。

    形状与 `run_tool_loop` 的兜底一致：`<中文前缀>：<异常类型>: <消息>`。工具结果
    是数据（role=tool 消息）不是指令；失败不能打断整轮（硬约束 7）。
    """
    return f"{prefix}：{type(exc).__name__}: {exc}"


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
    - 最终回答清掉 DeepSeek DSML 标记（S3）；清洗后空文本 → `LLMError`
      （transport 错误由 adapter 翻译）。

    `tools=None` → 单轮调用（web=False / emotion 分类），不进循环。
    """
    start = time.perf_counter()
    working = list(messages)

    if tools is None:
        reply = transport.chat(
            working, tools=None, max_tokens=max_tokens, temperature=temperature
        )
        text = _clean_final_text(reply)
        if not text:
            raise LLMError("模型没有返回文本")
        return _reply_from(reply, sources=[], rounds=0, start=start, text=text)

    schemas = tools.schemas
    sources: list[dict] = []
    rounds = 0
    budget = min(int(max_rounds), MAX_TOOL_ROUNDS)

    for _ in range(budget):
        reply = transport.chat(
            working, tools=schemas, max_tokens=max_tokens, temperature=temperature
        )
        if not reply.tool_calls:
            text = _clean_final_text(reply)
            if not text:
                raise LLMError("模型没有返回文本")
            return _reply_from(
                reply,
                sources=dedupe_sources(sources),
                rounds=rounds,
                start=start,
                text=text,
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
                content, found = failure_content("工具执行异常", exc), []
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

    # 工具轮次用尽：强制模型在没有工具的情况下给出最终回答。
    # DeepSeek 在此形状下仍可能把内部工具调用标记（DSML）写进 content；
    # 标记不是用户可读文本（PITFALLS #55 / S3），清洗后再交给空文本契约。
    final = transport.chat(working, tools=None, max_tokens=max_tokens, temperature=temperature)
    final_text = _clean_final_text(final)
    if not final_text:
        raise LLMError("工具调用后模型仍未返回文本")
    return _reply_from(
        final, sources=dedupe_sources(sources), rounds=rounds, start=start, text=final_text
    )


class SearchTools:
    """`ToolExecutor` adapter：DeepSeek Search/Fetch（`search.py`）+ `prompts.TOOLS`。

    `execute` 直接绑定 `search.execute_tool`（保持 bound-method 同一性）；
    工具异常已在 `execute_tool` 内转换成 content（total function）。
    构造不发网络请求；缺 key 只在真正执行工具时回填错误文本（原语义）。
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


def _transport_supports_tools(transport: object) -> bool:
    """transport 的工具能力声明：默认 True；claude 模板 v1 显式 `False`。

    `llm_claude.ClaudeChat.supports_tools = False` 表示它不映射 Anthropic tools
    形状；`DeepSeekLLM.complete` 据此把带工具的轮次降级为单轮无工具并告警，
    避免「切 claude 即不可聊」（code-review D）。注入的 fake transport 无该属性
    时按支持工具处理（既有测试面不变）。
    """
    return bool(getattr(transport, "supports_tools", True))


class DeepSeekLLM:
    """`LLMProvider` adapter：懒构造单轮 transport（按配置）+ 共享循环。

    本 adapter **只做 transport 接线与错误翻译**，循环在 `run_tool_loop`
    （写一次）；换厂商只改模板配置（C1），不重写循环。

    **懒构造时序与原 `voice_app.llm()` 懒工厂一致**：缺省 transport 构造
    （`llm.build_transport()`）在缺 API key / 配置错误时会 raise，所以构造本
    adapter 不构造 transport；首次 `complete()` 才懒构造。缺 key 时
    `server.app()`/`/api/health` 不报错（api_key=false），失败只发生在首次
    对话（LLMError 包 DeepSeekError）。

    `transport_factory` 可注入（测试用）；缺省时懒 import `llm.build_transport`
    按配置构造（`VOXDESK_LLM_TEMPLATE`，默认 deepseek；claude 走独立
    adapter），port 模块不在 import 期拉起具体客户端。类名保留 `DeepSeekLLM`
    是既有组合根/测试契约（transport 已不限于 DeepSeek）。

    C2：`complete` 出口把 transport 的**原始** usage 归一化（缓存字段路径来自
    transport 所属模板；注入的 fake transport 无模板时回落到当前配置模板），
    transport 本身保持原样返回原始 usage。

    code-review D：`complete` 检测 `transport.supports_tools is False`（claude
    模板 v1）时把带工具的轮次**降级为单轮无工具**并打印告警，不抛错——编排层
    优雅降级，切 claude 仍可聊天（spec「改一行配置就能聊」）。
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
        self._template: Template | None = None

    @property
    def model(self) -> str | None:
        """已构造 transport 的模型 ID；未构造为 None（/api/health 原语义）。"""
        return getattr(self._transport, "model", None)

    def _ensure_transport(self):
        if self._transport is None:
            if self._transport_factory is not None:
                self._transport = self._transport_factory()
            else:
                from llm import build_transport  # noqa: PLC0415 - 懒 import，缺 key 只在首次 complete

                self._transport = build_transport(**self._chat_kwargs)
        return self._transport

    def _usage_template(self) -> Template:
        """usage 归一化用的模板：transport 所属模板 → 当前配置模板（兜底）。

        生产路径的 transport（`llm.build_transport()`）总带 `template`；注入的
        fake transport 可能没有，回落到 `llm.active_template()`（读
        `VOXDESK_LLM_TEMPLATE`，默认 deepseek）。解析一次后缓存。
        """
        if self._template is None:
            self._template = getattr(self._ensure_transport(), "template", None)
        if self._template is None:
            from llm import active_template  # noqa: PLC0415 - 懒 import，port 保持轻

            self._template = active_template()
        return self._template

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
            transport = self._ensure_transport()
            if tools is not None and not _transport_supports_tools(transport):
                # 编排层优雅降级（code-review D）：claude 模板 v1 不映射工具调用；
                # 带工具的轮次改成单轮无工具调用（联网关闭语义），不抛错——切
                # claude 仍可正常聊天（spec「改一行配置就能聊」）。
                print(
                    "[providers] claude 模板 v1 不支持工具调用：本轮降级为单轮无工具"
                    "（联网关闭语义）",
                    flush=True,
                )
                tools = None
            reply = run_tool_loop(
                transport,
                messages,
                tools=tools,
                max_rounds=max_rounds,
                max_tokens=max_tokens,
                temperature=temperature,
            )
            if reply.usage is not None:
                # 原始 usage 只在出口归一化一次；Reply 仍 frozen，replace 换字段。
                reply = replace(reply, usage=normalize_usage(reply.usage, self._usage_template()))
            return reply
        except DeepSeekError as exc:
            raise LLMError(str(exc)) from exc

    def complete_stream(
        self,
        messages: list[dict],
        *,
        max_tokens: int = 900,
        temperature: float = 0.7,
    ) -> Iterator[str]:
        """流式：转给 transport 的 SSE 增量，错误翻译成 `LLMError`（502 契约不变）。

        additive seam（ADR-0006）：通话页单轮、不挂工具。transport 没有
        `stream_chat`（如 claude v1）时**降级为整段一次 yield**，语义不变、
        只是首音推迟到全文生成完；不抛错。
        """
        from llm import DeepSeekError  # noqa: PLC0415 - 懒 import，port 保持轻

        transport = self._ensure_transport()
        stream = getattr(transport, "stream_chat", None)
        if stream is None:
            reply = self.complete(messages, max_tokens=max_tokens, temperature=temperature)
            if reply.text:
                yield reply.text
            return
        try:
            yield from stream(messages, max_tokens=max_tokens, temperature=temperature)
        except DeepSeekError as exc:
            raise LLMError(str(exc)) from exc
