"""Bridge a continuous headphone call to the existing online turn runtime."""
from collections import deque
import math
import time

from auto_turn import TurnError

POLICIES = ("segmenter", "fixed1376", "frozenB")
FRAME_MS = 32
FRAME_BYTES = 1024
MAX_CARRY = 8


class CallEndpoint:
    """Single audio-thread owner. All positions use one call capture clock."""

    def __init__(self, manager, policy, on_submit, on_partial):
        self.manager, self.policy = manager, policy
        self.on_submit, self.on_partial = on_submit, on_partial
        self.turn = None
        self.vad = manager.vad_factory() if manager.vad_factory is not None else None
        self.sequence = self.offset = 0
        self.origin = None
        self.pending = deque()
        self.partial = None

    def start(self):
        entry = self.manager.start(self.policy, capture_mode="headphone", vad_instance=self.vad)
        self.turn = self.manager.get(entry["turn_id"])
        if self.origin is not None:
            with self.turn.condition:
                self.turn.origin = self.origin + self.offset * FRAME_MS / 1000
                # The new turn is ready but has not yet received its first frame.
                self.turn.last_arrival = time.perf_counter()
        self.partial = None

    def cancel(self):
        if self.turn is not None:
            self.turn.cancel()

    def _settle(self, state):
        while self.pending and self.pending[0][0] <= self.offset + state["audio_ms"] // FRAME_MS:
            self.pending.popleft()
        if state["phase"] == "submitted":
            turn = self.turn
            action = turn.claim()
            action["call_audio_cutoff_ms"] = self.offset * FRAME_MS + action["audio_cutoff_ms"]
            self.offset += state["audio_ms"] // FRAME_MS
            self.on_submit(action)
            self.turn = None
        elif state["phase"] != "listening":
            raise TurnError(state["error"] or state["phase"])
        elif state["partial"] != self.partial:
            self.partial = state["partial"]
            if self.partial:
                self.on_partial(state)

    def poll(self):
        if self.turn is not None:
            self._settle(self.turn.snapshot(include_events=False))

    def feed(self, raw, seq, sent_ms, arrival):
        if (len(raw) != FRAME_BYTES or type(seq) is not int or seq != self.sequence + 1
                or type(sent_ms) not in (int, float) or not math.isfinite(sent_ms)
                or not seq * FRAME_MS - 8 <= sent_ms <= seq * FRAME_MS + 750):
            raise TurnError("通话音频帧或采集时钟不连续", 400)
        if self.origin is None:
            self.origin = arrival - sent_ms / 1000
            with self.turn.condition:
                self.turn.origin = self.origin
                self.turn.last_arrival = arrival
        if (time.perf_counter() - self.origin) * 1000 - seq * FRAME_MS > 256:
            raise TurnError("overload_call_frame_age")
        self.poll()
        self.sequence = seq
        if len(self.pending) >= MAX_CARRY:
            raise TurnError("overload_call_carry")
        self.pending.append((seq, raw, sent_ms))
        if self.turn is None:
            self.start()
        # If the prior decision landed with queued frames, pass those frames to the
        # next turn exactly once, starting at the previous processed frontier.
        while self.turn is not None:
            turn = self.turn
            next_seq = self.offset + turn.received + 1
            batch = [item for item in self.pending if item[0] >= next_seq]
            if not batch:
                return
            tail = batch[-1]
            state = turn.feed(b"".join(row[1] for row in batch), next_seq - self.offset,
                              tail[2] - self.offset * FRAME_MS, include_events=False)
            self._settle(state)
            if self.turn is None and self.pending:
                self.start()
