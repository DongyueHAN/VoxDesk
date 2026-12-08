"""VoxDesk TTS 切片。

S0：SAPI 出声 + 合成落盘。
S1：分句 + 缓存 + 队列 + 打断（`TTSService`）。
S2：加入 `PiperEngine`，验证"换引擎不改调用方"。
B1：加入 `HttpEngine`（GPT-SoVITS v5 本地 HTTP 服务，`docs/spec/tts-gsv.md`）。
B2：加入 `TTSConfig` / `load_config`——三个后端由配置选择（默认 http），
    组合根 `server.app()` 从 `data/tts_config.json` 读。
B3：加入 `GSVSupervisor`（托管 GPT-SoVITS 独立运行时）与 `FallbackTTSEngine`
    （GSV 不可用时回落 SAPI，声音不断）。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .config import ENGINES, TTSConfig, load_config, make_engine_from_config
from .console import enable_utf8
from .engine import (
    DEFAULT_PIPER_MODEL,
    EngineVoice,
    PiperEngine,
    SapiEngine,
    SayEngine,
    TTSEngine,
)
from .fallback import FallbackTTSEngine
from .http_engine import HttpEngine
from .player import WavPlayer, wav_seconds
# SAPI 仅 Windows（pywin32）：顶层 import 会让 Mac/Linux 连包都导入不了。
# 用 PEP 562 懒导出保持 `from voxdesk_tts import speak` 等旧调用点不变。
_LAZY_SAPI = ("Voice", "list_voices", "speak", "synth_to_wav")


def __getattr__(name: str):
    if name in _LAZY_SAPI:
        from . import sapi  # noqa: PLC0415 - 仅 Windows 调用点才触发

        return getattr(sapi, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
from .service import TTSService
from .splitter import split
from .supervisor import GSVSupervisor

__all__ = [
    "DEFAULT_PIPER_MODEL",
    "EngineVoice",
    "FallbackTTSEngine",
    "GSVSupervisor",
    "HttpEngine",
    "PiperEngine",
    "SapiEngine",
    "TTSConfig",
    "TTSEngine",
    "TTSService",
    "Voice",
    "WavPlayer",
    "enable_utf8",
    "list_voices",
    "load_config",
    "make_engine",
    "make_engine_from_config",
    "speak",
    "split",
    "synth_to_wav",
    "wav_seconds",
]
__version__ = "0.3.0"


def make_engine(
    name: str = "sapi",
    *,
    voice: str | None = None,
    rate: int | None = None,
    model: str | Path | None = None,
    use_cuda: bool = False,
    warmup: bool = True,
    config: TTSConfig | None = None,
    base_url: str | None = None,
    ref_audio_path: str | Path | None = None,
    prompt_text: str | None = None,
    prompt_lang: str | None = None,
    text_lang: str | None = None,
    timeout: float | None = None,
    extra_params: dict[str, Any] | None = None,
) -> TTSEngine:
    """按名字造引擎。脚本/组合根只认这个函数与 `TTSConfig.make_engine`。

    `warmup=True`（默认）只对 Piper 生效：构造时加载模型（约 2s），避免第一句话
    把加载时间算进首音——真实服务本来就在启动时加载。组合根传 `warmup=False`：
    构造不加载模型，加载发生在 warmup/首次 synth（保持原懒加载时序）。

    `config`（可选）提供按引擎的默认参数（B2：`server.app()` 从配置读）；显式
    参数始终优先于 config。`http` 分支的参考音频/提示文本/超时/地址也可直接传，
    便于脚本免配置文件试音。
    """
    if name == "say":
        # macOS 开发机兜底（v1 通话页移植）：零模型、构造即可用。
        return SayEngine(voice=voice or "Tingting", rate=rate or 0)
    if name == "http":
        http_kwargs: dict[str, Any] = {}
        if config is not None:
            http_kwargs.update(
                base_url=config.http_base_url,
                ref_audio_path=config.ref_audio_path,
                prompt_text=config.prompt_text,
                prompt_lang=config.prompt_lang,
                text_lang=config.text_lang,
                timeout=config.timeout,
                extra_params=config.extra_params,
            )
        if base_url is not None:
            http_kwargs["base_url"] = base_url
        if ref_audio_path is not None:
            http_kwargs["ref_audio_path"] = ref_audio_path
        if prompt_text is not None:
            http_kwargs["prompt_text"] = prompt_text
        if prompt_lang is not None:
            http_kwargs["prompt_lang"] = prompt_lang
        if text_lang is not None:
            http_kwargs["text_lang"] = text_lang
        if timeout is not None:
            http_kwargs["timeout"] = timeout
        if extra_params is not None:
            http_kwargs["extra_params"] = extra_params
        return HttpEngine(**http_kwargs)
    if name == "piper":
        engine_model: str | Path
        if model is not None:
            engine_model = model
        elif config is not None:
            engine_model = config.piper_model
        else:
            engine_model = DEFAULT_PIPER_MODEL
        engine_rate = rate if rate is not None else (config.piper_rate if config else 0)
        return PiperEngine(
            engine_model, rate=engine_rate, use_cuda=use_cuda, warmup=warmup
        )
    if name == "sapi":
        engine_voice = (
            voice if voice is not None else (config.sapi_voice if config else None)
        )
        engine_rate = rate if rate is not None else (config.sapi_rate if config else 0)
        return SapiEngine(voice=engine_voice, rate=engine_rate)
    raise ValueError(f"未知引擎 {name!r}，可选：{' / '.join(ENGINES)}")
