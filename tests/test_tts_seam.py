"""TTS seam 测试（ticket 02 expand）：编排经 `TTSEngine` Protocol 调用。

测试面 = 接口（ADR-0012）：FakeTTS（silent WAV、记 signature）跨 seam 注入，
验证 synth_wav 只依赖 `signature`/`voices()`/`synth(text, out_path)`，
`_tts_lock` 留在 voice_app 串行化非线程安全引擎，WAV 边界（只产文件不播）。
ticket 05 contract：懒工厂已删——未注入 → NullTTS fail-fast
（ProviderNotConfigured），模块级 set_tts 是 AvatarSink 式注入点。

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

    - synth 写**真 WAV**（22.05kHz 单声道 PCM16 静音 0.1s），记录调用；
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
                wav_file.setframerate(22050)
                wav_file.writeframes(b"\x00\x00" * 2205)  # 0.1s 静音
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
        # WAV 边界：产物是合法 WAV 文件（服务端只返回路径，不播放）
        with wave.open(str(path), "rb") as wav_file:
            self.assertEqual(wav_file.getnchannels(), 1)
            self.assertEqual(wav_file.getsampwidth(), 2)
            self.assertEqual(wav_file.getframerate(), 22050)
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
    """组合根契约：构造 adapter 不加载模型（保持原懒加载时序）。"""

    def test_app_injects_engine_constructed_without_eager_load(self) -> None:
        import server

        fake = FakeTTS()
        with mock.patch.object(server, "APP", None), mock.patch.object(
            server, "make_engine", return_value=fake
        ) as factory:
            app = server.app()
            factory.assert_called_once_with(
                "piper", model=server.paths.PIPER_MODEL, warmup=False
            )
            self.assertIs(app.tts(), fake)


if __name__ == "__main__":
    unittest.main()