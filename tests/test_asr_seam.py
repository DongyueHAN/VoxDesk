"""ASR seam 测试（ticket 03 expand）：编排经 `ASRProvider` Protocol 调用。

测试面 = 接口（ADR-0012）：FakeASR（scripted Transcript、断言 16k mono
PCM16 入口）跨 seam 注入，验证 transcribe 只依赖 `transcribe(bytes) ->
Transcript`；SherpaASR adapter 的奇数长截尾对齐（API.md §2.3，不报错）+
空/太短/太长守卫（0.1–30s → ASRError，是 ValueError，server 400 映射
保留）、解码（float32/32768）、`_asr_lock`
串行化（已移入 adapter）、懒加载时序（构造不加载，首次 transcribe/load
才构造引擎；缺模型只在加载时报错）与组合根注入。
ticket 05 contract：懒兜底已删——未注入 → NullASR fail-fast
（ProviderNotConfigured），模块级 set_asr 是 AvatarSink 式注入点。

stdlib unittest + 临时目录（仿 test_tts_seam prior art），
不接真模型、不发网络请求。

跑法（仓库根）：
    & 'D:\\VoxDesk\\demo\\.venv\\Scripts\\python.exe' -m unittest discover -s tests -v
"""

from __future__ import annotations

import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
for candidate in (str(ROOT), str(ROOT / "audio" / "src"), str(ROOT / "tts" / "src")):
    if candidate not in sys.path:
        sys.path.insert(0, candidate)

import providers  # noqa: E402
import store  # noqa: E402
import voice_app  # noqa: E402
from providers import (  # noqa: E402
    ASRError,
    NullASR,
    ProviderNotConfigured,
    SherpaASR,
    Transcript,
)
from voxdesk_audio import ASRResult  # noqa: E402

PCM_1S = b"\x00\x00" * 1600  # 1s 16k 单声道 PCM16 静音 = 3200 bytes


class FakeASR:
    """跨 seam 的 fake adapter：scripted Transcript，记录原始 bytes。

    断言 16k mono PCM16 入口（偶数字节长、0.1–30s @16k）；
    `load()`/`loaded` 是 adapter 可选生命周期能力（warmup/health 用）。
    """

    def __init__(self, transcript: Transcript | None = None) -> None:
        self.calls: list[bytes] = []
        self.transcript = transcript or Transcript(
            text="你好", audio_s=1.0, first_char_ms=42.0, total_ms=123.4
        )
        self.error: Exception | None = None
        self.loads = 0
        self.loaded = False

    def load(self) -> None:
        self.loads += 1
        self.loaded = True

    def transcribe(self, pcm16: bytes) -> Transcript:
        if len(pcm16) % 2:
            raise AssertionError("入口必须是偶数字节长（16k mono PCM16）")
        if not (3200 <= len(pcm16) <= 960000):
            raise AssertionError("入口音频必须在 0.1–30s @16k mono 范围")
        self.calls.append(bytes(pcm16))
        if self.error is not None:
            raise self.error
        return self.transcript


class FakeEngine:
    """替身 StreamingASR：记录 float32 样本；sleep + 进出标记检测并发重叠。"""

    def __init__(self, result: ASRResult | None = None) -> None:
        self.calls = []
        self.overlaps = 0
        self._in_transcribe = False
        self.result = result or ASRResult(
            text="你好", audio_s=1.0, first_char_ms=42.0, total_ms=99.0, chunks=10
        )

    def transcribe(self, samples, chunk_ms=100, tail_pad_ms=500) -> ASRResult:
        if self._in_transcribe:
            self.overlaps += 1
        self._in_transcribe = True
        try:
            import numpy as np

            self.calls.append(np.asarray(samples).copy())
            time.sleep(0.01)  # 给并发重叠留出窗口
            return self.result
        finally:
            self._in_transcribe = False


class FakeTTS:
    """warmup 用最小 TTSEngine 替身：synth 写假 WAV。"""

    signature = "fake|asr-seam|rate=0"

    def voices(self) -> list[str]:
        return ["fake-voice"]

    def synth(self, text: str, out_path) -> None:
        Path(out_path).write_bytes(b"RIFF-fake-wav")


class SeamCase(unittest.TestCase):
    """每个用例：临时 store/out 目录 + 经 seam 注入的 FakeASR。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        self.out = base / "out"
        self.out.mkdir()
        self.asr = FakeASR()
        self._patch = mock.patch.object(voice_app.paths, "OUT_DIR", self.out)
        self._patch.start()
        self.app = voice_app.VoiceApp(tts_engine=FakeTTS(), asr_provider=self.asr)
        self.app.store = store.ConversationStore(base / "chats", base / "archive")

    def tearDown(self) -> None:
        self._patch.stop()
        self._tmp.cleanup()


class TranscribeThroughSeamTests(SeamCase):
    def test_response_dict_shape_and_rounding_unchanged(self) -> None:
        self.asr.transcript = Transcript(
            text="  你好世界  ", audio_s=1.23456, first_char_ms=42.567, total_ms=123.456
        )
        result = self.app.transcribe(PCM_1S)
        self.assertEqual(set(result), {"text", "asr_ms", "first_char_ms", "audio_s"})
        self.assertEqual(result["text"], "你好世界")  # strip 在编排出响应时
        self.assertEqual(result["asr_ms"], 123.5)
        self.assertEqual(result["first_char_ms"], 42.6)
        self.assertEqual(result["audio_s"], 1.23)

    def test_first_char_none_passes_through(self) -> None:
        self.asr.transcript = Transcript(
            text="你好", audio_s=1.0, first_char_ms=None, total_ms=10.0
        )
        result = self.app.transcribe(PCM_1S)
        self.assertIsNone(result["first_char_ms"])

    def test_raw_bytes_reach_provider_unchanged(self) -> None:
        pcm = b"\x01\x02" * 1600
        self.app.transcribe(pcm)
        self.assertEqual(self.asr.calls, [pcm])  # 编排不再解码/截断

    def test_injected_provider_used_and_no_concrete_streaming_asr_import(self) -> None:
        # contract（ticket 05）：voice_app 不再 import 具体 StreamingASR
        self.assertFalse(hasattr(voice_app, "StreamingASR"))
        self.app.transcribe(PCM_1S)
        self.assertIs(self.app.asr(), self.asr)

    def test_asr_error_is_value_error_keeps_server_400_mapping(self) -> None:
        self.asr.error = ASRError("音频太短（至少 0.1 秒）")
        with self.assertRaises(ValueError):
            self.app.transcribe(PCM_1S)

    def test_warmup_loads_via_adapter_and_health_reflects_loaded(self) -> None:
        self.assertFalse(self.app.status()["asr_loaded"])
        warm = self.app.warmup()
        self.assertEqual(self.asr.loads, 1)
        self.assertGreaterEqual(warm["asr_ms"], 0.0)
        self.assertTrue(self.app.status()["asr_loaded"])

    def test_provider_without_load_capability_still_warms_up(self) -> None:
        class Bare:
            def transcribe(self, pcm16: bytes) -> Transcript:
                return Transcript(text="ok", audio_s=1.0, first_char_ms=None, total_ms=1.0)

        app = voice_app.VoiceApp(tts_engine=FakeTTS(), asr_provider=Bare())
        app.store = self.app.store
        warm = app.warmup()  # 无 load() 不崩；无 loaded 能力 → asr_loaded False
        self.assertGreaterEqual(warm["asr_ms"], 0.0)
        self.assertFalse(app.status()["asr_loaded"])


class SherpaGuardTests(unittest.TestCase):
    """守卫在 adapter：坏输入拒绝于引擎构造之前（ASRError 是 ValueError）。"""

    def setUp(self) -> None:
        self.engine = FakeEngine()
        self.factory_calls = 0

        def factory():
            self.factory_calls += 1
            return self.engine

        self.asr = SherpaASR(engine_factory=factory)

    def assert_guard(self, raw: bytes, message: str) -> None:
        with self.assertRaises(ASRError) as ctx:
            self.asr.transcribe(raw)
        self.assertIsInstance(ctx.exception, ValueError)  # server 400 映射保留
        self.assertIn(message, str(ctx.exception))
        self.assertEqual(self.factory_calls, 0)  # 守卫先于引擎构造
        self.assertEqual(self.engine.calls, [])

    def test_empty_rejected(self) -> None:
        self.assert_guard(b"", "没有收到音频数据")

    def test_odd_byte_length_truncated_not_rejected(self) -> None:
        # API.md §2.3（base 契约，code-review 修复恢复）：奇数长度截掉尾
        # 字节（int16 对齐），不报错；截断后再过 0.1–30s 守卫。
        raw = b"\x00\x00" * 1600 + b"\x7f"  # 3201 bytes：1s + 1 个奇数尾字节
        transcript = self.asr.transcribe(raw)
        self.assertIsInstance(transcript, Transcript)
        self.assertEqual(len(self.engine.calls), 1)
        samples = self.engine.calls[0]
        self.assertEqual(len(samples), 1600)  # 尾字节被截掉，偶数对齐进引擎
        self.assertEqual(samples.dtype.name, "float32")

    def test_odd_length_truncated_before_min_guard(self) -> None:
        # 截尾后不足 0.1s 仍按"太短"拒绝（守卫顺序与 base 一致：先截断后守卫）
        self.assert_guard(b"\x00" * 3199, "音频太短（至少 0.1 秒）")

    def test_too_short_rejected(self) -> None:
        self.assert_guard(b"\x00\x00" * 1599, "音频太短（至少 0.1 秒）")

    def test_too_long_rejected(self) -> None:
        self.assert_guard(b"\x00\x00" * (16000 * 30 + 1), "音频超过 30 秒")

    def test_boundaries_accepted(self) -> None:
        for raw in (b"\x00\x00" * 1600, b"\x00\x00" * (16000 * 30)):
            self.asr.transcribe(raw)
        self.assertEqual(len(self.engine.calls), 2)

    def test_decode_float32_over_32768_16k_mono(self) -> None:
        import numpy as np

        values = [0, 16384, -32768, 32767] * 400  # 1600 样本 = 1s @16k
        raw = np.asarray(values, dtype="<i2").tobytes()
        self.asr.transcribe(raw)
        samples = self.engine.calls[0]
        self.assertEqual(samples.dtype, np.float32)
        self.assertEqual(len(samples), len(raw) // 2)  # 16k mono：字节/2 = 样本
        np.testing.assert_allclose(samples, np.asarray(values, dtype=np.float32) / 32768.0)

    def test_asr_result_converted_to_transcript_with_wall_clock_total(self) -> None:
        transcript = self.asr.transcribe(PCM_1S)
        self.assertIsInstance(transcript, Transcript)
        self.assertEqual(transcript.text, "你好")
        self.assertEqual(transcript.audio_s, 1.0)
        self.assertEqual(transcript.first_char_ms, 42.0)
        # total_ms 是调用方墙钟（含锁等待），不是引擎内部 total_ms=99.0
        self.assertGreaterEqual(transcript.total_ms, 10.0)


class SherpaConcurrencyTests(unittest.TestCase):
    def test_asr_lock_serializes_concurrent_transcribe(self) -> None:
        engine = FakeEngine()
        asr = SherpaASR(engine_factory=lambda: engine)
        errors: list[Exception] = []

        def worker() -> None:
            try:
                asr.transcribe(PCM_1S)
            except Exception as exc:  # noqa: BLE001 - 收集线程内失败
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)
        self.assertEqual(errors, [])
        self.assertEqual(engine.overlaps, 0)  # _asr_lock 在 adapter 内串行化
        self.assertEqual(len(engine.calls), 8)

    def test_lazy_engine_constructed_once_under_concurrency(self) -> None:
        constructions = 0
        lock = threading.Lock()

        def factory():
            nonlocal constructions
            time.sleep(0.01)
            with lock:
                constructions += 1
            return FakeEngine()

        asr = SherpaASR(engine_factory=factory)
        threads = [threading.Thread(target=lambda: asr.transcribe(PCM_1S)) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)
        self.assertEqual(constructions, 1)


class SherpaLazyLoadTests(unittest.TestCase):
    """懒加载时序 = 原 voice_app.asr() 懒工厂：构造不加载，首次使用才加载。"""

    def test_construction_does_not_load(self) -> None:
        def factory():  # pragma: no cover - 触发即失败
            raise AssertionError("构造 SherpaASR 不应加载模型")

        asr = SherpaASR(engine_factory=factory)
        self.assertFalse(asr.loaded)

    def test_first_transcribe_loads_once_and_reuses(self) -> None:
        calls = 0
        engine = FakeEngine()

        def factory():
            nonlocal calls
            calls += 1
            return engine

        asr = SherpaASR(engine_factory=factory)
        asr.transcribe(PCM_1S)
        self.assertTrue(asr.loaded)
        asr.transcribe(PCM_1S)
        self.assertEqual(calls, 1)
        self.assertEqual(len(engine.calls), 2)

    def test_load_constructs_without_transcribing(self) -> None:
        engine = FakeEngine()
        asr = SherpaASR(engine_factory=lambda: engine)
        asr.load()
        self.assertTrue(asr.loaded)
        self.assertEqual(engine.calls, [])

    def test_missing_model_fails_only_at_load_not_construction(self) -> None:
        def factory():
            raise FileNotFoundError("找不到 ASR 模型目录")

        asr = SherpaASR(engine_factory=factory)  # 构造不 raise
        self.assertFalse(asr.loaded)
        with self.assertRaises(FileNotFoundError):
            asr.transcribe(PCM_1S)
        self.assertFalse(asr.loaded)
        with self.assertRaises(FileNotFoundError):
            asr.load()


class NullAndModuleSetterTests(unittest.TestCase):
    """contract（ticket 05）：未注入 → NullASR fail-fast；模块 setter 注入。"""

    def test_null_asr_fails_fast(self) -> None:
        with self.assertRaises(ProviderNotConfigured):
            NullASR().transcribe(PCM_1S)

    def test_uninjected_orchestration_fails_fast(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            with mock.patch.object(voice_app.paths, "OUT_DIR", base / "out"):
                app = voice_app.VoiceApp()  # 不注入 → NullASR（不再懒构造 SherpaASR）
                app.store = store.ConversationStore(base / "chats", base / "archive")
                self.assertIsInstance(app.asr(), NullASR)
                self.assertFalse(app.status()["asr_loaded"])
                with self.assertRaises(ProviderNotConfigured):
                    app.transcribe(PCM_1S)

    def test_module_setter_follows_avatar_sink_pattern(self) -> None:
        original = providers.get_asr()
        self.assertIsInstance(original, NullASR)
        fake = FakeASR()
        try:
            providers.set_asr(fake)
            self.assertIs(providers.get_asr(), fake)
            with tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                with mock.patch.object(voice_app.paths, "OUT_DIR", base / "out"):
                    app = voice_app.VoiceApp()  # 构造器不注入 → 模块 getter
                    app.store = store.ConversationStore(base / "chats", base / "archive")
                    result = app.transcribe(PCM_1S)
                    self.assertEqual(result["text"], "你好")
                    self.assertEqual(set(result), {"text", "asr_ms", "first_char_ms", "audio_s"})
                    self.assertEqual(len(fake.calls), 1)
        finally:
            providers.set_asr(original)


class CompositionRootTests(unittest.TestCase):
    """组合根契约：构造 adapter 不加载模型（保持原懒加载时序）。"""

    def test_app_injects_sherpa_asr_without_eager_load(self) -> None:
        import server

        fake = FakeASR()
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            with mock.patch.object(server, "APP", None), mock.patch.object(
                server, "make_engine", return_value=FakeTTS()
            ), mock.patch.object(server, "SherpaASR", return_value=fake) as cls, mock.patch.object(
                server.paths, "EVENTS_DB", base / "events.db"
            ), mock.patch.object(
                server.paths, "CHATS_DIR", base / "chats"
            ), mock.patch.object(server.paths, "ARCHIVE_DIR", base / "archive"):
                app = server.app()
                cls.assert_called_once_with(server.paths.ASR_MODEL_DIR)
                self.assertIs(app.asr(), fake)
                self.assertEqual(fake.loads, 0)  # 构造不加载
                self.assertFalse(app.status()["asr_loaded"])
                app.events().close()  # A1：组合根注入的事件库（临时路径）

    def test_missing_model_app_and_health_ok_failure_only_at_transcribe(self) -> None:
        import server

        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "no-such-model-dir"
            base = Path(tmp)
            with mock.patch.object(server, "APP", None), mock.patch.object(
                server, "make_engine", return_value=FakeTTS()
            ), mock.patch.object(server.paths, "ASR_MODEL_DIR", missing), mock.patch.object(
                server.paths, "EVENTS_DB", base / "events.db"
            ), mock.patch.object(
                server.paths, "CHATS_DIR", base / "chats"
            ), mock.patch.object(server.paths, "ARCHIVE_DIR", base / "archive"):
                app = server.app()  # 缺模型：构造不 raise
                status = app.status()
                self.assertTrue(status["ok"])
                self.assertFalse(status["asr_loaded"])  # 原语义：未加载
                with self.assertRaises(FileNotFoundError):
                    app.transcribe(PCM_1S)  # 加载失败只在首次识别
                self.assertFalse(app.status()["asr_loaded"])
                app.events().close()  # A1：组合根注入的事件库（临时路径）


if __name__ == "__main__":
    unittest.main()