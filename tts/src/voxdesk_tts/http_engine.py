"""HttpEngine：把 GPT-SoVITS v5 的本地 HTTP 服务接进 `TTSEngine` seam。

GPT-SoVITS 自带 CPython 3.12 + torch 运行时，与本仓 3.11 不通，只能以 HTTP
接入（`api_v2.py`，默认 `127.0.0.1:9880`，见 `docs/spec/tts-gsv.md`）。本适配器
只做三件事：

1. `POST {base_url}/tts`（JSON 入参，WAV 字节出参）；**超时必须显式设置**——
   全局 `_tts_lock` 串行合成，慢服务会占死锁（handoff §4）。
2. **原子落盘**：先写同目录临时文件 → 校验 WAV 合法 → `os.replace`。`TTSService`
   只判 `wav.exists()`，半截文件会毒化缓存（handoff §4 已知坑），所以失败必须
   不留文件、也不碰已有目标文件。
3. `signature` 含服务地址 + 参考音频 + 提示文本 + 影响声音的参数：换服务/换
   音色必须换缓存键。

**不做的事**（B 线后续票）：不拉起/托管 GSV 进程、不做健康探测（B3 supervisor）、
不读配置（B2 组合根）。`loaded` 只表示"最近一次 `/tts` 成功"，构造时不发请求。
"""

from __future__ import annotations

import json
import os
import tempfile
import urllib.error
import urllib.request
import wave
from http.client import HTTPException
from io import BytesIO
from pathlib import Path
from typing import Any

from .engine import EngineVoice

DEFAULT_BASE_URL = "http://127.0.0.1:9880"
DEFAULT_TIMEOUT = 120.0  # 冷启动首句可能很慢；仍须显式上限，防占死 _tts_lock
_ERROR_BODY_LIMIT = 300  # 400 响应里的错误信息最多带这么多字符

# api_v2 的 /tts 成功响应 Content-Type；音频类都放行，权威校验仍是 WAV 结构。
_WAV_CONTENT_TYPES = frozenset(
    {"application/octet-stream", "application/x-wav", "application/wav"}
)


class HttpEngine:
    """GPT-SoVITS `api_v2.py` 的 HTTP 适配器（TTSEngine 的第三个实现）。"""

    name = "http"

    def __init__(
        self,
        base_url: str = DEFAULT_BASE_URL,
        ref_audio_path: str | Path = "",
        prompt_text: str = "",
        prompt_lang: str = "zh",
        text_lang: str = "zh",
        timeout: float = DEFAULT_TIMEOUT,
        text_split_method: str = "cut5",
        batch_size: int = 1,
        media_type: str = "wav",
        extra_params: dict[str, Any] | None = None,
    ) -> None:
        self.base_url = str(base_url).rstrip("/")
        self.ref_audio_path = str(ref_audio_path)
        self.prompt_text = str(prompt_text)
        self.prompt_lang = prompt_lang
        self.text_lang = text_lang
        self.timeout = float(timeout)
        self.text_split_method = text_split_method
        self.batch_size = batch_size
        self.media_type = media_type
        # 追加参数（top_k/temperature/speed_factor/seed…）；核心字段始终以显式
        # 构造参数为准，extra 只能补充、不能覆盖（防止配置里误写 text 等）。
        self.extra_params: dict[str, Any] = dict(extra_params or {})
        # GSV 是**本机**服务：显式绕过系统代理。否则用户机器上的 http_proxy
        # 可能把 127.0.0.1 请求转给代理（本机 proxy_bypass 恰好放行 loopback，
        # 但不能依赖用户机器的 NO_PROXY 配置）。
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self._reachable = False

    # ---- 协议 ----

    @property
    def loaded(self) -> bool:
        """最近一次 `/tts` 是否成功（adapter 的可选 `loaded` 能力）。

        `voice_app.status()["tts_loaded"]` 会读它。构造时不发请求 → False；
        `voice_app.warmup()` 会真合成一次，此时才翻 True。真正的健康探测/
        进程托管归 B3 supervisor（本票不实现），这里不主动探测避免构造阻塞。
        """
        return self._reachable

    @property
    def signature(self) -> str:
        """缓存键的一部分：换服务 / 换参考音频 / 换提示文本 / 换关键参数必须变。"""
        extras = json.dumps(
            self.extra_params, ensure_ascii=False, sort_keys=True, default=str
        )
        return (
            f"http|{self.base_url}|{self.ref_audio_path}|{self.prompt_text}|"
            f"lang={self.text_lang}->{self.prompt_lang}|"
            f"split={self.text_split_method}|batch={self.batch_size}|"
            f"media={self.media_type}|extra={extras}"
        )

    def voices(self) -> list[EngineVoice]:
        name = Path(self.ref_audio_path).stem if self.ref_audio_path else "gsv"
        return [EngineVoice(name=name, lang="zh-CN", detail=f"HTTP · {self.base_url}")]

    def synth(self, text: str, out_path: Path) -> None:
        """POST /tts 取回 WAV 并原子落盘；阻塞直到写完，失败抛 RuntimeError。"""
        out_path = Path(out_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            wav_bytes = self._post_tts(self._payload(text))
            self._write_atomic(wav_bytes, out_path)
        except Exception:
            self._reachable = False
            raise
        self._reachable = True

    # ---- 内部 ----

    def _payload(self, text: str) -> dict[str, Any]:
        payload: dict[str, Any] = dict(self.extra_params)
        payload.update(
            {
                "text": text,
                "text_lang": self.text_lang,
                "ref_audio_path": self.ref_audio_path,
                "prompt_text": self.prompt_text,
                "prompt_lang": self.prompt_lang,
                "text_split_method": self.text_split_method,
                "batch_size": self.batch_size,
                "media_type": self.media_type,
                "streaming_mode": False,  # 同步写盘，不引入流式（spec Out of scope）
            }
        )
        return payload

    def _post_tts(self, payload: dict[str, Any]) -> bytes:
        url = f"{self.base_url}/tts"
        request = urllib.request.Request(
            url,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json", "Accept": "audio/wav"},
            method="POST",
        )
        try:
            with self._opener.open(request, timeout=self.timeout) as response:
                status = response.status
                body = response.read()
                content_type = response.headers.get_content_type().lower()
        except urllib.error.HTTPError as exc:  # 非 2xx：GSV 用 400 回 JSON 错误
            raise RuntimeError(
                f"TTS 服务返回 HTTP {exc.code}{_error_detail(exc)}"
            ) from exc
        except urllib.error.URLError as exc:  # 连接拒绝 / DNS / 连接超时
            if isinstance(exc.reason, TimeoutError):
                raise RuntimeError(self._timeout_message(url)) from exc
            raise RuntimeError(f"无法连接 TTS 服务 {url}：{exc.reason}") from exc
        except TimeoutError as exc:  # 等待/读取响应超时
            raise RuntimeError(self._timeout_message(url)) from exc
        except HTTPException as exc:  # 响应头/长度损坏
            raise RuntimeError(f"TTS 服务响应损坏（{url}）：{exc!r}") from exc
        except OSError as exc:  # 连接被重置、读中断等
            raise RuntimeError(f"与 TTS 服务通信失败（{url}）：{exc}") from exc

        if status != 200:
            raise RuntimeError(f"TTS 服务返回 HTTP {status}（{url}）")
        if not (content_type.startswith("audio/") or content_type in _WAV_CONTENT_TYPES):
            raise RuntimeError(
                f"TTS 服务返回非 WAV 响应（Content-Type: {content_type}，{url}）"
            )
        return body

    def _timeout_message(self, url: str) -> str:
        return f"TTS 服务响应超时（{self.timeout:g}s，{url}）"

    def _write_atomic(self, wav_bytes: bytes, out_path: Path) -> None:
        """先校验再写同目录临时文件，最后 os.replace；失败不留半截文件。"""
        _validate_wav(wav_bytes)  # 非 WAV 连临时文件都不创建
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{out_path.name}.", suffix=".tmp", dir=str(out_path.parent)
        )
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(wav_bytes)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, out_path)
        except BaseException:
            tmp_path.unlink(missing_ok=True)
            raise

    def __repr__(self) -> str:
        name = Path(self.ref_audio_path).stem if self.ref_audio_path else "gsv"
        return f"HttpEngine(base_url={self.base_url!r}, voice={name!r})"


def _error_detail(exc: urllib.error.HTTPError) -> str:
    """把 400 响应体的错误信息带进异常（截断，避免日志被大 JSON 淹没）。"""
    try:
        body = exc.read().decode("utf-8", errors="replace").strip()
    except Exception:  # noqa: BLE001 - 读错误体失败不该盖住状态码
        return ""
    if not body:
        return ""
    return f"：{body[:_ERROR_BODY_LIMIT]}"


def _validate_wav(wav_bytes: bytes) -> None:
    """校验响应确实是可播放 WAV；不合法抛 RuntimeError（不写盘）。"""
    try:
        with wave.open(BytesIO(wav_bytes), "rb") as wav_file:
            channels = wav_file.getnchannels()
            sampwidth = wav_file.getsampwidth()
            framerate = wav_file.getframerate()
            nframes = wav_file.getnframes()
            frames = wav_file.readframes(nframes)
    except (wave.Error, EOFError, ValueError) as exc:
        raise RuntimeError(f"TTS 服务响应不是有效 WAV：{exc}") from exc

    if channels < 1 or sampwidth not in (1, 2, 3, 4) or framerate <= 0 or nframes <= 0:
        raise RuntimeError(
            "TTS 服务返回非法 WAV 参数："
            f"channels={channels} sampwidth={sampwidth} "
            f"framerate={framerate} nframes={nframes}"
        )
    expected = nframes * channels * sampwidth
    if len(frames) != expected:
        raise RuntimeError(f"TTS 服务返回截断 WAV：{len(frames)}/{expected} 字节")
