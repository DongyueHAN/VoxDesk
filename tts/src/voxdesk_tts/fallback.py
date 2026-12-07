"""FallbackTTSEngine：主引擎（GSV）不可用时回落备用引擎（SAPI）的降级包装（B3）。

票面（`docs/spec/tts-gsv.md`）：「GPT-SoVITS 不可用时回落 SAPI，对话照常进行」。
本包装器是 M1 声音不断的出口——`voice_app._speak` 只保证「TTS 失败不丢文字」，
声音仍可用要靠这里。

语义（v1 刻意简单）：

- **主引擎优先**：健康时 `synth` 只调 primary；成功不碰 fallback。
- **一次失败即永久降级**：primary 抛异常 → 记录原因（`fallback_reason`）→ 本次
  改走 fallback；之后每句都**直接**走 fallback，不再重试 primary——否则一句话
  要等一次 HTTP 超时（默认 120s）。自动回切留到后续版本。
- **缓存键必须变**：`signature` 在降级后返回 fallback 的签名。缓存键（sha1 of
  signature+text）不变就会命中旧音色的旧音频——这是 S1 就写死的规则。
- `voices()` / `loaded` 跟随**当前活跃引擎**（/api/health 的 `tts_loaded` 不说谎）。
- 两个引擎都失败 → 抛 `RuntimeError`（含主/备两侧原因），由调用方兜底；降级
  状态与原因保留，后续仍走 fallback。

引擎非线程安全，调用方（`voice_app._tts_lock`）串行化；本类不加锁。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .engine import TTSEngine

_REASON_LIMIT = 300  # 降级原因进 /api/health，截断防日志/响应膨胀


class FallbackTTSEngine:
    """`TTSEngine` 的降级组合：primary 失败后永久切到 fallback。"""

    def __init__(
        self,
        primary: TTSEngine,
        fallback: TTSEngine,
        *,
        degraded: bool = False,
        fallback_reason: str | None = None,
    ) -> None:
        """`degraded=True` 表示**初始即降级**（组合根已判定 primary 不可用）。

        例：`TTSConfig.engine_ready()` 为 False（用户还没提供参考音频/逐字稿）
        时不需要真的试一次 HTTP——首个 synth 直接走 SAPI，不干等超时。
        """
        self.primary = primary
        self.fallback = fallback
        self._degraded = bool(degraded)
        self._fallback_reason = (
            _truncate(fallback_reason) if self._degraded else None
        )
        if self._degraded and not self._fallback_reason:
            self._fallback_reason = "已降级到备用引擎"

    # ------------------------------------------------------------------ 状态

    @property
    def degraded(self) -> bool:
        """是否已切到 fallback（组合根/健康面读取；只读）。"""
        return self._degraded

    @property
    def fallback_reason(self) -> str | None:
        """降级原因（未降级为 None；health 里给人看）。"""
        return self._fallback_reason

    @property
    def active_engine(self) -> TTSEngine:
        return self.fallback if self._degraded else self.primary

    @property
    def engine_name(self) -> str:
        """当前活跃引擎名（/api/health 的 `tts_engine`）：http / sapi / …。"""
        name = getattr(self.active_engine, "name", None)
        if isinstance(name, str) and name:
            return name
        return "fallback" if self._degraded else "primary"

    def degrade(self, reason: str) -> None:
        """显式降级（组合根在托管失败/预热失败时调用）；重复调用保留首个原因。"""
        if not self._degraded:
            self._degraded = True
            self._fallback_reason = _truncate(reason) or "已降级到备用引擎"
        elif reason and not self._fallback_reason:
            self._fallback_reason = _truncate(reason)

    # ------------------------------------------------------------------ 协议

    @property
    def signature(self) -> str:
        """缓存键的一部分：降级后改用 fallback 的签名（避免命中旧音色缓存）。"""
        return str(self.active_engine.signature)

    @property
    def loaded(self) -> bool:
        """模型是否已常驻 = 当前活跃引擎的 `loaded`（可选能力，缺失记 False）。"""
        return bool(getattr(self.active_engine, "loaded", False))

    def voices(self) -> list[Any]:
        return self.active_engine.voices()

    def synth(self, text: str, out_path: Path) -> None:
        """先 primary，失败则永久降级并改用 fallback；两者都失败才抛。"""
        if not self._degraded:
            try:
                self.primary.synth(text, out_path)
                return
            except Exception as exc:  # noqa: BLE001 - 任何主引擎失败都降级
                self._degraded = True
                self._fallback_reason = _truncate(
                    f"主引擎 {_engine_name(self.primary)} 不可用"
                    f"（{type(exc).__name__}: {exc}），已切换备用引擎"
                )
        self._synth_fallback(text, out_path)

    # ------------------------------------------------------------------ 内部

    def _synth_fallback(self, text: str, out_path: Path) -> None:
        try:
            self.fallback.synth(text, out_path)
        except Exception as exc:  # noqa: BLE001 - 包装成含降级原因的 RuntimeError
            reason = self._fallback_reason or "未知原因"
            raise RuntimeError(
                f"备用引擎 {_engine_name(self.fallback)} 合成失败"
                f"（降级原因：{reason}）：{type(exc).__name__}: {exc}"
            ) from exc

    def __repr__(self) -> str:
        return (
            f"FallbackTTSEngine(primary={_engine_name(self.primary)!r}, "
            f"fallback={_engine_name(self.fallback)!r}, degraded={self._degraded})"
        )


def _engine_name(engine: Any) -> str:
    name = getattr(engine, "name", None)
    if isinstance(name, str) and name:
        return name
    return type(engine).__name__


def _truncate(reason: str | None) -> str:
    text = str(reason or "").strip()
    return text[:_REASON_LIMIT]
