"""HttpEngine 契约测试：stdlib 假 GSV HTTP 服务（127.0.0.1:0），不接真模型。

钉住的契约（`docs/spec/tts-gsv.md` + ticket B1）：

- `POST {base_url}/tts`，JSON 字段按 GSV api_v2（text/text_lang/ref_audio_path/
  prompt_text/prompt_lang/text_split_method/batch_size/media_type/streaming_mode）；
- 200 的 wav 字节落盘为**有效 WAV**，采样率由引擎自报（不钉 22050）；
- 非 200 / 超时 / 连接拒绝 / 非 WAV 响应 → 清晰 `RuntimeError`（含状态码/原因）；
- **原子落盘**：失败不留半截文件，也不污染已有目标文件（`TTSService` 只判
  `wav.exists()`，半截文件会毒化缓存——handoff §4 已知坑）；
- `signature` 随服务地址 / 参考音频 / 提示文本 / 关键参数变化（换服务换音色
  必须换缓存键）。

真 GSV 未验证（用户尚未提供参考音频 wav + 逐字稿）；本测试不发外部网络请求。
"""

from __future__ import annotations

import io
import json
import socket
import sys
import tempfile
import threading
import time
import unittest
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for candidate in (str(ROOT), str(ROOT / "tts" / "src")):
    if candidate not in sys.path:
        sys.path.insert(0, candidate)

from voxdesk_tts import EngineVoice, HttpEngine  # noqa: E402

REF_AUDIO = "D:/voices/jingyuan.wav"  # 参考音频只作字符串标识，假服务不读盘
PROMPT_TEXT = "我是「罗浮」云骑将军景元。"
RATE = 24000  # 引擎自报采样率；故意不是 Piper 的 22050


def wav_bytes(rate: int = RATE, frames: int = RATE // 100) -> bytes:
    """造一段真 WAV（单声道 PCM16 静音 0.01s）。"""
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(rate)
        wav_file.writeframes(b"\x00\x00" * frames)
    return buffer.getvalue()


class _QuietServer(ThreadingHTTPServer):
    """超时用例里客户端先断开，抑制 handler 写回时的 traceback 噪音。"""

    daemon_threads = True

    def handle_error(self, request, client_address) -> None:  # noqa: ANN001
        pass


class FakeGSV:
    """可编程假 GSV：记录每个 POST /tts 的请求，按配置回响应。"""

    def __init__(
        self,
        status: int = 200,
        body: str | bytes | None = None,
        content_type: str = "audio/wav",
        delay: float = 0.0,
    ) -> None:
        self.requests: list[dict] = []
        self.paths: list[str] = []
        self.status = status
        self.body = wav_bytes() if body is None else body
        self.content_type = content_type
        self.delay = delay
        self._server = _QuietServer(("127.0.0.1", 0), self._make_handler())
        self._thread = threading.Thread(
            target=self._server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
        )

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._server.server_port}"

    def _make_handler(self) -> type[BaseHTTPRequestHandler]:
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802 - stdlib 命名
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length)
                fake.requests.append(json.loads(raw.decode("utf-8")))
                fake.paths.append(self.path)
                if fake.delay:
                    time.sleep(fake.delay)
                body = fake.body.encode("utf-8") if isinstance(fake.body, str) else fake.body
                self.send_response(fake.status)
                self.send_header("Content-Type", fake.content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args) -> None:  # noqa: ANN002
                pass

        return Handler

    def __enter__(self) -> FakeGSV:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2)


def make_engine(server: FakeGSV, **overrides) -> HttpEngine:
    kwargs: dict = dict(
        base_url=server.url,
        ref_audio_path=REF_AUDIO,
        prompt_text=PROMPT_TEXT,
        timeout=5.0,
    )
    kwargs.update(overrides)
    return HttpEngine(**kwargs)


class SynthContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.out_dir = Path(self._tmp.name) / "out"
        self.target = self.out_dir / "line.wav"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_posts_gsv_json_and_writes_valid_wav(self) -> None:
        with FakeGSV() as server:
            engine = make_engine(server)
            engine.synth("你好，世界。", self.target)

            self.assertEqual(len(server.requests), 1)
            self.assertEqual(server.paths, ["/tts"])
            request = server.requests[0]
            self.assertEqual(request["text"], "你好，世界。")
            self.assertEqual(request["ref_audio_path"], REF_AUDIO)
            self.assertEqual(request["prompt_text"], PROMPT_TEXT)
            self.assertEqual(request["prompt_lang"], "zh")
            self.assertEqual(request["text_lang"], "zh")
            self.assertEqual(request["text_split_method"], "cut5")
            self.assertEqual(request["batch_size"], 1)
            self.assertEqual(request["media_type"], "wav")
            self.assertIs(request["streaming_mode"], False)

            with wave.open(str(self.target), "rb") as wav_file:
                self.assertEqual(wav_file.getnchannels(), 1)
                self.assertEqual(wav_file.getsampwidth(), 2)
                self.assertEqual(wav_file.getframerate(), RATE)  # 引擎自报，不钉 22050
                self.assertEqual(wav_file.getnframes(), RATE // 100)
            # 原子落盘不留临时文件
            self.assertEqual(sorted(path.name for path in self.out_dir.iterdir()), ["line.wav"])

    def test_extra_params_forwarded_to_gsv(self) -> None:
        with FakeGSV() as server:
            engine = make_engine(server, extra_params={"speed_factor": 1.2, "top_k": 10})
            engine.synth("你好。", self.target)
            request = server.requests[0]
            self.assertEqual(request["speed_factor"], 1.2)
            self.assertEqual(request["top_k"], 10)


class FailureContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.out_dir = Path(self._tmp.name) / "out"
        self.target = self.out_dir / "line.wav"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _assert_no_files_left(self) -> None:
        self.assertFalse(self.target.exists())
        if self.out_dir.exists():
            self.assertEqual(list(self.out_dir.iterdir()), [])

    def test_non_200_raises_runtime_error_with_status_and_leaves_nothing(self) -> None:
        with FakeGSV(
            status=400,
            body='{"message": "ref_audio_path not found"}',
            content_type="application/json",
        ) as server:
            engine = make_engine(server)
            with self.assertRaises(RuntimeError) as caught:
                engine.synth("你好。", self.target)
            self.assertIn("400", str(caught.exception))
            self.assertFalse(engine.loaded)
            self._assert_no_files_left()

    def test_timeout_raises_runtime_error_promptly(self) -> None:
        with FakeGSV(delay=2.0) as server:
            engine = make_engine(server, timeout=0.2)
            start = time.perf_counter()
            with self.assertRaises(RuntimeError) as caught:
                engine.synth("你好。", self.target)
            elapsed = time.perf_counter() - start
            self.assertLess(elapsed, 1.5, "超时必须显式生效，不能等慢服务")
            self.assertIn("超时", str(caught.exception))
            self._assert_no_files_left()

    def test_connection_refused_raises_runtime_error(self) -> None:
        # 取空闲端口后不监听。注：本机 Windows 对未监听 loopback 端口表现为连接
        # 超时而非立即 RST（raw socket 实测同样超时），所以这里只钉"不可达必须
        # 快速报错"；拒绝连接与超时在实现里都翻译成带原因的 RuntimeError。
        port = _free_port()
        engine = HttpEngine(
            base_url=f"http://127.0.0.1:{port}",
            ref_audio_path=REF_AUDIO,
            prompt_text=PROMPT_TEXT,
            timeout=0.5,
        )
        start = time.perf_counter()
        with self.assertRaises(RuntimeError) as caught:
            engine.synth("你好。", self.target)
        self.assertLess(time.perf_counter() - start, 2.0)
        self.assertIn(f"127.0.0.1:{port}", str(caught.exception))
        self._assert_no_files_left()

    def test_non_wav_200_response_raises_and_keeps_existing_target(self) -> None:
        self.out_dir.mkdir(parents=True)
        self.target.write_bytes(b"OLD-CACHED")
        with FakeGSV(
            body='{"detail": "not audio"}', content_type="application/json"
        ) as server:
            engine = make_engine(server)
            with self.assertRaises(RuntimeError) as caught:
                engine.synth("你好。", self.target)
            self.assertIn("WAV", str(caught.exception))
        self.assertEqual(self.target.read_bytes(), b"OLD-CACHED")  # 旧缓存不被污染
        self.assertEqual(sorted(path.name for path in self.out_dir.iterdir()), ["line.wav"])

    def test_corrupt_or_truncated_wav_body_raises_and_leaves_nothing(self) -> None:
        good = wav_bytes()
        cases = {
            "garbage": b"not a riff file",
            "truncated": good[:-100],  # 头部合法但帧被截断
        }
        for name, body in cases.items():
            with self.subTest(name=name):
                with tempfile.TemporaryDirectory() as tmp:
                    target = Path(tmp) / "line.wav"
                    with FakeGSV(body=body) as server:
                        engine = make_engine(server)
                        with self.assertRaises(RuntimeError):
                            engine.synth("你好。", target)
                    self.assertFalse(target.exists())
                    self.assertEqual(list(Path(tmp).iterdir()), [])


class SignatureTests(unittest.TestCase):
    def test_signature_tracks_service_reference_prompt_and_tuning(self) -> None:
        def engine(**overrides) -> HttpEngine:
            kwargs: dict = dict(
                base_url="http://127.0.0.1:9880",
                ref_audio_path=REF_AUDIO,
                prompt_text=PROMPT_TEXT,
            )
            kwargs.update(overrides)
            return HttpEngine(**kwargs)

        base = engine()
        self.assertEqual(base.signature, engine().signature)  # 稳定
        self.assertEqual(base.signature, engine(base_url="http://127.0.0.1:9880/").signature)
        variants = [
            base,
            engine(base_url="http://127.0.0.1:9881"),
            engine(ref_audio_path="D:/voices/another.wav"),
            engine(prompt_text="另一段逐字稿。"),
            engine(text_split_method="cut3"),
            engine(extra_params={"speed_factor": 1.2}),
        ]
        self.assertEqual(len({item.signature for item in variants}), len(variants))


class VoicesAndLoadedTests(unittest.TestCase):
    def test_voices_reports_reference_audio_stem(self) -> None:
        engine = HttpEngine(ref_audio_path="D:/voices/景元.wav", prompt_text=PROMPT_TEXT)
        voices = engine.voices()
        self.assertEqual(len(voices), 1)
        self.assertIsInstance(voices[0], EngineVoice)
        self.assertEqual(voices[0].name, "景元")
        self.assertEqual(voices[0].lang, "zh-CN")
        self.assertIn("9880", voices[0].detail)

    def test_voices_falls_back_to_gsv_without_reference_audio(self) -> None:
        self.assertEqual(HttpEngine().voices()[0].name, "gsv")

    def test_loaded_flips_true_after_successful_synth(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with FakeGSV() as server:
                engine = make_engine(server)
                self.assertFalse(engine.loaded)  # 构造不探测（健康探测/托管归 B3）
                engine.synth("你好。", Path(tmp) / "line.wav")
                self.assertTrue(engine.loaded)


def _free_port() -> int:
    """取一个当前空闲的本地端口（不监听），用于连接拒绝用例。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


if __name__ == "__main__":
    unittest.main()
