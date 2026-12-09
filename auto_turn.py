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

VERSION = "voxdesk-auto-turn-v3-headphone"
HEADPHONE_IDLE_MS = 180000
UTTERANCE_MS = 30000
REFERENCE = dict(policy_sha256="7a2c5e0cafea3165b55a9e738cde8d89b1ff4d0fc85e6cec85d782fdcadcbaab",
                 runtime_sha256="c5bb7c4a2fc92cf37f5aaffeece7302afbf91d8ae36b1e2dbeda07715914fed0")


class TurnError(ValueError):
    def __init__(self, message, status=409):
        super().__init__(message)
        self.status = status


class Turn:
    def __init__(self, kind, session: OnlineASRSession, vad, pool, scorer=None,
                 *, capture_mode="single", playback_ref=None, clock=time.perf_counter):
        self.id = uuid.uuid4().hex
        self.policy = State(dict(kind="fixed", wait_ms=1376) if kind == "fixed1376" else dict(kind="trend"))
        self.kind, self.session, self.vad = kind, session, vad
        self.pool, self.scorer = pool, scorer
        self.capture_mode = capture_mode
        self.playback_ref = copy.deepcopy(playback_ref)
        self.clock = clock
        self.speech_started = None
        self.voice_frames = 0
        self.voice_onset_ms = None
        self.events_dropped = 0
        self.condition = threading.Condition(threading.RLock())
        self.queue = deque()
        self.received = self.processed = self.jobs = 0
        self.origin = None
        self.created = self.last_arrival = self.clock()
        self.phase, self.error, self.claimed = "listening", None, False
        self.active = self.pending = None
        self.events = []
        self.runtime = {}
        self.ring = np.empty(0, np.float32)
        self.thread = threading.Thread(target=self._run, daemon=True, name="automatic-turn")
        self.thread.start()

    def elapsed(self):
        return (self.clock() - (self.origin if self.origin is not None else self.created)) * 1000

    def event(self, kind, **data):
        self.events.append(dict(type=kind, wall_ms=round(self.elapsed(), 3), **data))
        if self.capture_mode == "headphone" and len(self.events) > 512:
            self.events.pop(0)
            self.events_dropped += 1

    def budget_error(self, audio_ms):
        if self.capture_mode != "headphone":
            return None
        if self.speech_started is None:
            return "capture_idle_limit" if audio_ms >= HEADPHONE_IDLE_MS else None
        return "capture_utterance_limit" if audio_ms-self.speech_started["audio_onset_ms"] >= UTTERANCE_MS else None

    def observe_onset(self, audio_ms, voice):
        if self.capture_mode != "headphone" or self.speech_started is not None:
            return
        if voice:
            if self.voice_frames == 0:
                self.voice_onset_ms = audio_ms-32
            self.voice_frames += 1
            if self.voice_frames >= 3:
                self.speech_started = dict(event_id=self.id+":speech", turn_id=self.id,
                    audio_onset_ms=self.voice_onset_ms, confirmed_audio_ms=audio_ms,
                    confirmed_elapsed_ms=self.elapsed(), playback_ref=copy.deepcopy(self.playback_ref))
                self.event("speech_started", **self.speech_started)
        else:
            self.voice_frames = 0
            self.voice_onset_ms = None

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

    def feed(self, raw, sequence, sent_ms, *, include_events=True):
        count = len(raw) // 1024
        if not 1 <= count <= 8 or len(raw) % 1024 or not math.isfinite(sent_ms):
            raise TurnError("需要 1–8 个 512 点 PCM16 帧及有效发送时钟", 400)
        with self.condition:
            if self.phase != "listening":
                return self.snapshot(include_events=include_events)
            if sequence != self.received + 1:
                self._close("failed", "audio_sequence_gap_or_duplicate")
                raise TurnError("音频帧序号不连续", 400)
            end_ms = (sequence + count - 1) * 32
            max_ms = HEADPHONE_IDLE_MS+UTTERANCE_MS+1000 if self.capture_mode == "headphone" else 31000
            if sent_ms < end_ms - 8 or sent_ms > max_ms:
                self._close("failed", "invalid_capture_clock")
                raise TurnError("采集时钟无效", 400)
            now = self.clock()
            if self.origin is None:
                self.origin = now - sent_ms/1000
            self.last_arrival = now
            self.received += count
            if len(self.queue) + count > 8:
                self._close("failed", "overload_queue_full")
                return self.snapshot(include_events=include_events)
            # Enqueue the entire transport burst before the consumer observes it.
            for i in range(count):
                index = sequence+i
                self.queue.append((index, raw[i*1024:(i+1)*1024], now))
            self.condition.notify_all()
            return self.snapshot(include_events=include_events)

    def snapshot(self, *, include_events=True):
        with self.condition:
            return dict(turn_id=self.id, version=VERSION, policy=self.kind, phase=self.phase,
                        partial=self.policy.text, first=copy.deepcopy(self.policy.first), error=self.error,
                        audio_ms=self.processed*32, received_frames=self.received,
                        unprocessed_frames=self.received-self.processed, claimed=self.claimed,
                        events=copy.deepcopy(self.events) if include_events else [], capture_mode=self.capture_mode,
                        speech_started=copy.deepcopy(self.speech_started),
                        playback_ref=copy.deepcopy(self.playback_ref), events_dropped=self.events_dropped)

    def claim(self):
        with self.condition:
            if self.phase != "submitted" or self.claimed:
                raise TurnError("本轮尚未提交、已取消或已领取")
            self.claimed = True
            return dict(turn_id=self.id, version=VERSION, policy=self.kind,
                        server_monotonic_origin_seconds=self.origin,
                        reference=REFERENCE, scorer_runtime=getattr(self.scorer, "runtime", None),
                        input_runtime=self.runtime,
                        capture_mode=self.capture_mode, speech_started=copy.deepcopy(self.speech_started),
                        playback_ref=copy.deepcopy(self.playback_ref), events_dropped=self.events_dropped,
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
                        now = self.clock()
                        limit = self.budget_error(self.elapsed()) if self.capture_mode == "headphone" else ("capture_timeout" if self.elapsed()>30000 else None)
                        if ((self.origin is not None and (now-self.last_arrival > 3 or limit))
                                or (self.origin is None and now-self.created > 60)):
                            self._close("failed", limit or "capture_timeout")
                            break
                        self.condition.wait(.05)
                    if self.phase != "listening":
                        break
                    index, raw, arrival = self.queue.popleft()
                    if self.elapsed()-index*32 > 256 or self.received-index > 8:
                        self._close("failed", "overload_frame_age")
                        break
                audio = np.frombuffer(raw, dtype="<i2").astype(np.float32)/32768.0
                processing_start = self.clock()
                prob = self.vad.prob(audio)
                text = self.session.accept_frame(raw)
                with self.condition:
                    if self.phase != "listening":
                        break
                    self.processed = index
                    processing_ms = (self.clock()-processing_start)*1000
                    if self.capture_mode == "headphone" and processing_ms >= 64:
                        self.event("input_processing_spike", audio_ms=index*32, processing_ms=round(processing_ms, 3))
                    self.ring = np.concatenate((self.ring, audio))[-128000:]
                    self.observe_onset(index*32, prob >= .5)
                    self.policy.observe(index*32, prob >= .5, text)
                    if self.elapsed()-index*32 > 256:
                        self.event("processing_overload", audio_ms=index*32,
                                   processing_age_ms=round(self.elapsed()-index*32, 3))
                        self._close("failed", "overload_processing_age")
                        break
                    budget_error = self.budget_error(index*32)
                    if budget_error:
                        self._close("failed", budget_error)
                        break
                    backlog = self.received > index
                    if backlog:
                        self.event("audio_backlog", audio_ms=index*32, frames=self.received-index)
                    can_decide = self.capture_mode != "headphone" or self.speech_started is not None
                    if not backlog and can_decide:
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
                    offset = self.policy.candidate() if can_decide else None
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
                    elif self.capture_mode != "headphone" and index >= 937:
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

    def start(self, kind, capture_mode="single", playback_ref=None, *, vad_instance=None):
        if kind not in ("fixed1376", "frozenB"):
            raise TurnError("未知自动话轮策略", 400)
        if capture_mode not in ("single", "headphone"):
            raise TurnError("未知收音模式", 400)
        if capture_mode == "headphone":
            # One bounded readiness wait, not retries or parallel recognizers.
            deadline = time.perf_counter()+2
            with self.lock:
                previous = list(self.turns.values())
            for old in previous:
                if old.phase == "listening":
                    raise TurnError("已有输入轮正在监听")
                if old.thread.is_alive():
                    old.thread.join(max(0, deadline-time.perf_counter()))
        with self.lock:
            for turn in self.turns.values():
                if turn.phase == "listening" or turn.thread.is_alive():
                    raise TurnError("上一轮仍在采集或释放模型，请稍后")
            if kind == "frozenB" and (self.scorer is None or self.scorer.process.poll() is not None):
                if self.scorer_factory is None:
                    raise TurnError("未配置动态话轮检测评分器", 503)
                self.scorer = self.scorer_factory()
            if vad_instance is None and self.vad_factory is None:
                raise TurnError("未配置自动话轮 VAD", 503)
            # A continuous call can reuse its own loaded VAD after the prior
            # worker has stopped. Rewarm/reset below; no hidden state survives.
            vad = vad_instance if vad_instance is not None else self.vad_factory()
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
            turn = Turn(kind, session, vad, self.pool, self.scorer,
                        capture_mode=capture_mode, playback_ref=playback_ref)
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
