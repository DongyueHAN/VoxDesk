"""Targeted integration checks; no research sweep or label-based inference."""
from concurrent.futures import ThreadPoolExecutor
import importlib.util
from pathlib import Path
import sys
import threading
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.dont_write_bytecode = True
import numpy as np
from auto_turn import Turn, TurnError


class Session:
    def accept_frame(self, pcm16):
        return "动作时刻的文字"

    def close(self):
        self.closed = True


class VAD:
    def prob(self, audio):
        return float(audio[0] > 0)


class DirectedTests(unittest.TestCase):
    def setUp(self):
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.turns = []

    def tearDown(self):
        for turn in self.turns:
            turn.cancel()
            turn.thread.join(2)
        self.pool.shutdown()

    def turn(self, kind="fixed1376", scorer=None):
        turn = Turn(kind, Session(), VAD(), self.pool, scorer)
        self.turns.append(turn)
        return turn

    def feed(self, turn, voices):
        for voice in voices:
            seq = turn.received+1
            # Accelerated directed fixture: match the sender clock to real elapsed
            # on the first frame, then use legal sample timestamps. No perf claims.
            raw = np.full(512, 1000 if voice else 0, dtype="<i2").tobytes()
            turn.feed(raw, seq, seq*32)
            deadline = time.perf_counter()+1
            while turn.processed < seq and turn.phase == "listening" and time.perf_counter() < deadline:
                time.sleep(.001)

    def test_fixed_resume_unique_submit_and_frozen_text(self):
        turn = self.turn()
        self.feed(turn, [True]*8 + [False]*25 + [True]*4 + [False]*43)
        self.assertIsNone(turn.snapshot()["first"])
        self.feed(turn, [False])
        first = turn.snapshot()["first"]
        self.assertEqual(first["silence_ms"], 1376)
        self.assertEqual(first["speech_epoch"], 1)
        self.assertEqual(turn.phase, "submitted")
        turn.feed(bytes(1024), turn.received+1, (turn.received+1)*32)
        self.assertEqual(turn.snapshot()["first"], first)
        trace = turn.claim()
        self.assertEqual(trace["text"], "动作时刻的文字")
        with self.assertRaises(TurnError):
            turn.claim()

    def test_cancel_invalidates_already_ready_result_and_next_round(self):
        entered, release = threading.Event(), threading.Event()
        def slow(audio):
            entered.set()
            release.wait(2)
            return {"score": .9}
        turn = self.turn("frozenB", slow)
        self.feed(turn, [True]*8 + [False]*7)
        self.assertTrue(entered.wait(1))
        turn.cancel()
        release.set()
        turn.thread.join(1)
        self.assertIsNone(turn.snapshot()["first"])
        with self.assertRaises(TurnError):
            turn.claim()
        following = self.turn()
        self.assertNotEqual(following.id, turn.id)
        self.assertEqual(following.policy.epoch, 0)
        self.assertEqual(following.jobs, 0)

    def test_resumed_voice_discards_active_old_epoch(self):
        entered, release = threading.Event(), threading.Event()
        def slow(audio):
            entered.set()
            release.wait(2)
            return {"score": .99}
        turn = self.turn("frozenB", slow)
        self.feed(turn, [True]*8 + [False]*7)
        self.assertTrue(entered.wait(1))
        self.feed(turn, [True])
        release.set()
        while not turn.active.done():
            time.sleep(.001)
        self.feed(turn, [False])
        events = turn.snapshot()["events"]
        self.assertTrue(any(e.get("status") == "stale_epoch_discard" for e in events))
        self.assertEqual(turn.policy.scores, {})

    def test_latest_pending_and_backlog_discard(self):
        entered, release = threading.Event(), threading.Event()
        def slow(audio):
            entered.set()
            release.wait(2)
            return {"score": .9}
        turn = self.turn("frozenB", slow)
        self.feed(turn, [True]*8 + [False]*20)
        self.assertTrue(entered.is_set())
        self.assertEqual(turn.pending["offset"], 608)
        self.assertTrue(any(e["type"] == "pending_replaced" for e in turn.events))
        release.set()
        while not turn.active.done():
            time.sleep(.001)
        # A single burst is visible as backlog before its first frame is consumed.
        seq = turn.received+1
        turn.feed(bytes(2048), seq, (seq+1)*32)
        deadline = time.perf_counter()+1
        while turn.processed < seq+1 and time.perf_counter() < deadline:
            time.sleep(.001)
        self.assertTrue(any(e.get("status") == "audio_backlog_discard" for e in turn.events))
        self.assertIsNone(turn.policy.first)

    def test_bad_sequence_and_old_audio_abort(self):
        turn = self.turn()
        with self.assertRaises(TurnError):
            turn.feed(bytes(1024), 2, 64)
        self.assertEqual(turn.phase, "failed")
        old = self.turn()
        old.feed(bytes(1024), 1, 1000)
        old.thread.join(1)
        self.assertEqual(old.error, "overload_frame_age")
        self.assertIsNone(old.policy.first)

    def test_frozen_reference_boundaries_and_policy_source(self):
        root = Path(__file__).resolve().parents[2]
        reference = root / "experiments/frozen-replay-p03-20261206-v01/policy.py"
        if not reference.exists():
            self.skipTest("external frozen reference unavailable")
        spec = importlib.util.spec_from_file_location("reference_policy", reference)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertTrue(module.boundary_checks()["passed"])
        copied = (Path(__file__).resolve().parents[1] / "turn_policy.py").read_text(encoding="utf-8-sig").strip()
        original = reference.read_text(encoding="utf-8").split("def boundary_checks():")[0].strip()
        self.assertEqual(copied, original)


if __name__ == "__main__":
    unittest.main(verbosity=2)
