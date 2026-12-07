"""Online Provider seam and new-main persistence/HTTP compatibility checks."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import paths
paths.install_sys_path()
import numpy as np
from auto_turn import TurnError, TurnManager
from events import EventStore
from providers import ASRError, NullOnlineASR, ProviderNotConfigured, Reply, SherpaASR
import server
from store import ConversationStore
from voice_app import VoiceApp


class NativeStream:
    def __init__(self):
        self.frames = []
        self.ready = False

    def accept_waveform(self, rate, samples):
        assert rate == 16000
        self.frames.append(samples.copy())
        self.ready = True

    def input_finished(self):
        raise AssertionError("Online close must not flush EOF")


class NativeEngine:
    def __init__(self):
        self.recognizer = self
        self.streams = []
        self.active = self.overlap = 0

    def create_stream(self):
        stream = NativeStream()
        self.streams.append(stream)
        return stream

    def is_ready(self, stream):
        return stream.ready

    def _work(self):
        self.active += 1
        self.overlap += self.active > 1
        time.sleep(.002)
        self.active -= 1

    def decode_stream(self, stream):
        self._work()
        stream.ready = False

    def get_result(self, stream):
        return " 第%d帧 " % len(stream.frames)

    def transcribe(self, samples):
        self._work()
        from voxdesk_audio import ASRResult
        return ASRResult("离线", len(samples)/16000, None, 1, 1)


class ZeroVAD:
    def prob(self, audio):
        return 0.0

    def reset(self):
        pass


class OnlineSeamTests(unittest.TestCase):
    def setUp(self):
        self.engine = NativeEngine()
        self.provider = SherpaASR(engine_factory=lambda: self.engine)

    def test_fresh_stream_exact_decode_and_no_tail_or_flush(self):
        self.assertFalse(self.provider.loaded)
        first = self.provider.open_stream()
        self.assertTrue(self.provider.loaded)
        self.assertEqual(len(self.engine.streams[0].frames), 32)  # Separate warmup.
        self.assertEqual(self.engine.streams[1].frames, [])
        raw = np.arange(-256, 256, dtype="<i2").tobytes()
        self.assertEqual(first.accept_frame(raw), "第1帧")
        np.testing.assert_array_equal(self.engine.streams[1].frames[0],
                                      np.arange(-256,256,dtype=np.float32)/32768)
        first.close()
        first.close()
        self.assertEqual(len(self.engine.streams[1].frames), 1)
        with self.assertRaises(ASRError):
            first.accept_frame(raw)
        second = self.provider.open_stream()
        self.assertEqual(second.accept_frame(bytes(1024)), "第1帧")
        second.close()

    def test_frame_guard_and_unconfigured_provider(self):
        session = self.provider.open_stream()
        try:
            for length in (0, 1023, 1025, 2048):
                with self.assertRaises(ASRError):
                    session.accept_frame(bytes(length))
            self.assertEqual(self.engine.streams[-1].frames, [])
        finally:
            session.close()
        with self.assertRaises(ProviderNotConfigured):
            NullOnlineASR().open_stream()

    def test_online_and_offline_share_adapter_serialization(self):
        session = self.provider.open_stream()
        try:
            with ThreadPoolExecutor(max_workers=6) as pool:
                futures = [pool.submit(session.accept_frame, bytes(1024)) for _ in range(8)]
                futures += [pool.submit(self.provider.transcribe, bytes(3200)) for _ in range(8)]
                for future in futures:
                    future.result(timeout=5)
            self.assertEqual(self.engine.overlap, 0)
            self.assertEqual(len(self.engine.streams[-1].frames), 8)
        finally:
            session.close()

    def test_manager_does_not_access_app_or_native_recognizer(self):
        closed = threading.Event()
        class Session:
            def accept_frame(self, pcm16):
                return "流式文字"
            def close(self):
                closed.set()
        class Provider:
            def open_stream(self):
                return Session()
        manager = TurnManager(Provider(), vad_factory=ZeroVAD)
        try:
            first = manager.start("fixed1376")
            turn = manager.get(first["turn_id"])
            with self.assertRaises(TurnError):
                manager.start("fixed1376")
            turn.feed(bytes(1024), 1, 32)
            deadline = time.perf_counter()+1
            while turn.processed < 1 and time.perf_counter() < deadline:
                time.sleep(.001)
            self.assertEqual(turn.snapshot()["partial"], "流式文字")
            turn.cancel()
            self.assertTrue(closed.wait(1))
            turn.thread.join(1)
            self.assertEqual(turn.ring.size, 0)
        finally:
            manager.pool.shutdown()


class MainCompatibilityTests(unittest.TestCase):
    def test_trace_flows_through_main_persist_and_normal_chat_is_unchanged(self):
        class LLM:
            def complete(self, messages, **kwargs):
                return Reply(text="回答", model="fake")
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            with patch.object(paths, "OUT_DIR", base / "out"):
                app = VoiceApp(llm_provider=LLM(), event_store=EventStore(base / "events.db"))
                app.store = ConversationStore(base / "chats", base / "archive")
                trace = dict(text="动作文字", audio_cutoff_ms=4032, speech_epoch=1)
                result = app.chat(text="动作文字", source="mic", web=False, speak=False, turn_trace=trace)
                user = app.store.get(result["conversation_id"])["messages"][-2]
                self.assertEqual(user["auto_turn"], trace)
                self.assertEqual(user["text"], trace["text"])
                result = app.chat(text="普通文字", web=False, speak=False)
                user = app.store.get(result["conversation_id"])["messages"][-2]
                self.assertNotIn("auto_turn", user)
                self.assertFalse(hasattr(app, "_asr_lock"))
                app.events().close()  # A1：事件旁路（临时库）

    def test_missing_online_capability_returns_http_503(self):
        # No recognizer/lock on this provider: only synchronous transcribe exists.
        class SyncOnly:
            def transcribe(self, pcm16):
                raise AssertionError("Must not silently use offline ASR")
        manager = TurnManager(SyncOnly(), vad_factory=ZeroVAD)
        handler = type("QuietHandler", (server.Handler,), {"log_message": lambda *a: None})
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        fake_app = type("App", (), {"turns": manager})()
        try:
            with patch.object(server, "APP", fake_app):
                thread.start()
                connection = HTTPConnection("127.0.0.1", httpd.server_port, timeout=3)
                connection.request("POST", "/api/turn/start", json.dumps({"policy":"fixed1376"}),
                                   {"Content-Type":"application/json"})
                response = connection.getresponse()
                self.assertEqual(response.status, 503)
                self.assertEqual(json.loads(response.read())["type"], "TurnError")
                connection.close()
        finally:
            httpd.shutdown()
            httpd.server_close()
            thread.join(2)
            manager.pool.shutdown()


if __name__ == "__main__":
    unittest.main()
