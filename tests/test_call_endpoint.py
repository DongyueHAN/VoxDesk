"""Actual call WebSocket routing with synthetic PCM and deterministic model doubles."""
from concurrent.futures import ThreadPoolExecutor
import base64
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest import mock

from websockets.sync.client import connect

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(Path(__file__).resolve().parent)]
from test_call_session import FakeApp, FakeVAD
from auto_turn import Turn
import call_ws
import paths


class OnlineSession:
    def __init__(self, identifier):
        self.identifier = identifier
        self.speech_frames = 0

    def accept_frame(self, raw):
        if raw[0:2] != b"\0\0":
            self.speech_frames += 1
        return f"第{self.identifier}轮，已听见{self.speech_frames}帧" if self.speech_frames else ""

    def close(self):
        pass


class TestManager:
    def __init__(self):
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.turns = {}
        self.vad_factory = None

    def start(self, kind, capture_mode, *, vad_instance=None):
        turn = Turn(kind, OnlineSession(len(self.turns) + 1), FakeVAD(), self.pool,
                    lambda _: {"score": 0.9}, capture_mode=capture_mode)
        self.turns[turn.id] = turn
        return turn.snapshot()

    def get(self, identifier):
        return self.turns[identifier]

    def close(self):
        for turn in self.turns.values():
            turn.cancel()
            turn.thread.join(1)
        self.pool.shutdown()


def read_until(ws, predicate):
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        message = json.loads(ws.recv(timeout=max(0.001, deadline - time.monotonic())))
        if predicate(message):
            return message
    raise AssertionError("expected WS event never arrived")


class CallEndpointTests(unittest.TestCase):
    def setUp(self):
        self.manager = TestManager()
        self.app = FakeApp(sentences=("测试回复。",), audio_s=0.015)
        self.app.turns = self.manager
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = mock.patch.object(paths, "OUT_DIR", Path(tmp.name))
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch("call_ws.call_session.SileroVAD", side_effect=lambda *_, **__: FakeVAD())
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(self.manager.close)
        self.server = call_ws.start(self.app, port=0)
        self.addCleanup(self.server.shutdown)
        self.url = f"ws://localhost:{self.server.socket.getsockname()[1]}"

    def open(self, kind, capture=False):
        ws = self.enterContext(connect(self.url))
        ws.send(json.dumps({"t": "start", "mode": "companion", "endpoint_policy": kind, "capture_feedback": capture}))
        ready = read_until(ws, lambda m: m["t"] == "ready")
        self.assertEqual(ready["endpoint_policy"], kind)
        if capture:
            self.assertRegex(ready["capture_build"], "^[0-9a-f]{64}$")
        else:
            self.assertNotIn("capture_build", ready)
        return ws

    def frames(self, ws, decisions, seq=0):
        for active in decisions:
            seq += 1
            raw = b"\x00\x30" * 512 if active else bytes(1024)
            ws.send(json.dumps({"t": "audio", "pcm": base64.b64encode(raw).decode(),
                                "seq": seq, "sent_ms": seq * 32}))
            # Accelerated fixture. ASR/scoring are fake, so no latency claim.
            time.sleep(.008)
        return seq

    def test_frozen_b_two_turns_and_no_final_transcription(self):
        ws = self.open("frozenB")
        n = self.frames(ws, [True]*9 + [False]*25)
        first = read_until(ws, lambda m: m["t"] == "asr")
        self.assertEqual(first["reason"], "three_score_persistence_nonnegative_delta")
        self.assertEqual(set(first["scores"]), {"192", "384", "608"})
        self.assertTrue(all(v["ready_elapsed_ms"] <= v["consumed_elapsed_ms"] for v in first["scores"].values()))
        self.assertEqual(first["text"], "第1轮，已听见9帧")
        read_until(ws, lambda m: m["t"] == "metrics")
        self.frames(ws, [True]*8 + [False]*25, n)
        second = read_until(ws, lambda m: m["t"] == "asr")
        self.assertNotEqual(first["turn_id"], second["turn_id"])
        self.assertGreater(second["audio_cutoff_ms"], first["audio_cutoff_ms"])
        self.assertEqual(second["text"], "第2轮，已听见8帧")
        read_until(ws, lambda m: m["t"] == "metrics")
        self.assertEqual(self.app.chat_calls, [first["text"], second["text"]])
        self.assertEqual(self.app.transcribe_calls, [])

    def test_fixed_resumption_and_disconnect_without_padding(self):
        ws = self.open("fixed1376")
        n = self.frames(ws, [True]*8 + [False]*24 + [True]*4 + [False]*46)
        action = read_until(ws, lambda m: m["t"] == "asr")
        self.assertEqual(action["silence_ms"], 1376)
        self.assertEqual(action["text"], "第1轮，已听见12帧")
        self.assertEqual(action["reason"], "fixed_silence")
        read_until(ws, lambda m: m["t"] == "metrics")
        self.frames(ws, [True]*8 + [False]*2, n)
        ws.send('{"t":"hangup"}')
        read_until(ws, lambda m: m["t"] == "ended")
        self.assertEqual(self.app.chat_calls, [action["text"]])

    def test_capture_tags_endpoint_and_audio_with_same_stable_id(self):
        ws = self.open("frozenB", capture=True)
        self.frames(ws, [True]*9 + [False]*25)
        committed = read_until(ws, lambda m: m["t"] == "capture_event" and m["kind"] == "endpoint_commit")
        sent = read_until(ws, lambda m: m["t"] == "asr")
        audio = read_until(ws, lambda m: m["t"] == "audio")
        self.assertEqual(committed["turn_id"], sent["turn_id"])
        self.assertEqual(audio["reply_id"], sent["turn_id"])
        self.assertEqual(committed["cutoff_sample"], sent["audio_cutoff_ms"]*16)
        self.assertEqual(committed["text_at_decision"], sent["text"])
        self.assertNotIn("pcm", committed)

    def test_capture_scope_rejects_non_local_origin_or_peer(self):
        from types import SimpleNamespace
        conn = SimpleNamespace(request=SimpleNamespace(headers={"Origin": "http://127.0.0.1:8800"}),
                               remote_address=("127.0.0.1", 15000))
        self.assertTrue(call_ws._local_capture_peer(conn))
        conn.request.headers["Origin"] = "http://example.org"
        self.assertFalse(call_ws._local_capture_peer(conn))
        conn.request.headers["Origin"] = "http://localhost:8800"
        conn.remote_address = ("192.0.2.1", 15000)
        self.assertFalse(call_ws._local_capture_peer(conn))

    def test_noncontiguous_frame_fails_without_switching_to_legacy(self):
        ws = self.open("frozenB")
        self.frames(ws, [True], seq=1)
        error = read_until(ws, lambda m: m["t"] == "error")
        self.assertEqual(error["code"], "endpoint")
        self.assertEqual(self.app.transcribe_calls, [])
        self.assertEqual(self.app.chat_calls, [])


if __name__ == "__main__":
    unittest.main()
