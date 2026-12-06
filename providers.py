"""Provider seam（ADR-0012）：编排层的模型抽象接口 + adapter。

ticket 03（ASR expand）：`ASRProvider` port + `SherpaASR` adapter。
ticket 04 将在本模块追加 `LLMProvider` / `ToolExecutor`（形状见 ADR-0012），
本票不预建。TTS 复用现有 `TTSEngine`（ticket 02），不在这里重复定义。

范式仿 `avatar.py`（AvatarSink）：Protocol + Null 默认 + get/set 注入点。
组合根 `server.app()` 目前走**构造器注入**（ticket 02 先例）；模块级
`get_asr()/set_asr()` 是 AvatarSink 式的全局注入点，供脚本/测试使用。

错误族：`ProviderError` ← `ASRError` / `ProviderNotConfigured`。
`ASRError` 同时是 `ValueError`，server 的 400 映射原样保留（API.md 契约）。
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Protocol

import numpy as np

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