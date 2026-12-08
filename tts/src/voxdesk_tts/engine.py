"""TTS 引擎接口与两个实现：SAPI（起步）与 Piper（上线）。

`TTSEngine` 是 S2 换引擎的**唯一开关**：`service.py` 只认这个协议，
不认具体引擎。S2 的验收正是这一点——加 `PiperEngine` 时 `service.py` 一行未改。
"""

from __future__ import annotations

import threading
import time
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

# SAPI 的类型与函数只在 Windows 存在（pywin32）；这里不做顶层 import，
# 否则 macOS/Linux 开发机装不上 pywin32，连 PiperEngine/SayEngine 都用不了
# （v1 通话页移植回 Mac 开发机时踩到的同一坑）。注解不求值（future annotations）。

DEFAULT_PIPER_MODEL = Path("models") / "zh_CN-huayan-medium.onnx"


@dataclass(frozen=True)
class EngineVoice:
    """非 SAPI 引擎的音色描述（Piper 一个模型就是一个音色）。"""

    name: str
    lang: str
    detail: str = ""

    def __str__(self) -> str:
        return f"{self.name}  [{self.lang}{' · ' + self.detail if self.detail else ''}]"


class TTSEngine(Protocol):
    """引擎要满足的两件事：报音色、把文本写成 WAV。

    不变式（ADR-0012 决策 4）：引擎非线程安全，调用方串行化（_tts_lock 在
    voice_app.synth_wav）；WAV 是边界，synth 只产出文件路径、服务端不播。

    `loaded` 是 adapter 的**可选能力**（duck-typed，仿 SherpaASR.loaded），
    供 /api/health 的 tts_loaded（"模型是否已常驻"，API.md §2.1）读取；
    不进 Protocol，保持单入口形状。
    """

    signature: str
    """缓存键的一部分。换引擎 / 换音色 / 改语速必须变，否则会读到旧音频。"""

    def voices(self) -> list[Any]: ...

    def synth(self, text: str, out_path: Path) -> None:
        """把 text 合成为 WAV；阻塞直到写完。"""


class SapiEngine:
    """Windows 自带 SAPI 5（零模型、零下载，音质是下限）。"""

    name = "sapi"

    def __init__(self, voice: str | None = None, rate: int = 0) -> None:
        self.voice = voice
        self.rate = rate

    @property
    def loaded(self) -> bool:
        """常驻态（/api/health tts_loaded 可选能力）：SAPI 是系统组件，
        零模型零下载，构造即就绪，恒 True。"""
        return True

    @property
    def signature(self) -> str:
        return f"sapi|{self.voice or 'default'}|{self.rate}"

    def voices(self) -> list[Voice]:
        from .sapi import list_voices  # noqa: PLC0415 - 仅 Windows 需要

        return list_voices()

    def synth(self, text: str, out_path: Path) -> None:
        from .sapi import synth_to_wav  # noqa: PLC0415 - 仅 Windows 需要

        synth_to_wav(text, out_path, voice=self.voice, rate=self.rate)

    def __repr__(self) -> str:
        return f"SapiEngine(voice={self.voice!r}, rate={self.rate})"


class PiperEngine:
    """本地 ONNX 引擎（`piper1-gpl`，GPL-3.0）。

    - 模型：`zh_CN-huayan-medium.onnx`（60MB，22.05kHz）
    - 依赖：`piper-tts` + `onnxruntime`，**不需要 torch**
    - 首音：第一次 `synth` 会加载模型（约 0.3–1s），之后常驻内存
    """

    name = "piper"

    def __init__(
        self,
        model_path: str | Path = DEFAULT_PIPER_MODEL,
        rate: int = 0,
        use_cuda: bool = False,
        warmup: bool = False,
    ) -> None:
        self.model_path = Path(model_path)
        self.use_cuda = use_cuda
        self.rate = rate
        self.load_seconds: float | None = None
        self._voice: Any | None = None
        self._lock = threading.Lock()
        if warmup:
            self._load()

    # ---- 协议 ----

    @property
    def loaded(self) -> bool:
        """模型是否已常驻（/api/health tts_loaded 可选能力，API.md §2.1）。

        反映真实加载态而非构造：warmup=False 构造后 / 缺模型加载失败后
        为 False；首次 synth 或 warmup() 成功加载后才 True。
        """
        return self._voice is not None

    @property
    def signature(self) -> str:
        return f"piper|{self.model_path.stem}|cuda={int(self.use_cuda)}|rate={self.rate}"

    def voices(self) -> list[EngineVoice]:
        return [
            EngineVoice(
                name=self.model_path.stem,
                lang="zh-CN",
                detail=f"ONNX · {'-' if not self.use_cuda else 'cuda'}",
            )
        ]

    def synth(self, text: str, out_path: Path) -> None:
        voice = self._load()
        out_path = Path(out_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(out_path), "wb") as wav_file:
            voice.synthesize_wav(text, wav_file, self._syn_config())

    # ---- 内部 ----

    def _load(self) -> Any:
        with self._lock:
            if self._voice is not None:
                return self._voice
            if not self.model_path.exists():
                raise FileNotFoundError(
                    f"找不到 Piper 模型：{self.model_path}\n"
                    "下载：https://huggingface.co/rhasspy/piper-voices/resolve/main/"
                    "zh/zh_CN/huayan/medium/zh_CN-huayan-medium.onnx（+ .onnx.json）"
                )
            from piper import PiperVoice  # 延迟导入：只用 SAPI 时不必装 piper

            start = time.perf_counter()
            self._voice = PiperVoice.load(self.model_path, use_cuda=self.use_cuda)
            self.load_seconds = time.perf_counter() - start
            return self._voice

    def warmup(self) -> None:
        """只加载模型（2s 左右），不合成。服务启动时调一次，避免第一句话慢。"""
        self._load()

    def _syn_config(self) -> Any:
        from piper.config import SynthesisConfig

        # rate ∈ [-10, 10] → length_scale ∈ [2.0, 0.5]（>1 更慢）
        return SynthesisConfig(length_scale=2.0 ** (-self.rate / 10.0))

    def __repr__(self) -> str:
        return f"PiperEngine(model={self.model_path.stem!r}, rate={self.rate})"


class SayEngine:
    """macOS 自带 `say`（开发机兜底，不随 Windows 交付；v1 通话页移植）。

    存在的理由：Piper 在 Mac 上要装 `piper-tts`（本机 Python 3.14 暂无轮子），
    而通话页的调试只需要"有声音、延迟接近"；`say` 直接吐 16-bit PCM WAV，
    零模型、零下载、合成 0.5–1.0 s，量级与 Piper 相当。

    `signature` 带上音色与语速：换音色必须换缓存键（否则读到旧音频）。
    """

    name = "say"

    def __init__(self, voice: str = "Tingting", rate: int = 0) -> None:
        self.voice = voice
        self.rate = rate

    @property
    def loaded(self) -> bool:
        """系统组件，构造即可用。"""
        return True

    @property
    def signature(self) -> str:
        return f"say|{self.voice}|{self.rate}"

    def voices(self) -> list[EngineVoice]:
        return [EngineVoice(name=self.voice, lang="zh-CN", detail="macOS say")]

    def synth(self, text: str, out_path: Path) -> None:
        import subprocess

        out_path = Path(out_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        if out_path.exists():
            out_path.unlink()
        # say 的 -r 是"词/分钟"，展示层用 0–10 的倍率，换算成 175 wpm 附近。
        wpm = max(80, int(round(175 * (2 ** (self.rate / 10.0)))))
        cmd = [
            "say",
            "-v",
            self.voice,
            "-r",
            str(wpm),
            "-o",
            str(out_path),
            "--data-format=LEI16@22050",
            text,
        ]
        subprocess.run(cmd, check=True, capture_output=True, timeout=60)

    def __repr__(self) -> str:
        return f"SayEngine(voice={self.voice!r}, rate={self.rate})"
