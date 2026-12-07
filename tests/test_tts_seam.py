"""TTS seam 测试（ticket 02 expand）：编排经 `TTSEngine` Protocol 调用。

测试面 = 接口（ADR-0012）：FakeTTS（silent WAV、记 signature）跨 seam 注入，
验证 synth_wav 只依赖 `signature`/`voices()`/`synth(text, out_path)`，
`_tts_lock` 留在 voice_app 串行化非线程安全引擎，WAV 边界（只产文件不播）。
ticket 05 contract：懒工厂已删——未注入 → NullTTS fail-fast
（ProviderNotConfigured），模块级 set_tts 是 AvatarSink 式注入点。
code-review 修复：tts_loaded 反映模型常驻态（adapter 可选 `loaded` 能力，
与 asr_loaded 对称；Piper 懒加载 / SAPI 构造即就绪），见 LoadedStatusTests。

stdlib unittest + 临时目录（仿 test_kb / test_memory prior art），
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
import wave
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
for candidate in (str(ROOT), str(ROOT / "audio" / "src"), str(ROOT / "tts" / "src")):
    if candidate not in sys.path:
        sys.path.insert(0, candidate)

import providers  # noqa: E402
import store  # noqa: E402
import voice_app  # noqa: E402
from providers import NullTTS, ProviderNotConfigured  # noqa: E402


class FakeTTS:
    """跨 seam 的 fake adapter：满足 `TTSEngine`（signature/voices/synth）。

    - synth 写**真 WAV**（24kHz 单声道 PCM16 静音 0.1s；采样率由引擎自报，
      不钉 22050——GSV v5 的采样率与 Piper 不同），记录调用；
    - signature 是 property，记录读取次数（缓存键行为可断言）；
    - synth 内 sleep + 进出标记，检测调用方是否串行化（_tts_lock 不变式）。
    """

    def __init__(self) -> None:
        self.calls: list[tuple[str, Path]] = []
        self.signature_reads = 0
        self.error: Exception | None = None
        self.overlaps = 0
        self._in_synth = False

    @property
    def signature(self) -> str:
        self.signature_reads += 1
        return "fake|silent|rate=0"

    def voices(self) -> list[str]:
        return ["fake-silent  [zh-CN · ONNX]"]

    def synth(self, text: str, out_path) -> None:
        if self._in_synth:
            self.overlaps += 1
        self._in_synth = True
        try:
            self.calls.append((text, Path(out_path)))
            if self.error is not None:
                raise self.error
            time.sleep(0.01)  # 给并发重叠留出窗口
            out = Path(out_path)
            out.parent.mkdir(parents=True, exist_ok=True)
            with wave.open(str(out), "wb") as wav_file:
                wav_file.setnchannels(1)
                wav_file.setsampwidth(2)
                wav_file.setframerate(24000)
                wav_file.writeframes(b"\x00\x00" * 2400)  # 0.1s 静音
        finally:
            self._in_synth = False


class SeamCase(unittest.TestCase):
    """每个用例：临时 store/out 目录 + 经 seam 注入的 FakeTTS。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        self.out = base / "out"
        self.out.mkdir()
        self.tts = FakeTTS()
        self._patch = mock.patch.object(voice_app.paths, "OUT_DIR", self.out)
        self._patch.start()
        self.app = voice_app.VoiceApp(tts_engine=self.tts)
        self.app.store = store.ConversationStore(base / "chats", base / "archive")

    def tearDown(self) -> None:
        self._patch.stop()
        self._tmp.cleanup()


class SynthThroughSeamTests(SeamCase):
    def test_synth_wav_uses_injected_engine_and_returns_wav_path(self) -> None:
        name, ms = self.app.synth_wav("**你好**`世界`")
        self.assertEqual(len(self.tts.calls), 1)
        spoken, path = self.tts.calls[0]
        self.assertEqual(spoken, "你好世界")  # clean_for_tts 在编排侧
        self.assertEqual(name, path.name)
        self.assertTrue(name.endswith(".wav"))
        self.assertEqual(path.parent, self.out)
        self.assertTrue(path.exists())
        self.assertGreaterEqual(ms, 0.0)
        # WAV 边界：产物是合法 WAV 文件（服务端只返回路径，不播放）。
        # 契约放宽（B1，用户批准）：采样率由引擎自报，下游只校验"有效可播放"，
        # 不钉 22050（Piper）——GSV v5 自报的采样率不同。
        with wave.open(str(path), "rb") as wav_file:
            self.assertEqual(wav_file.getnchannels(), 1)
            self.assertEqual(wav_file.getsampwidth(), 2)
            self.assertGreater(wav_file.getframerate(), 0)
            self.assertGreater(wav_file.getnframes(), 0)

    def test_injected_engine_used_and_no_concrete_piper_import(self) -> None:
        # contract（ticket 05）：voice_app 不再 import 具体 PiperEngine
        self.assertFalse(hasattr(voice_app, "PiperEngine"))
        self.app.synth_wav("你好")
        self.assertIs(self.app.tts(), self.tts)

    def test_signature_exposed_and_stable_through_seam(self) -> None:
        engine = self.app.tts()
        first = engine.signature
        self.assertEqual(first, "fake|silent|rate=0")
        self.assertEqual(engine.signature, first)  # 缓存键稳定
        self.assertGreaterEqual(self.tts.signature_reads, 2)
        self.app.synth_wav("你好")
        self.assertEqual(engine.signature, first)  # synth 不改 signature

    def test_voices_available_through_seam(self) -> None:
        # voices() 保留在 seam 上（/voice 端点调用方），不被窄化掉
        self.assertEqual(self.app.tts().voices(), ["fake-silent  [zh-CN · ONNX]"])

    def test_unspeakable_text_raises_before_engine(self) -> None:
        with self.assertRaises(ValueError):
            self.app.synth_wav("```code only```")
        self.assertEqual(self.tts.calls, [])

    def test_engine_error_propagates_to_caller(self) -> None:
        self.tts.error = RuntimeError("engine down")
        with self.assertRaises(RuntimeError):
            self.app.synth_wav("你好")
        # chat 层"TTS 失败不丢文本"由 test_chat_orchestration 覆盖


class SerializationTests(SeamCase):
    def test_tts_lock_serializes_concurrent_synth_wav(self) -> None:
        # 不变式：引擎非线程安全，调用方（voice_app._tts_lock）串行化
        errors: list[Exception] = []

        def worker(i: int) -> None:
            try:
                self.app.synth_wav(f"第{i}句")
            except Exception as exc:  # noqa: BLE001 - 收集线程内失败
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)
        self.assertEqual(errors, [])
        self.assertEqual(self.tts.overlaps, 0)  # 无重叠进入 synth
        self.assertEqual(len(self.tts.calls), 8)
        self.assertEqual(len(list(self.out.glob("*.wav"))), 8)


class NullAndModuleSetterTests(unittest.TestCase):
    """contract（ticket 05）：未注入 → NullTTS fail-fast；模块 setter 注入。"""

    def test_uninjected_tts_fails_fast(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            with mock.patch.object(voice_app.paths, "OUT_DIR", base / "out"):
                app = voice_app.VoiceApp()  # 不注入 → NullTTS（不再懒构造 Piper）
                app.store = store.ConversationStore(base / "chats", base / "archive")
                self.assertIsInstance(app.tts(), NullTTS)
                self.assertFalse(app.status()["tts_loaded"])
                with self.assertRaises(ProviderNotConfigured):
                    app.synth_wav("你好")

    def test_module_setter_follows_avatar_sink_pattern(self) -> None:
        original = providers.get_tts()
        self.assertIsInstance(original, NullTTS)
        fake = FakeTTS()
        try:
            providers.set_tts(fake)
            self.assertIs(providers.get_tts(), fake)
            with tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                out = base / "out"
                out.mkdir()
                with mock.patch.object(voice_app.paths, "OUT_DIR", out):
                    app = voice_app.VoiceApp()  # 构造器不注入 → 模块 getter
                    app.store = store.ConversationStore(base / "chats", base / "archive")
                    self.assertIs(app.tts(), fake)
                    name, _ms = app.synth_wav("你好")
                    self.assertTrue((out / name).exists())
        finally:
            providers.set_tts(original)


class CompositionRootTests(unittest.TestCase):
    """组合根契约：构造 adapter 不加载模型；引擎由配置选择（B2 契约变更）。

    B2 前这里钉死 `make_engine("piper", model=PIPER_MODEL, warmup=False)`；
    现在引擎选择来自 `TTSConfig`（默认 http=GSV 参考音色），组合根把整份配置
    交给 `make_engine`，仍保持 warmup=False 的"构造不加载模型"时序。
    B3 起 http 引擎默认包 `FallbackTTSEngine` 并额外按同一工厂造 sapi 备用引擎
    （缺参考音频时包装器初始降级）——这是计划内的组合根契约变更。
    """

    def test_app_constructs_engine_from_config(self) -> None:
        import server
        from voxdesk_tts import FallbackTTSEngine, TTSConfig

        fake = FakeTTS()
        cfg = TTSConfig(engine="http")
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            with mock.patch.object(server, "APP", None), mock.patch.object(
                server, "load_config", return_value=cfg
            ), mock.patch.object(
                server, "make_engine", return_value=fake
            ) as factory, mock.patch.object(
                server.paths, "EVENTS_DB", base / "events.db"
            ), mock.patch.object(
                server.paths, "CHATS_DIR", base / "chats"
            ), mock.patch.object(server.paths, "ARCHIVE_DIR", base / "archive"):
                app = server.app()
                factory.assert_any_call(cfg.engine, config=cfg, warmup=False)
                factory.assert_any_call("sapi", config=cfg, warmup=False)
                engine = app.tts()
                self.assertIsInstance(engine, FallbackTTSEngine)
                self.assertIs(engine.primary, fake)
                self.assertTrue(engine.degraded)  # 缺参考音频 → 初始降级（B3）
                app.events().close()  # A1：组合根注入的事件库（临时路径）


class LoadedStatusTests(unittest.TestCase):
    """tts_loaded = 模型是否已常驻（API.md §2.1，code-review 修复）。

    构造 ≠ 加载：make_engine(warmup=False) 构造后 / 缺模型加载失败后
    status()["tts_loaded"] 必须 False；warmup 成功加载后才 True。
    与 asr_loaded 对称：读 adapter 可选 `loaded` 能力（duck-typed），
    构造器注入与模块 setter 注入都生效。不接真模型（piper 用替身模块）。
    """

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        self.out = base / "out"
        self.out.mkdir()
        self._patch = mock.patch.object(voice_app.paths, "OUT_DIR", self.out)
        self._patch.start()
        self.base = base

    def tearDown(self) -> None:
        self._patch.stop()
        self._tmp.cleanup()

    def _app(self, engine) -> voice_app.VoiceApp:
        app = voice_app.VoiceApp(tts_engine=engine)
        app.store = store.ConversationStore(self.base / "chats", self.base / "archive")
        return app

    def _fake_piper(self):
        """替身 piper 模块：PiperVoice.load 返回哨兵，不接真模型。"""
        import types

        module = types.ModuleType("piper")
        module.PiperVoice = mock.Mock()
        module.PiperVoice.load.return_value = object()
        return module

    def test_missing_model_constructed_but_not_loaded_status_false(self) -> None:
        from voxdesk_tts import PiperEngine

        engine = PiperEngine(self.base / "no-such-model.onnx", warmup=False)
        app = self._app(engine)
        self.assertFalse(engine.loaded)  # 构造 ≠ 常驻
        self.assertFalse(app.status()["tts_loaded"])
        with self.assertRaises(FileNotFoundError):
            engine.warmup()  # 缺模型：加载失败只在 warmup
        self.assertFalse(engine.loaded)
        self.assertFalse(app.status()["tts_loaded"])  # 失败后仍 False，无假阳性

    def test_warmup_success_flips_loaded_and_status_true(self) -> None:
        from voxdesk_tts import PiperEngine

        model = self.base / "fake-model.onnx"
        model.write_bytes(b"fake")  # 只过 exists() 检查；load 用替身
        engine = PiperEngine(model, warmup=False)
        app = self._app(engine)
        self.assertFalse(app.status()["tts_loaded"])  # warmup 前
        with mock.patch.dict(sys.modules, {"piper": self._fake_piper()}):
            engine.warmup()
        self.assertTrue(engine.loaded)
        self.assertTrue(app.status()["tts_loaded"])  # 成功加载后常驻

    def test_sapi_ready_at_construction_status_true(self) -> None:
        from voxdesk_tts import SapiEngine

        engine = SapiEngine()  # 系统组件，零模型，构造即就绪
        self.assertTrue(engine.loaded)
        self.assertTrue(self._app(engine).status()["tts_loaded"])

    def test_module_setter_injection_reflects_loaded_symmetrically(self) -> None:
        from voxdesk_tts import PiperEngine

        model = self.base / "fake-model.onnx"
        model.write_bytes(b"fake")
        engine = PiperEngine(model, warmup=False)
        original = providers.get_tts()
        try:
            providers.set_tts(engine)
            app = voice_app.VoiceApp()  # 构造器不注入 → 模块 getter
            app.store = store.ConversationStore(self.base / "chats", self.base / "archive")
            self.assertFalse(app.status()["tts_loaded"])
            with mock.patch.dict(sys.modules, {"piper": self._fake_piper()}):
                engine.warmup()
            self.assertTrue(app.status()["tts_loaded"])
        finally:
            providers.set_tts(original)

    def test_engine_without_loaded_capability_reports_false(self) -> None:
        # loaded 是可选能力（不进 Protocol）：无此能力的 adapter 记 False
        app = self._app(FakeTTS())
        self.assertFalse(hasattr(app.tts(), "loaded"))
        self.assertFalse(app.status()["tts_loaded"])


if __name__ == "__main__":
    unittest.main()