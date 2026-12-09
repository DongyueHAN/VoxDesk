"""通话会话：VAD 断句 → ASR → 流式 LLM → 分句 TTS → 浏览器播放（含 barge-in）。

一条实例 = 一通电话。两条流水线线程：

```text
audio 线程    20ms PCM16 帧 → 32ms 块 → SileroVAD → Segmenter 断句
              → 段音频 → ASR → 定稿文本 → 交给 dialog 线程
dialog 线程   文本 → VoiceApp.chat_stream（增量）→ 按句切 → synth_wav
              → 一句一条 `audio` 消息 → 客户端排队播放
```

barge-in 由 **两边各做一半**：客户端听到用户声音立刻本地静音（<100ms 的
"闭嘴"只可能在客户端做），服务端在同一时刻置 abort、停止再发新的音频。
判据是 VAD 概率 **和** 短时能量同时过线，外放回声只满足前者不满足后者。

不变式（照抄 AGENTS §3）：
- 进 ASR 前是 16k / 单声道 / PCM16（重采样在客户端做，与 app.js 一致）；
- TTS 只产出 WAV 文件，本模块只负责把文件读成 PCM 发出去，服务端不播；
- TTS 引擎非线程安全，所以只经 `app.synth_wav()`（内部持 `_tts_lock`）。
"""

from __future__ import annotations

import base64
import json
import math
import queue
import threading
import time
import uuid
import wave
from pathlib import Path

import numpy as np

import paths
from call_endpoint import CallEndpoint, POLICIES

paths.install_sys_path()

from voxdesk_audio.segmenter import Segmenter  # noqa: E402
from voxdesk_audio.vad import SileroVAD  # noqa: E402

SR = 16000
"""入口采样率：客户端必须给 16k（AGENTS §3.1），与 app.js 的 resample16k 一致。"""

FRAME_MS = 20
FRAME_BYTES = SR * 2 * FRAME_MS // 1000  # 640

VAD_FRAME = 512  # SileroVAD 要 512 点（32ms @16k），audio 线程内部重组
VAD_FRAME_MS = int(round(VAD_FRAME / SR * 1000))  # 32

MAX_CALL_SECONDS = 600
MAX_UTTERANCE_SECONDS = 35
RING_SECONDS = 40

BARGE_PROB = 0.65
BARGE_RMS = 0.015
BARGE_HOLD_MS = 240
BARGE_AFTER_MS = 300  # 开播 300ms 内不判打断（避免尾音/起播爆音误判）

SENT_END = "。！？!?；;…\n"
SOFT_END = "，,、：:"
FORCE_SPLIT_CHARS = 48
MIN_SENTENCE_CHARS = 2


def _log(*args) -> None:  # 简单日志：只打状态与耗时，不打用户文本（AGENTS §7）
    print("[call]", *args, flush=True)


class _Aborted(Exception):
    """内部信号：本轮被用户打断。"""


class CallSession:
    """一通电话的全部状态。线程安全边界：`feed()/barge()/close()` 可被
    WebSocket 读线程调用，其余只在内部两个线程里跑。"""

    def __init__(
        self,
        app,
        send,
        *,
        mode: str = "general",
        conversation_id: str = "",
        use_vad: bool = True,
        endpoint_policy: str = "segmenter",
        capture_build: str | None = None,
        vad=None,
    ) -> None:
        if endpoint_policy not in POLICIES:
            raise ValueError("未知通话端点策略")
        self._endpoint_policy = endpoint_policy
        self._capture_build = capture_build
        self._capture_voice = False
        self._reply_id = None
        self._endpoint = None
        self._endpoint_failed = threading.Event()
        self._endpoint_lock = threading.RLock()
        self._app = app
        self._send = send
        self._mode = mode if mode in ("general", "companion") else "general"
        self._conversation_id = conversation_id

        self._state = "idle"
        self._closed = False
        self._abort = threading.Event()

        # `vad` 是测试缝：只要对象有 `prob(np.float32[512]) -> float` 就能注入，
        # 单测不用加载 2.2MB 的 Silero 模型（真链路仍走 paths.VAD_MODEL）。
        if vad is not None:
            self._vad = vad
        elif use_vad:
            # Online input already has its own VAD and recognizer. Keep this
            # independent barge-in monitor from competing via another ORT pool.
            if endpoint_policy == "segmenter":
                self._vad = SileroVAD(paths.VAD_MODEL)
            else:
                self._vad = SileroVAD(paths.VAD_MODEL, num_threads=1)
        else:
            self._vad = None
        self._seg = Segmenter()

        self._pcm = np.zeros(0, dtype=np.float32)
        self._pcm_start = 0  # self._pcm[0] 的绝对样本号
        self._samples_seen = 0
        self._frame_ms = 0

        self._in_q: queue.Queue = queue.Queue(maxsize=8 if endpoint_policy != "segmenter" else 0)
        self._turn_q: queue.Queue = queue.Queue(maxsize=1)

        self._barge_ms = 0
        self._barge_frames: list[tuple[float, int]] = []
        self._playback_rms = 0.0
        self._audio_started_at: float | None = None
        self._turn_open = False
        # 播放窗口：服务端发完 audio 不等于"说完了"，客户端还在按 sr 播。
        # 打断必须覆盖这段尾巴（否则最后一句播到一半就再也打断不了）。
        # 按已发 PCM 的时长估算，不新增协议。
        self._play_until = 0.0

        self._audio_thread = threading.Thread(target=self._audio_loop, name="call-audio", daemon=True)
        self._dialog_thread = threading.Thread(target=self._dialog_loop, name="call-dialog", daemon=True)

        self._started_at = time.perf_counter()
        self._call_ms = 0

    # ------------------------------------------------------------------ 生命周期

    def start(self) -> None:
        if self._endpoint_policy != "segmenter":
            manager = getattr(self._app, "turns", None)
            if manager is None:
                raise ValueError("未配置在线话轮")
            self._endpoint = CallEndpoint(manager, self._endpoint_policy,
                                          self._submit_online, self._partial_online)
            self._endpoint.start()
        self._send(
            {"t": "ready", "sr": SR, "mode": self._mode, "conversation_id": self._conversation_id,
             "endpoint_policy": self._endpoint_policy,
             **({"capture_build": self._capture_build} if self._capture_build else {})}
        )
        self._set_state("listening")
        self._audio_thread.start()
        self._dialog_thread.start()
        _log("session start", self._mode)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._abort.set()
        try:
            self._in_q.put_nowait(None)
        except queue.Full:
            pass
        with self._endpoint_lock:
            if self._endpoint is not None:
                self._endpoint.cancel()
        try:
            self._turn_q.put_nowait(None)
        except queue.Full:
            pass  # 待处理话轮本身会唤醒线程；挂断不能等待队列腾位置。
        for th in (self._audio_thread, self._dialog_thread):
            if th.is_alive():
                th.join(timeout=2.0)
        _log("session close", f"{(time.perf_counter() - self._started_at):.1f}s")

    # ------------------------------------------------------------------ 外部输入

    def feed(self, pcm16: bytes, *, sequence=None, sent_ms=None) -> None:
        """收一块客户端 16k PCM16（长度任意，内部按 20ms 重组由 VAD 决定）。"""
        if self._closed:
            return
        if (time.perf_counter() - self._started_at) > MAX_CALL_SECONDS:
            self._send({"t": "error", "code": "timeout", "msg": "通话超过 10 分钟"})
            self.close()
            return
        if self._endpoint is not None:
            if self._endpoint_failed.is_set():
                return
            try:
                self._in_q.put_nowait((pcm16, sequence, sent_ms, time.perf_counter()))
            except queue.Full:
                self._fail_endpoint("overload_call_queue")
            return
        data = bytes(pcm16)
        if len(data) % 2:
            data = data[: len(data) // 2 * 2]
        if not data:
            return
        samples = np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768.0
        self._append(samples)
        self._in_q.put(samples)

    def barge(self, played_ms: float | None = None) -> None:
        """客户端已经本地静音，通知服务端停止生成（音频不再往下发）。"""
        if self._closed or not self._turn_open:
            return
        self._trigger_barge("client", played_ms)

    def set_mode(self, mode: str | None) -> None:
        """在通话中切通用/陪伴（不挂断、不重连）。

        `mode` 是**会话属性**（`store.create(mode=...)`；提示词与语气分类都跟着它走），
        所以切模式不能只改一个字段：
        - 当前会话已经有消息 → 保留它、下一轮换一个新会话（旧会话还在侧栏/文字页）；
        - 当前会话还是空的 → 直接改它的 mode，避免侧栏堆一串没说过话的会话。
        切换时立刻停播并中止当前轮，语义与"用户打断"一致（reason="mode"）。
        """
        wanted = mode if mode in ("general", "companion") else "general"
        if self._endpoint is not None and wanted != self._mode:
            self._send({"t": "error", "code": "endpoint_mode", "msg": "请先挂断再切换人格"})
            return

        if not self._closed and wanted != self._mode:
            self._mode = wanted
            if not self._conversation_is_empty():
                self._conversation_id = ""
            self._barge_ms = 0
            self._abort.set()
            was_open = self._turn_open
            self._turn_open = False
            self._audio_started_at = None
            self._play_until = 0.0
            if was_open:  # 正在播/正在生成才需要让客户端停
                self._send({"t": "barge", "reason": "mode", "played_ms": 0})
            # 已排队的这一句是旧模式下听到的，丢弃：否则会用新提示词回答旧问题。
            while True:
                try:
                    self._turn_q.get_nowait()
                except queue.Empty:
                    break
            self._set_state("listening")
            _log("mode switch", self._mode, "conversation=" + (self._conversation_id or "(new)"))

        # 无论有没有真的变，都回 ack：前端用它对齐 mode 与会话 id。
        self._send({"t": "mode", "mode": self._mode, "conversation_id": self._conversation_id})

    def _conversation_is_empty(self) -> bool:
        if not self._conversation_id:
            return True
        store = getattr(self._app, "store", None)
        if store is None:  # 测试替身没有会话存储：保守当成"有内容"，换新会话
            return False
        try:
            chat = store.get(self._conversation_id)
        except Exception:  # noqa: BLE001 - 查不到就当不是空会话
            return False
        return not (chat.get("messages") or [])

    # ------------------------------------------------------------------ 音频线程

    def _fail_endpoint(self, reason):
        with self._endpoint_lock:
            if self._endpoint_failed.is_set():
                return
            self._endpoint_failed.set()
            self._endpoint.cancel()
            self._send({"t": "error", "code": "endpoint", "msg": "在线话轮已停止，请挂断后重试",
                        "detail": reason})

    def _capture_event(self, kind, **kwargs):
        if self._capture_build and not self._closed:
            self._send({"t": "capture_event", "kind": kind,
                        "server_mono_ms": round((time.perf_counter() - self._started_at) * 1000, 3),
                        **kwargs})

    def _partial_online(self, state):
        if not self._closed:
            self._send({"t": "partial", "text": state["partial"], "turn_id": state["turn_id"]})

    def _submit_online(self, action):
        if self._closed:
            return
        decision_clock = action.get("server_monotonic_origin_seconds")
        decision_elapsed = action.get("decision_elapsed_ms")
        self._capture_event("endpoint_commit", turn_id=action["turn_id"],
                            decision_server_mono_ms=(round((decision_clock - self._started_at) * 1000
                                                           + decision_elapsed, 3)
                                                      if decision_clock is not None and decision_elapsed is not None
                                                      else None),
                            turn_decision_elapsed_ms=decision_elapsed,
                            cutoff_sample=round(action["call_audio_cutoff_ms"] * SR / 1000),
                            reason=action["reason"], text_at_decision=action["text"])
        self._send({"t": "asr", "text": action["text"], "turn_id": action["turn_id"],
                    "endpoint_policy": self._endpoint_policy, "reason": action["reason"],
                    "audio_cutoff_ms": action["call_audio_cutoff_ms"],
                    "turn_audio_cutoff_ms": action["audio_cutoff_ms"],
                    "decision_elapsed_ms": action["decision_elapsed_ms"],
                    "silence_ms": action["silence_ms"], "scores": action["scores"]})
        try:
            self._turn_q.put_nowait((action["text"], action["turn_id"]))
        except queue.Full:
            self._capture_event("turn_outcome", turn_id=action["turn_id"], status="reply_backlog")
            self._send({"t": "error", "code": "reply_backlog", "turn_id": action["turn_id"],
                        "msg": "上一轮回复尚未结束，这一轮未发送，请重说"})

    def _audio_loop(self) -> None:
        if self._endpoint is not None:
            self._online_audio_loop()
            return
        pending = np.zeros(0, dtype=np.float32)
        while not self._closed:
            item = self._in_q.get()
            if item is None:
                break
            pending = np.concatenate([pending, item]) if pending.size else item
            while pending.size >= VAD_FRAME and not self._closed:
                block = pending[:VAD_FRAME]
                pending = pending[VAD_FRAME:]
                try:
                    self._process_block(block)
                except Exception as exc:  # noqa: BLE001 - 单帧失败不该杀整通电话
                    _log("block error", type(exc).__name__, str(exc)[:120])
                    self._send({"t": "error", "code": "audio", "msg": "音频处理失败"})

    def _online_audio_loop(self):
        while not self._closed and not self._endpoint_failed.is_set():
            try:
                packet = self._in_q.get(timeout=.032)
            except queue.Empty:
                packet = ()
            if packet is None:
                return
            with self._endpoint_lock:
                if self._closed or self._endpoint_failed.is_set():
                    return
                try:
                    if packet:
                        raw, sequence, sent_ms, arrival = packet
                        if len(raw) == VAD_FRAME * 2:
                            block = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
                            # Keep the existing playback interruption detector independent.
                            self._process_block(block)
                        self._endpoint.feed(raw, sequence, sent_ms, arrival)
                    else:
                        self._endpoint.poll()
                except Exception as exc:
                    self._fail_endpoint(str(exc) if isinstance(exc, ValueError) else type(exc).__name__)

    def _process_block(self, block: np.ndarray) -> None:
        prob = self._vad.prob(block) if self._vad is not None else 0.0
        rms = float(np.sqrt(np.mean(np.square(block)))) if block.size else 0.0
        self._frame_ms += VAD_FRAME_MS
        if self._capture_build:
            voice = prob >= .5
            if voice != self._capture_voice:
                self._capture_voice = voice
                self._capture_event("monitor_vad", active=voice,
                                    cutoff_sample=round(self._frame_ms * SR / 1000))

        now = time.perf_counter()
        frames = [(prob, self._frame_ms)]
        if self._turn_open and now < self._play_until:
            elapsed = (now - self._audio_started_at) * 1000 if self._audio_started_at else 0
            # Browser AEC removes most playback; raise the residual floor on loud output.
            floor = max(BARGE_RMS, min(0.045, self._playback_rms * 0.15))
            if prob >= BARGE_PROB and rms >= floor and elapsed >= BARGE_AFTER_MS:
                self._barge_frames.append((prob, self._frame_ms))
                self._barge_ms += VAD_FRAME_MS
                if self._barge_ms < BARGE_HOLD_MS:
                    return
                frames = self._barge_frames[:]
                self._trigger_barge("vad", elapsed)
            else:
                self._barge_frames.clear()
                self._barge_ms = 0
                frames = [(0.0, self._frame_ms)]
        else:
            self._barge_frames.clear()
            self._barge_ms = 0

        if self._endpoint is not None:
            return
        for probability, frame_ms in frames:
            for seg in self._seg.push(probability, frame_ms):
                self._on_segment(seg)

    def _on_segment(self, seg) -> None:
        turn_id = uuid.uuid4().hex if self._capture_build else None
        start = max(0, int(seg.start_ms * SR / 1000))
        end = int(seg.end_ms * SR / 1000)
        audio = self._slice(start, end)
        if audio.size < int(0.20 * SR):  # 太短：咳一声、鼠标声
            return
        self._capture_event("endpoint_commit", turn_id=turn_id,
                            cutoff_sample=round(self._frame_ms * SR / 1000),
                            reason="segmenter", text_at_decision=None,
                            segment_start_sample=start, segment_end_sample=end)
        try:
            transcript = self._app.transcribe(
                (np.clip(audio, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()
            )
        except Exception as exc:  # noqa: BLE001 - ASR 失败保持可继续通话
            _log("asr error", type(exc).__name__, str(exc)[:120])
            self._capture_event("turn_outcome", turn_id=turn_id, status="asr_error")
            self._send({"t": "error", "code": "asr", "msg": "没听清，再说一次"})
            return
        text = (transcript.get("text") or "").strip()
        self._send(
            {
                "t": "asr",
                "text": text,
                "audio_s": round(transcript.get("audio_s") or 0.0, 2),
                "asr_ms": round(transcript.get("asr_ms") or 0.0),
                **({"turn_id": turn_id} if self._capture_build else {}),
            }
        )
        if len(text) < MIN_SENTENCE_CHARS:
            self._capture_event("turn_outcome", turn_id=turn_id, status="empty_or_short_asr")
            return
        self._enqueue_text(text, turn_id)

    def _enqueue_text(self, text, turn_id=None):
        # 打断进行中的那轮：新句子排进去，dialog 线程处理完被中止的轮就会接上
        if self._turn_q.full():
            try:
                displaced = self._turn_q.get_nowait()
                if displaced is not None:
                    self._capture_event("turn_outcome", turn_id=displaced[1], status="superseded_in_reply_queue")
            except queue.Empty:
                pass
        try:
            self._turn_q.put_nowait((text, turn_id))
        except queue.Full:
            pass  # 挂断可能刚刚放入退出信号。

    def _trigger_barge(self, reason: str, played_ms: float | None = None) -> None:
        self._barge_ms = 0
        self._barge_frames.clear()
        self._abort.set()
        self._turn_open = False
        self._audio_started_at = None
        self._play_until = 0.0  # 客户端已本地静音，播放窗口立即失效
        self._capture_event("barge", reply_id=self._reply_id, reason=reason,
                            cutoff_sample=round(self._frame_ms * SR / 1000))
        self._send({"t": "barge", "reason": reason, "played_ms": round(played_ms or 0)})
        self._set_state("listening")

    # ------------------------------------------------------------------ 对话线程

    def _dialog_loop(self) -> None:
        while not self._closed:
            entry = self._turn_q.get()
            if entry is None:
                break
            if self._closed:
                break
            text, turn_id = entry
            try:
                self._run_turn(text, turn_id)
            except Exception as exc:  # noqa: BLE001 - 一轮失败不该杀整通电话
                _log("turn error", type(exc).__name__, str(exc)[:120])
                self._capture_event("turn_outcome", turn_id=turn_id, status="llm_error")
                self._send({"t": "error", "code": "llm", "msg": "这轮没答上来，再说一次"})
            finally:
                if not self._abort.is_set():
                    self._set_state("listening")

    def _run_turn(self, text: str, turn_id=None) -> None:
        self._reply_id = turn_id
        self._capture_event("reply_start", turn_id=turn_id, reply_id=turn_id)
        self._abort.clear()
        self._turn_open = True
        self._play_until = 0.0
        t_start = time.perf_counter()
        self._set_state("thinking")

        cursor = [0]  # 已合成到 reply 文本的第几个字符
        audio_sent = [0]
        stats = {"first_token_ms": None, "first_audio_ms": None, "sentences": 0}

        def on_delta(full: str) -> None:
            if self._abort.is_set():
                return
            self._send({"t": "reply", "text": full})
            if stats["first_token_ms"] is None:
                stats["first_token_ms"] = round((time.perf_counter() - t_start) * 1000)
            for sentence in _take_sentences(full, cursor):
                if self._abort.is_set():
                    return
                if self._speak_sentence(sentence, t_start, stats):
                    audio_sent[0] += 1

        result = self._app.chat_stream(
            conversation_id=self._conversation_id,
            text=text,
            mode=self._mode,
            on_delta=on_delta,
            source="mic",
        )
        self._conversation_id = result.get("conversation_id") or self._conversation_id

        if not self._abort.is_set():
            tail = result.get("reply") or ""
            for sentence in _take_sentences(tail, cursor):
                if self._abort.is_set():
                    break
                self._speak_sentence(sentence, t_start, stats)

        # 等客户端把已发的音频播完（按 PCM 时长估算）。这段里仍然算"说话中"：
        # 用户此刻开口必须能打断，否则最后一句播到一半就再也打不断。
        while not self._abort.is_set() and not self._closed:
            left = self._play_until - time.perf_counter()
            if left <= 0.05:
                break
            time.sleep(min(0.05, left))

        self._send(
            {
                "t": "metrics",
                "turn_ms": round((time.perf_counter() - t_start) * 1000),
                "first_token_ms": stats["first_token_ms"],
                "first_audio_ms": stats["first_audio_ms"],
                "sentences": stats["sentences"],
                "interrupted": self._abort.is_set(),
                "llm_ms": result.get("llm_ms"),
                "emotion": result.get("emotion"),
                # 前端退出通话后要靠它把这一通打开在文字区（ready 时还是空）。
                "conversation_id": self._conversation_id,
            }
        )
        self._capture_event("turn_outcome", turn_id=turn_id,
                            status="reply_interrupted" if self._abort.is_set() else "reply_stream_finished")
        # 验收情感联动用：终端看本轮 emotion，对照页面眉/嘴/手势变化（不打用户文本）。
        _log("turn emotion=", result.get("emotion"), "turn_ms=", round((time.perf_counter() - t_start) * 1000))
        self._turn_open = False
        self._audio_started_at = None

    def _speak_sentence(self, sentence: str, t_start: float, stats: dict) -> bool:
        text = (sentence or "").strip()
        if len(text) < MIN_SENTENCE_CHARS:
            return False
        try:
            name, tts_ms = self._app.synth_wav(text)
            sr, pcm = _wav_to_pcm(paths.OUT_DIR / name)
        except Exception as exc:  # noqa: BLE001 - 一句合成失败跳过，别憋住整轮
            _log("tts error", type(exc).__name__, str(exc)[:120])
            self._send({"t": "error", "code": "tts", "msg": "有一句没合成出来"})
            return False
        if self._abort.is_set():
            return False
        if stats["first_audio_ms"] is None:
            stats["first_audio_ms"] = round((time.perf_counter() - t_start) * 1000)
        stats["sentences"] += 1
        dur = (len(pcm) / 2.0) / max(1, sr)
        now = time.perf_counter()
        if self._play_until <= now:
            self._audio_started_at = now
            self._playback_rms = 0.0
        samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
        if samples.size:
            self._playback_rms = max(self._playback_rms, float(np.sqrt(np.mean(np.square(samples)))))
        self._play_until = max(self._play_until, now) + dur
        self._set_state("speaking")
        self._send(
            {
                "t": "audio",
                "sid": stats["sentences"],
                **({"reply_id": self._reply_id} if self._capture_build else {}),
                "sr": sr,
                "pcm": base64.b64encode(pcm).decode("ascii"),
                "ms": round(tts_ms),
                "text": text,
            }
        )
        return True

    # ------------------------------------------------------------------ 工具

    def _set_state(self, state: str) -> None:
        if state == self._state:
            return
        self._state = state
        self._send({"t": "state", "v": state})

    def _append(self, samples: np.ndarray) -> None:
        self._pcm = np.concatenate([self._pcm, samples]) if self._pcm.size else samples
        limit = RING_SECONDS * SR
        self._samples_seen += samples.size
        if self._pcm.size > limit:
            drop = self._pcm.size - limit
            self._pcm = self._pcm[drop:]
            self._pcm_start += drop

    def _slice(self, start: int, end: int) -> np.ndarray:
        lo = max(0, start - self._pcm_start)
        hi = min(self._pcm.size, end - self._pcm_start)
        if hi <= lo:
            return np.zeros(0, dtype=np.float32)
        return self._pcm[lo:hi]


# ---------------------------------------------------------------------- 文本切句


def _take_sentences(text: str, cursor: list[int]) -> list[str]:
    """从 `cursor` 起切出**已经完整**的句子，并推进游标。

    通话页必须"边到边合成"：等全文到齐再整段 TTS，首音会多等 1–2 秒。
    句末标点优先；一句话太长（>FORCE_SPLIT_CHARS）时用逗号兜底切一刀，
    否则长句会把首音拖死。
    """
    out: list[str] = []
    start = cursor[0]
    i = start
    n = len(text)
    while i < n:
        ch = text[i]
        if ch in SENT_END:
            piece = text[start : i + 1].strip()
            if piece:
                out.append(piece)
            i += 1
            start = i
            continue
        if ch in SOFT_END and (i + 1 - start) >= FORCE_SPLIT_CHARS:
            piece = text[start : i + 1].strip()
            if piece:
                out.append(piece)
            i += 1
            start = i
            continue
        if (i + 1 - start) >= FORCE_SPLIT_CHARS * 2:
            piece = text[start : i + 1].strip()
            if piece:
                out.append(piece)
            i += 1
            start = i
            continue
        i += 1
    cursor[0] = start
    return out


def _wav_to_pcm(path: Path) -> tuple[int, bytes]:
    """WAV → (采样率, PCM16 LE 字节)。TTS 只产出文件（AGENTS §3.2），这里只读文件。"""
    with wave.open(str(path), "rb") as w:
        if w.getsampwidth() != 2:
            raise ValueError(f"只支持 16-bit WAV：{path.name}")
        sr = w.getframerate()
        channels = w.getnchannels()
        frames = w.readframes(w.getnframes())
    if channels > 1:  # TTS 都是单声道；多声道只取第一声道
        arr = np.frombuffer(frames, dtype="<i2").reshape(-1, channels)
        frames = np.ascontiguousarray(arr[:, 0]).tobytes()
    return sr, frames


def pcm_to_frames(pcm: bytes, sr: int) -> int:
    """一句话有多少个 20ms 帧（给客户端预排程/测试用）。"""
    per_ms = sr * 2 / 1000.0
    return max(1, math.ceil(len(pcm) / per_ms / 20))


def dump_message(msg: dict) -> str:  # 调试用：不打 PCM 本体
    if msg.get("t") == "audio":
        return json.dumps({k: (f"<{len(msg[k])}B>" if k == "pcm" else v) for k, v in msg.items()}, ensure_ascii=False)
    return json.dumps(msg, ensure_ascii=False)
