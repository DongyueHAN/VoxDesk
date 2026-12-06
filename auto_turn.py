"""Bounded single-round online input. No EOF flush or post-action transcription."""
from __future__ import annotations

from collections import deque
from concurrent.futures import ThreadPoolExecutor
import copy
import math
import threading
import time
import uuid

import numpy as np
from providers import NullOnlineASR, OnlineASRProvider, OnlineASRSession, ProviderNotConfigured

from turn_policy import State

VERSION = "voxdesk-auto-turn-v2-main-compat"
REFERENCE = dict(policy_sha256="7a2c5e0cafea3165b55a9e738cde8d89b1ff4d0fc85e6cec85d782fdcadcbaab",
                 runtime_sha256="c5bb7c4a2fc92cf37f5aaffeece7302afbf91d8ae36b1e2dbeda07715914fed0")


class TurnError(ValueError):
    def __init__(self, message, status=409):
        super().__init__(message)
        self.status = status


class Turn:
    def __init__(self, kind, session: OnlineASRSession, vad, pool, scorer=None):
        self.id = uuid.uuid4().hex
        self.policy = State(dict(kind="fixed", wait_ms=1376) if kind == "fixed1376" else dict(kind="trend"))
        self.kind, self.session, self.vad = kind, session, vad
        self.pool, self.scorer = pool, scorer
        self.condition = threading.Condition(threading.RLock())
        self.queue = deque()
        self.received = self.processed = self.jobs = 0
        self.origin = None
        self.created = self.last_arrival = time.perf_counter()
        self.phase, self.error, self.claimed = "listening", None, False
        self.active = self.pending = None
        self.events = []
        self.runtime = {}
        self.ring = np.empty(0, np.float32)
        self.thread = threading.Thread(target=self._run, daemon=True, name="automatic-turn")
        self.thread.start()

    def elapsed(self):
        return (time.perf_counter() - (self.origin or self.created)) * 1000

    def event(self, kind, **data):
        self.events.append(dict(type=kind, wall_ms=round(self.elapsed(), 3), **data))

    def _close(self, phase, error=None):
        if self.phase != "listening":
            return
        self.phase, self.error = phase, error
        self.event(phase, received=self.received, processed=self.processed,
                   received_unprocessed=self.received-self.processed, error=error)
        self.queue.clear()
        if self.pending is not None:
            self.event("observation_closed_pending_discard", job_id=self.pending["job_id"])
            self.pending = None
        self.condition.notify_all()

    def cancel(self):
        with self.condition:
            # A decision seen by the server but not yet sent to chat can still be cancelled.
            if self.phase == "submitted" and not self.claimed:
                self.phase = "cancelled"
                self.event("cancelled_after_decision")
            self._close("cancelled")
            return self.snapshot()

    def feed(self, raw, sequence, sent_ms):
        count = len(raw) // 1024
        if not 1 <= count <= 8 or len(raw) % 1024 or not math.isfinite(sent_ms):
            raise TurnError("需要 1–8 个 512 点 PCM16 帧及有效发送时钟", 400)
        with self.condition:
            if self.phase != "listening":
                return self.snapshot()
            if sequence != self.received + 1:
                self._close("failed", "audio_sequence_gap_or_duplicate")
                raise TurnError("音频帧序号不连续", 400)
            end_ms = (sequence + count - 1) * 32
            if sent_ms < end_ms - 8 or sent_ms > 31000:
                self._close("failed", "invalid_capture_clock")
                raise TurnError("采集时钟无效", 400)
            now = time.perf_counter()
            if self.origin is None:
                self.origin = now - sent_ms/1000
            self.last_arrival = now
            self.received += count
            if len(self.queue) + count > 8:
                self._close("failed", "overload_queue_full")
                return self.snapshot()
            # Enqueue the entire transport burst before the consumer observes it.
            for i in range(count):
                index = sequence+i
                self.queue.append((index, raw[i*1024:(i+1)*1024], now))
            self.condition.notify_all()
            return self.snapshot()

    def snapshot(self):
        with self.condition:
            return dict(turn_id=self.id, version=VERSION, policy=self.kind, phase=self.phase,
                        partial=self.policy.text, first=copy.deepcopy(self.policy.first), error=self.error,
                        audio_ms=self.processed*32, received_frames=self.received,
                        unprocessed_frames=self.received-self.processed, claimed=self.claimed,
                        events=copy.deepcopy(self.events))

    def claim(self):
        with self.condition:
            if self.phase != "submitted" or self.claimed:
                raise TurnError("本轮尚未提交、已取消或已领取")
            self.claimed = True
            return dict(turn_id=self.id, version=VERSION, policy=self.kind,
                        server_monotonic_origin_seconds=self.origin,
                        reference=REFERENCE, scorer_runtime=getattr(self.scorer, "runtime", None),
                        input_runtime=self.runtime,
                        **copy.deepcopy(self.policy.first), events=copy.deepcopy(self.events))

    def _evaluate(self, job):
        start = self.elapsed()
        result = self.scorer(job["audio"])
        return dict(**{k: v for k, v in job.items() if k != "audio"}, **result,
                    start_elapsed_ms=start, ready_elapsed_ms=self.elapsed())

    def _run(self):
        try:
            while True:
                with self.condition:
                    while not self.queue and self.phase == "listening":
                        now = time.perf_counter()
                        if ((self.origin is not None and (now-self.last_arrival > 3 or self.elapsed() > 30000))
                                or (self.origin is None and now-self.created > 60)):
                            self._close("failed", "capture_timeout")
                            break
                        self.condition.wait(.05)
                    if self.phase != "listening":
                        break
                    index, raw, arrival = self.queue.popleft()
                    if self.elapsed()-index*32 > 256 or self.received-index > 8:
                        self._close("failed", "overload_frame_age")
                        break
                audio = np.frombuffer(raw, dtype="<i2").astype(np.float32)/32768.0
                prob = self.vad.prob(audio)
                text = self.session.accept_frame(raw)
                with self.condition:
                    if self.phase != "listening":
                        break
                    self.processed = index
                    self.ring = np.concatenate((self.ring, audio))[-128000:]
                    self.policy.observe(index*32, prob >= .5, text)
                    if self.elapsed()-index*32 > 256:
                        self._close("failed", "overload_processing_age")
                        break
                    backlog = self.received > index
                    if backlog:
                        self.event("audio_backlog", audio_ms=index*32, frames=self.received-index)
                    if not backlog:
                        self.policy.fixed(self.elapsed())
                    if self.pending is not None and self.pending["epoch"] != self.policy.epoch:
                        self.event("pending_stale_discard", job_id=self.pending["job_id"])
                        self.pending = None
                    if self.active is not None and self.active.done():
                        result = self.active.result()
                        self.active = None
                        consumed = self.elapsed()
                        status = "audio_backlog_discard" if backlog else self.policy.accept(result, consumed)
                        self.event("score_result", status=status, consumed_elapsed_ms=consumed,
                                   consumption_audio_ms=index*32, consumption_epoch=self.policy.epoch, **result)
                    offset = self.policy.candidate()
                    if offset is not None:
                        self.jobs += 1
                        job = dict(job_id=self.jobs, audio_cutoff_ms=index*32, epoch=self.policy.epoch,
                                   offset=offset, audio=self.ring.copy(), window_start_ms=max(0,index*32-8000),
                                   window_end_ms=index*32, real_samples=len(self.ring),
                                   left_pad_samples=max(0,128000-len(self.ring)), right_pad_samples=0,
                                   text_version=self.policy.tv, queued_elapsed_ms=self.elapsed())
                        if self.pending is not None:
                            self.event("pending_replaced", old_job_id=self.pending["job_id"], new_job_id=job["job_id"])
                        self.pending = job
                    if self.active is None and self.pending is not None:
                        if self.policy.first is None:
                            self.event("job_dispatched", job_id=self.pending["job_id"], offset=self.pending["offset"],
                                       epoch=self.pending["epoch"], audio_cutoff_ms=index*32)
                            self.active = self.pool.submit(self._evaluate, self.pending)
                        else:
                            self.event("pending_after_submit_discard", job_id=self.pending["job_id"])
                        self.pending = None
                    if self.policy.first is not None:
                        self.policy.first["transport"] = dict(
                            frame_arrival_elapsed_ms=(arrival-self.origin)*1000,
                            processing_ready_elapsed_ms=self.elapsed(),
                            capture_to_processing_ms=self.elapsed()-index*32,
                            received_frames=self.received, backlog_frames=self.received-index,
                            clock_alignment="first_packet_server_arrival_minus_client_sent_elapsed",
                            first_packet_one_way_ms=None,
                        )
                        self._close("submitted")
                    elif index >= 937:
                        self._close("failed", "capture_limit_30s")
        except Exception as exc:
            with self.condition:
                self._close("failed", "runtime_" + type(exc).__name__)
        finally:
            try:
                self.session.close()
            except Exception as exc:
                with self.condition:
                    self.event("session_close_error", error=type(exc).__name__)
            self.ring = np.empty(0, np.float32)
            if self.active is not None:
                # Never consume after closure, but release the one active model slot.
                try:
                    result = self.active.result(timeout=15)
                    with self.condition:
                        self.event("score_result", status="observation_closed_discard", **result)
                except Exception:
                    pass


class TurnManager:
    def __init__(self, online_asr: OnlineASRProvider | None = None, *, vad_factory=None, scorer_factory=None):
        self.online_asr = online_asr if online_asr is not None else NullOnlineASR()
        self.vad_factory = vad_factory
        self.scorer_factory = scorer_factory
        self.lock = threading.RLock()
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="turn-score")
        self.scorer = None
        self.turns = {}

    def start(self, kind):
        if kind not in ("fixed1376", "frozenB"):
            raise TurnError("未知自动话轮策略", 400)
        with self.lock:
            for turn in self.turns.values():
                if turn.phase == "listening" or turn.thread.is_alive():
                    raise TurnError("上一轮仍在采集或释放模型，请稍后")
            if kind == "frozenB" and (self.scorer is None or self.scorer.process.poll() is not None):
                if self.scorer_factory is None:
                    raise TurnError("未配置冻结 B 评分器", 503)
                self.scorer = self.scorer_factory()
            if self.vad_factory is None:
                raise TurnError("未配置自动话轮 VAD", 503)
            vad = self.vad_factory()
            for _ in range(3):
                vad.prob(np.zeros(512,np.float32))
            vad.reset()
            opener = getattr(self.online_asr, "open_stream", None)
            if not callable(opener):
                raise TurnError("当前 ASR 不支持在线话轮", 503)
            try:
                session = opener()
            except ProviderNotConfigured as exc:
                raise TurnError("当前 ASR 不支持在线话轮", 503) from exc
            turn = Turn(kind, session, vad, self.pool, self.scorer)
            from importlib.metadata import version
            turn.runtime = {name: version(name) for name in ("numpy", "onnxruntime", "sherpa-onnx")}
            # Bounded decision retention; the waveform ring is cleared on closure.
            self.turns = {k:v for k,v in self.turns.items() if time.perf_counter()-v.created < 60}
            while len(self.turns) >= 8:
                self.turns.pop(next(iter(self.turns)))
            self.turns[turn.id] = turn
            return turn.snapshot()

    def get(self, turn_id):
        with self.lock:
            turn = self.turns.get(turn_id)
            if turn is None:
                raise TurnError("话轮不存在或已过期", 404)
            return turn
