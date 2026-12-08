"""FallbackTTSEngine 降级包装契约测试（ticket B3，`docs/spec/tts-gsv.md`）。

票面：「GPT-SoVITS 不可用时回落 SAPI，对话照常进行」「界面上看得出降级了」。
包装器要钉住的语义：

- primary（HttpEngine）成功时不碰 fallback；失败 → 记录原因、切到 fallback
  **永久降级**（v1 不自动回切：否则每句话都要等一次 HTTP 超时）；
- 降级后 `signature` 必须变成 fallback 的签名——缓存键不变会命中旧音色音频
  （spec 实现决策：signature 是缓存键）；
- `voices()` / `loaded` 跟随当前活跃引擎（/api/health 的 tts_loaded 不说谎）；
- 两个引擎都失败 → 抛异常（voice_app `_speak` 兜底：TTS 失败不丢文字），
  但降级状态与原因保留；
- 组合根契约：`engine_ready()` 为 False（用户未提供参考音频的现状）时包装器
  **初始即降级**，首个 synth 直接走 SAPI，不干等 HTTP 超时。

测试用 fake 引擎（不接真模型/真声卡/不发网络请求）；真机降级见 B3 报告。
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
for candidate in (str(ROOT), str(ROOT / "tts" / "src")):
    if candidate not in sys.path:
        sys.path.insert(0, candidate)

import store  # noqa: E402
import voice_app  # noqa: E402
from voxdesk_tts import (  # noqa: E402
    EngineVoice,
    FallbackTTSEngine,
    TTSConfig,
)

WAV_RATE = 48000  # GSV v5 自报采样率（与 Piper 22050 不同，故意用它）


def write_wav(path: Path, *, rate: int = WAV_RATE, seconds: float = 0.01) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(rate)
        wav_file.writeframes(b"\x00\x00" * max(1, int(rate * seconds)))


class FakeEngine:
    """满足 TTSEngine 协议的 fake：记录调用、可注入失败、写合法 WAV。"""

    def __init__(
        self,
        name: str = "http",
        *,
        error: Exception | None = None,
        loaded: bool = True,
    ) -> None:
        self.name = name
        self.error = error
        self._loaded = loaded
        self.calls: list[tuple[str, Path]] = []

    @property
    def loaded(self) -> bool:
        return self._loaded

    @property
    def signature(self) -> str:
        return f"{self.name}|fake-signature|loaded={int(self._loaded)}"

    def voices(self) -> list[EngineVoice]:
        return [EngineVoice(name=f"{self.name}-voice", lang="zh-CN")]

    def synth(self, text: str, out_path) -> None:
        self.calls.append((text, Path(out_path)))
        if self.error is not None:
            raise self.error
        write_wav(Path(out_path))


def make_wrapper(
    *,
    primary_error: Exception | None = None,
    fallback_error: Exception | None = None,
    primary_loaded: bool = False,
    **kwargs,
) -> tuple[FallbackTTSEngine, FakeEngine, FakeEngine]:
    primary = FakeEngine("http", error=primary_error, loaded=primary_loaded)
    fallback = FakeEngine("sapi", error=fallback_error, loaded=True)
    return FallbackTTSEngine(primary, fallback, **kwargs), primary, fallback


class SwitchTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.out = Path(self._tmp.name) / "out"
        self.out.mkdir()

    def synth(self, engine: FallbackTTSEngine, text: str = "你好") -> Path:
        target = self.out / f"{len(list(self.out.iterdir()))}.wav"
        engine.synth(text, target)
        return target

    def test_primary_used_while_healthy(self) -> None:
        wrapper, primary, fallback = make_wrapper(primary_loaded=True)
        target = self.synth(wrapper)
        self.assertEqual(wrapper.degraded, False)
        self.assertIsNone(wrapper.fallback_reason)
        self.assertEqual(wrapper.engine_name, "http")
        self.assertIs(wrapper.active_engine, primary)
        self.assertEqual(len(primary.calls), 1)
        self.assertEqual(fallback.calls, [])
        self.assertTrue(target.is_file())
        self.assertEqual(wrapper.signature, primary.signature)
        self.assertTrue(wrapper.loaded)
        self.assertEqual(wrapper.voices(), primary.voices())

    def test_primary_failure_switches_to_fallback_and_changes_cache_key(self) -> None:
        wrapper, primary, fallback = make_wrapper(
            primary_error=RuntimeError("http down"),
            primary_loaded=True,
        )
        signature_before = wrapper.signature
        target = self.synth(wrapper)

        self.assertTrue(wrapper.degraded)
        self.assertIn("http down", wrapper.fallback_reason or "")
        self.assertEqual(wrapper.engine_name, "sapi")
        self.assertIs(wrapper.active_engine, fallback)
        self.assertEqual(len(primary.calls), 1)
        self.assertEqual(len(fallback.calls), 1)
        self.assertTrue(target.is_file())
        with wave.open(str(target), "rb") as wav_file:  # fallback 真的写出了 WAV
            self.assertGreater(wav_file.getnframes(), 0)
        # 缓存键必须变：否则会命中旧音色的旧音频（spec 实现决策）
        self.assertNotEqual(wrapper.signature, signature_before)
        self.assertEqual(wrapper.signature, fallback.signature)
        self.assertTrue(wrapper.loaded)  # 跟随 fallback
        self.assertEqual(wrapper.voices(), fallback.voices())

    def test_after_degrading_primary_is_not_retried(self) -> None:
        wrapper, primary, fallback = make_wrapper(primary_error=RuntimeError("http down"))
        for index in range(3):
            self.synth(wrapper, f"第{index}句")
        self.assertEqual(len(primary.calls), 1)  # 只试过一次，不每句都等超时
        self.assertEqual(len(fallback.calls), 3)

    def test_pre_degraded_engine_skips_primary_on_first_synth(self) -> None:
        wrapper, primary, fallback = make_wrapper(
            degraded=True, fallback_reason="缺少参考音频（用户未配置），使用系统音色"
        )
        self.assertTrue(wrapper.degraded)
        self.assertEqual(wrapper.engine_name, "sapi")
        self.synth(wrapper)
        self.assertEqual(primary.calls, [])
        self.assertEqual(len(fallback.calls), 1)
        self.assertIn("参考音频", wrapper.fallback_reason or "")

    def test_degrade_method_switches_immediately(self) -> None:
        wrapper, primary, fallback = make_wrapper()
        signature_before = wrapper.signature
        wrapper.degrade("预热失败：RuntimeError: http down")
        self.assertTrue(wrapper.degraded)
        self.assertEqual(wrapper.signature, fallback.signature)
        self.assertNotEqual(wrapper.signature, signature_before)
        self.synth(wrapper)
        self.assertEqual(primary.calls, [])

    def test_both_engines_failing_raises_and_keeps_degraded_state(self) -> None:
        wrapper, _primary, _fallback = make_wrapper(
            primary_error=RuntimeError("primary-down"),
            fallback_error=RuntimeError("fallback-down"),
        )
        with self.assertRaises(RuntimeError) as caught:
            self.synth(wrapper)
        message = str(caught.exception)
        self.assertIn("primary-down", message)
        self.assertIn("fallback-down", message)
        self.assertTrue(wrapper.degraded)  # 状态保留，后续仍走 fallback

    def test_loaded_without_capability_reports_false(self) -> None:
        class BareEngine:
            signature = "bare|1"

            def voices(self):
                return []

            def synth(self, text, out_path) -> None:
                write_wav(Path(out_path))

        wrapper = FallbackTTSEngine(BareEngine(), FakeEngine("sapi"))
        self.assertFalse(wrapper.loaded)  # 无 loaded 能力 → False（duck-typed 默认）
        self.assertEqual(wrapper.engine_name, "primary")  # 无 name 能力 → 位置默认


class VoiceAppStatusTests(unittest.TestCase):
    """voice_app.status() 暴露 tts_engine / tts_degraded / tts_service（additive）。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name)
        self.out = base / "out"
        self.out.mkdir()
        self._patch = mock.patch.object(voice_app.paths, "OUT_DIR", self.out)
        self._patch.start()
        self.addCleanup(self._patch.stop)
        self.base = base

    def make_app(self, engine, **kwargs) -> voice_app.VoiceApp:
        app = voice_app.VoiceApp(tts_engine=engine, **kwargs)
        app.store = store.ConversationStore(self.base / "chats", self.base / "archive")
        return app

    def test_healthy_engine_status_fields(self) -> None:
        wrapper, _primary, _fallback = make_wrapper(primary_loaded=True)
        app = self.make_app(wrapper)
        status = app.status()
        self.assertEqual(status["tts_engine"], "http")
        self.assertIs(status["tts_degraded"], False)
        self.assertIsNone(status["tts_service"])  # 未注入托管器 → None（不触发加载）
        json.dumps(status)  # /api/health 可序列化

    def test_degraded_engine_status_fields_follow_active_engine(self) -> None:
        wrapper, _primary, _fallback = make_wrapper(
            primary_error=RuntimeError("http down")
        )
        app = self.make_app(wrapper)
        name, _ms = app.synth_wav("你好")  # primary 失败 → fallback 顶上，不抛
        self.assertTrue((self.out / name).is_file())
        self.assertTrue(wrapper.degraded)
        status = app.status()
        self.assertEqual(status["tts_engine"], "sapi")
        self.assertIs(status["tts_degraded"], True)
        self.assertTrue(status["tts_loaded"])

    def test_engine_without_optional_capabilities_gets_defaults(self) -> None:
        class MinimalEngine:
            signature = "minimal|1"

            def voices(self):
                return []

            def synth(self, text, out_path) -> None:
                write_wav(Path(out_path))

        app = self.make_app(MinimalEngine())
        status = app.status()
        self.assertEqual(status["tts_engine"], "unknown")
        self.assertIs(status["tts_degraded"], False)
        self.assertIsNone(status["tts_service"])
        self.assertFalse(status["tts_loaded"])

    def test_injected_tts_service_status_is_exposed(self) -> None:
        class FakeSupervisor:
            def __init__(self) -> None:
                self.reads = 0

            def status(self) -> dict:
                self.reads += 1
                return {"state": "running", "pid": 4321, "port": 9880, "restarts": 0}

        supervisor = FakeSupervisor()
        app = self.make_app(FakeEngine("http"), tts_service=supervisor)
        status = app.status()
        self.assertEqual(
            status["tts_service"],
            {"state": "running", "pid": 4321, "port": 9880, "restarts": 0},
        )
        self.assertEqual(supervisor.reads, 1)


class CompositionRootFallbackTests(unittest.TestCase):
    """server.app()：http 引擎默认包 FallbackTTSEngine；配置缺参考音频时初始降级。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.out = self.base / "out"
        self.out.mkdir()

    def build_app(self, config: TTSConfig, engines: dict[str, FakeEngine]):
        import server

        def factory(name: str, **kwargs):
            return engines[name]

        patches = [
            mock.patch.object(server, "APP", None),
            mock.patch.object(server, "load_config", return_value=config),
            mock.patch.object(server, "make_engine", side_effect=factory),
            mock.patch.object(voice_app.paths, "OUT_DIR", self.out),
            mock.patch.object(server.paths, "EVENTS_DB", self.base / "events.db"),
            mock.patch.object(server.paths, "CHATS_DIR", self.base / "chats"),
            mock.patch.object(server.paths, "ARCHIVE_DIR", self.base / "archive"),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        app = server.app()
        self.addCleanup(app.events().close)
        return app

    @unittest.skipUnless(sys.platform == "win32", "降级终点 SAPI 需 pywin32（Mac 移植跳过）")
    def test_not_ready_engine_starts_degraded_and_first_synth_uses_sapi(self) -> None:
        engines = {"http": FakeEngine("http"), "sapi": FakeEngine("sapi")}
        config = TTSConfig(engine="http")  # 用户尚未提供参考音频
        app = self.build_app(config, engines)

        wrapper = app.tts()
        self.assertIsInstance(wrapper, FallbackTTSEngine)
        self.assertTrue(wrapper.degraded)  # 初始降级：不干等 HTTP 超时
        self.assertIn("参考音频", wrapper.fallback_reason or "")
        self.assertIn("系统音色", wrapper.fallback_reason or "")

        name, _ms = app.synth_wav("你好")
        self.assertTrue((self.out / name).is_file())
        self.assertEqual(engines["http"].calls, [])  # 首次就直接 SAPI
        self.assertEqual(len(engines["sapi"].calls), 1)
        self.assertTrue(app.status()["tts_degraded"])
        self.assertEqual(app.status()["tts_engine"], "sapi")

    def test_ready_engine_starts_on_primary(self) -> None:
        engines = {"http": FakeEngine("http"), "sapi": FakeEngine("sapi")}
        config = TTSConfig(
            engine="http",
            ref_audio_path="D:/voices/ref.wav",
            prompt_text="参考音频的逐字稿。",
        )
        wrapper = self.build_app(config, engines).tts()
        self.assertIsInstance(wrapper, FallbackTTSEngine)
        self.assertFalse(wrapper.degraded)
        self.assertIs(wrapper.active_engine, engines["http"])

    def test_fallback_disabled_keeps_bare_engine(self) -> None:
        engines = {"http": FakeEngine("http")}
        config = TTSConfig(
            engine="http",
            ref_audio_path="D:/voices/ref.wav",
            prompt_text="逐字稿。",
            fallback_enabled=False,
        )
        engine = self.build_app(config, engines).tts()
        self.assertIs(engine, engines["http"])  # 明确关闭降级 → 不包装

    def test_non_http_engine_is_never_wrapped(self) -> None:
        engines = {"sapi": FakeEngine("sapi")}
        config = TTSConfig(engine="sapi")
        engine = self.build_app(config, engines).tts()
        self.assertIs(engine, engines["sapi"])


if __name__ == "__main__":
    unittest.main()
