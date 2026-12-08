"""启动准备与降级编排测试（ticket B3，`docs/spec/tts-gsv.md`）。

票面验收：「把外部服务关掉，Web 仍能启动并完成一轮对话」；实现决策：
「启动预热失败**不阻塞** Web 服务启动，只标记为未就绪并回退」。

`server.main()` 的准备阶段被抽成 `server.prepare()`（可测、不 `serve_forever`）：

1. 托管 GSV（仅 engine=http 且 gsv_autostart；缺参考音频不拉起，直接降级）；
   托管器异常/失败 **不抛**，只把降级包装切到 SAPI 并记警告；
2. 组合根 `app()`；
3. `warmup()` 整体兜底（`voice_app.warmup` 自身已按 ASR/TTS 分段容错）；
4. `timbre.warmup` 容错；
5. 返回 `PrepareResult`（app/config/supervisor/warmup/warnings），`main()` 打印
   警告、`serve_forever()`，退出时 `supervisor.stop()`。

测试用 fake app / fake 引擎 / fake 托管器，不加载模型、不占端口、不跑 HTTP。
"""

from __future__ import annotations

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

import server  # noqa: E402
import voice_app  # noqa: E402
from voxdesk_tts import FallbackTTSEngine, TTSConfig  # noqa: E402


def write_wav(path: Path, *, rate: int = 48000) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(rate)
        wav_file.writeframes(b"\x00\x00" * max(1, rate // 100))


class FakeEngine:
    def __init__(self, name: str = "http", *, error: Exception | None = None) -> None:
        self.name = name
        self.error = error
        self.calls: list[str] = []

    @property
    def signature(self) -> str:
        return f"{self.name}|fake"

    @property
    def loaded(self) -> bool:
        return False

    def voices(self):
        return []

    def synth(self, text: str, out_path) -> None:
        self.calls.append(text)
        if self.error is not None:
            raise self.error
        write_wav(Path(out_path))


class FakeApp:
    """只实现 prepare/main 用到的面：tts() 与 warmup()。"""

    def __init__(
        self,
        engine,
        *,
        warmup_result: dict | None = None,
        warmup_error: Exception | None = None,
        warmup_hook=None,
    ) -> None:
        self.engine = engine
        self.warmup_result = (
            warmup_result
            if warmup_result is not None
            else {"asr_ms": 1.0, "tts_ms": 2.0, "asr_error": None, "tts_error": None}
        )
        self.warmup_error = warmup_error
        self.warmup_hook = warmup_hook
        self.warmup_calls = 0

    def tts(self):
        return self.engine

    def warmup(self) -> dict:
        self.warmup_calls += 1
        if self.warmup_hook is not None:
            self.warmup_hook()
        if self.warmup_error is not None:
            raise self.warmup_error
        return dict(self.warmup_result)


class FakeSupervisor:
    def __init__(
        self,
        *,
        start_state: str = "running",
        start_error: Exception | None = None,
        last_error: str | None = None,
    ) -> None:
        self.start_state = start_state
        self.start_error = start_error
        self.last_error = last_error
        self.start_calls = 0
        self.stop_calls = 0

    def start(self) -> str:
        self.start_calls += 1
        if self.start_error is not None:
            raise self.start_error
        return self.start_state

    def status(self) -> dict:
        return {
            "state": self.start_state,
            "pid": None,
            "port": 9880,
            "restarts": 0,
            "last_error": self.last_error,
            "log_tail": "",
        }

    def stop(self) -> None:
        self.stop_calls += 1


class PrepareCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name)
        self.out = base / "out"
        self.out.mkdir()
        out_patch = mock.patch.object(voice_app.paths, "OUT_DIR", self.out)
        out_patch.start()
        self.addCleanup(out_patch.stop)
        timbre_patch = mock.patch.object(server.timbre, "warmup", autospec=True)
        self.timbre_warmup = timbre_patch.start()
        self.addCleanup(timbre_patch.stop)

    def make_engine(self, *, degraded: bool = False) -> tuple:
        wrapper = FallbackTTSEngine(
            FakeEngine("http"), FakeEngine("sapi"), degraded=degraded
        )
        return wrapper, wrapper.primary, wrapper.fallback

    def build(self, config: TTSConfig, app: FakeApp, **kwargs) -> tuple[object, list]:
        started: list = []

        def app_factory(cfg, supervisor):
            started.append(supervisor)
            return app

        result = server.prepare(config=config, app_factory=app_factory, **kwargs)
        return result, started


class PrepareWarmupTests(PrepareCase):
    def test_warmup_exception_does_not_block_and_degrades_to_sapi(self) -> None:
        wrapper, _primary, fallback = self.make_engine()
        app = FakeApp(wrapper, warmup_error=RuntimeError("asr boom"))
        cfg = TTSConfig(engine="sapi")  # 无托管器，专测预热兜底

        result, _ = self.build(cfg, app)

        self.assertIs(result.app, app)
        self.assertEqual(app.warmup_calls, 1)
        self.assertIsNone(result.warmup)
        self.assertIsNone(result.supervisor)
        self.assertTrue(any("预热失败" in warning for warning in result.warnings))
        self.assertTrue(wrapper.degraded)  # 预热抛异常也标记降级（有包装器时）
        self.assertIn("预热", wrapper.fallback_reason or "")
        self.assertIs(wrapper.active_engine, fallback)

    def test_tts_warmup_error_returns_without_raising(self) -> None:
        wrapper, primary, fallback = self.make_engine()
        app = FakeApp(
            wrapper,
            warmup_result={
                "asr_ms": 5.0,
                "tts_ms": 0.0,
                "asr_error": None,
                "tts_error": "RuntimeError: http down",
            },
        )
        cfg = TTSConfig(engine="sapi")

        result, _ = self.build(cfg, app)

        self.assertEqual(result.warmup["asr_ms"], 5.0)  # 预热结果原样返回
        self.assertTrue(wrapper.degraded)
        self.assertIn("http down", wrapper.fallback_reason or "")
        self.assertTrue(any("TTS 预热失败" in warning for warning in result.warnings))

    def test_asr_warmup_error_is_warned_but_tts_still_warms(self) -> None:
        wrapper, primary, _fallback = self.make_engine()
        app = FakeApp(
            wrapper,
            warmup_result={
                "asr_ms": 0.0,
                "tts_ms": 7.0,
                "asr_error": "FileNotFoundError: asr model",
                "tts_error": None,
            },
        )
        cfg = TTSConfig(engine="sapi")

        result, _ = self.build(cfg, app)

        self.assertFalse(wrapper.degraded)  # ASR 失败不该误伤 TTS
        self.assertEqual(result.warmup["tts_ms"], 7.0)
        self.assertTrue(any("ASR 预热失败" in warning for warning in result.warnings))
        self.timbre_warmup.assert_called_once()

    def test_warmup_internal_degradation_is_warned(self) -> None:
        # FallbackTTSEngine 在预热时内部从 primary 切到 fallback：warmup 不抛、
        # tts_error 也为空（fallback 成功了），组合根必须从 engine 状态察觉并告警。
        wrapper, _primary, _fallback = self.make_engine()
        app = FakeApp(
            wrapper,
            warmup_hook=lambda: wrapper.degrade("主引擎 http 不可用（模拟）"),
        )
        cfg = TTSConfig(engine="sapi")

        result, _ = self.build(cfg, app)

        self.assertTrue(wrapper.degraded)
        self.assertEqual(result.warmup["tts_error"], None)  # 包装器已兜住
        self.assertTrue(
            any("降级" in warning for warning in result.warnings),
            result.warnings,
        )
        self.assertTrue(
            any("模拟" in warning for warning in result.warnings),
            result.warnings,
        )


class PrepareSupervisorTests(PrepareCase):
    def http_config(self) -> TTSConfig:
        return TTSConfig(
            engine="http",
            ref_audio_path="D:/voices/ref.wav",
            prompt_text="参考音频的逐字稿。",
        )

    def test_supervisor_start_raises_does_not_block_and_degrades(self) -> None:
        wrapper, _primary, _fallback = self.make_engine()
        app = FakeApp(wrapper)
        supervisor = FakeSupervisor(start_error=RuntimeError("spawn boom"))
        cfg = self.http_config()

        result, started = self.build(
            cfg,
            app,
            supervisor_factory=lambda cfg: supervisor,
        )

        self.assertIs(result.app, app)
        self.assertEqual(supervisor.start_calls, 1)
        self.assertGreaterEqual(supervisor.stop_calls, 1)  # 异常后收拾残局
        self.assertIsNone(result.supervisor)  # 不安置一个坏托管器
        self.assertTrue(wrapper.degraded)
        self.assertIn("spawn boom", wrapper.fallback_reason or "")
        self.assertTrue(any("GSV" in warning for warning in result.warnings))

    def test_supervisor_failed_state_degrades_with_status_reason(self) -> None:
        wrapper, _primary, _fallback = self.make_engine()
        app = FakeApp(wrapper)
        supervisor = FakeSupervisor(
            start_state="failed", last_error="端口 9880 已被占用"
        )
        cfg = self.http_config()

        result, started = self.build(cfg, app, supervisor_factory=lambda cfg: supervisor)

        self.assertIs(result.supervisor, supervisor)
        self.assertEqual(started, [supervisor])  # 组合根拿到同一托管器（health 用）
        self.assertTrue(wrapper.degraded)
        self.assertIn("端口 9880", wrapper.fallback_reason or "")
        self.assertTrue(any("托管失败" in warning for warning in result.warnings))

    def test_not_ready_skips_gsv_start_and_marks_degraded(self) -> None:
        wrapper, primary, _fallback = self.make_engine(degraded=True)
        app = FakeApp(wrapper)
        cfg = TTSConfig(engine="http")  # 缺参考音频：M1 现状

        # 默认 supervisor_factory = 真 GSVSupervisor；未就绪时 start() 直接
        # disabled，不探端口、不 spawn（不会占 60s 冷启动）。
        result, _ = self.build(cfg, app)

        self.assertIsNotNone(result.supervisor)
        status = result.supervisor.status()
        self.assertEqual(status["state"], "disabled")
        self.assertIn("参考音频", status["last_error"])
        self.assertEqual(primary.calls, [])  # 未就绪：不该有任何 HTTP 尝试
        self.assertTrue(wrapper.degraded)  # 组合根初始降级（app() 负责）
        self.assertTrue(
            any("参考音频" in warning for warning in result.warnings)
        )

    def test_autostart_off_warns_and_constructs_no_supervisor(self) -> None:
        wrapper, _primary, _fallback = self.make_engine(degraded=True)
        app = FakeApp(wrapper)
        cfg = TTSConfig(
            engine="http",
            ref_audio_path="D:/voices/ref.wav",
            prompt_text="逐字稿。",
            gsv_autostart=False,
        )

        result, _ = self.build(cfg, app)

        self.assertIsNone(result.supervisor)
        self.assertTrue(any("autostart" in warning for warning in result.warnings))


class MainLifecycleTests(unittest.TestCase):
    """main()：serve_forever 前后不抛；退出/异常时都 stop 托管器。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.supervisor = FakeSupervisor()
        self.app = FakeApp(FakeEngine("sapi"))
        self.prepared = server.PrepareResult(
            app=self.app,
            config=TTSConfig(engine="sapi"),
            supervisor=self.supervisor,
            warmup={"asr_ms": 1.0, "tts_ms": 2.0, "asr_error": None, "tts_error": None},
            warnings=["示例警告"],
        )
        patches = [
            mock.patch.object(server, "prepare", return_value=self.prepared),
            # --no-call：单测不绑真实通话 WS 端口（开发机上 8801 常被运行中的实例占着）。
            mock.patch.object(server.sys, "argv", ["server.py", "--no-call"]),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def run_main(self, httpd) -> int:
        with mock.patch.object(server, "ThreadingHTTPServer", return_value=httpd):
            return server.main()

    def test_main_serves_forever_and_stops_supervisor_on_exit(self) -> None:
        httpd = mock.Mock()
        self.assertEqual(self.run_main(httpd), 0)
        httpd.serve_forever.assert_called_once_with()
        self.assertEqual(self.supervisor.stop_calls, 1)

    def test_main_stops_supervisor_even_when_serve_forever_crashes(self) -> None:
        httpd = mock.Mock()
        httpd.serve_forever.side_effect = KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.run_main(httpd)
        self.assertEqual(self.supervisor.stop_calls, 1)


class WarmupResilienceTests(unittest.TestCase):
    """voice_app.warmup：ASR/TTS 单点失败互不连累、不抛出（B3）。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name)
        self.out = base / "out"
        self.out.mkdir()
        self._patch = mock.patch.object(voice_app.paths, "OUT_DIR", self.out)
        self._patch.start()
        self.addCleanup(self._patch.stop)
        import store

        self.store = store.ConversationStore(base / "chats", base / "archive")

    def make_app(self, *, tts, asr) -> voice_app.VoiceApp:
        app = voice_app.VoiceApp(tts_engine=tts, asr_provider=asr)
        app.store = self.store
        return app

    class BrokenASR:
        def load(self) -> None:
            raise FileNotFoundError("asr model missing")

        def transcribe(self, raw):  # noqa: ANN001
            raise AssertionError("不该被调用")

    class SilentASR:
        def load(self) -> None:
            pass

        def transcribe(self, raw):  # noqa: ANN001
            raise AssertionError("不该被调用")

    def test_asr_failure_does_not_prevent_tts_warmup(self) -> None:
        tts = FakeEngine("sapi")
        app = self.make_app(tts=tts, asr=self.BrokenASR())

        warm = app.warmup()  # 不抛

        self.assertIn("asr model missing", warm["asr_error"] or "")
        self.assertIsNone(warm["tts_error"])
        self.assertEqual(tts.calls, ["你好"])  # TTS 仍预热了

    def test_tts_failure_does_not_raise(self) -> None:
        tts = FakeEngine("http", error=RuntimeError("http down"))
        app = self.make_app(tts=tts, asr=self.SilentASR())

        warm = app.warmup()  # 不抛

        self.assertIsNone(warm["asr_error"])
        self.assertIn("http down", warm["tts_error"] or "")
        self.assertEqual(tts.calls, ["你好"])


if __name__ == "__main__":
    unittest.main()
