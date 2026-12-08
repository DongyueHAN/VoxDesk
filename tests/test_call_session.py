"""通话会话语义测试（call_session.py）。

**接口即测试面**（ADR-0012 的同一套做法）：
- `app` 是假 VoiceApp：`transcribe / synth_wav / chat_stream` 三个调用面；
- `vad` 是假 VAD：只回一个概率值，不加载 2.2MB 的 Silero 模型；
- 不出网、不接真模型、不占端口。真链路（真 ASR/TTS/WebSocket）在
  `/tmp/e2e_call.py` 里手工跑过一轮，见 CHANGELOG 的通话页条目。

测的是五件**可观察行为**：
1. 一段语音 + 静音 → 一句 ASR → 一轮回复 → 至少一个 audio 帧 → metrics；
2. 播报中用户开口 → `barge{reason:"vad"}`，且之后不再有 audio；
3. 客户端本地静音后发 barge → `barge{reason:"client"}`；
4. 咳一声（<200ms）不产生一轮对话；
5. 挂断后线程退出、不再发送。

跑法（仓库根）：
    ../venv/bin/python -m unittest tests.test_call_session -v
"""

from __future__ import annotations

import math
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

import numpy as np  # noqa: E402

import call_session  # noqa: E402
import paths  # noqa: E402

SR = 16000
BLOCK_MS = 32


def speech(seconds: float, freq: float = 300.0, amp: float = 0.3) -> bytes:
    n = int(seconds * SR)
    t = np.arange(n, dtype=np.float32) / SR
    return (amp * np.sin(2 * math.pi * freq * t) * 32767.0).astype("<i2").tobytes()


def silence(seconds: float) -> bytes:
    return np.zeros(int(seconds * SR), dtype="<i2").tobytes()


class FakeVAD:
    """按块能量判人声；显式设 `vad.value` 后固定返回该值。

    默认走能量判定而不是"测试里手动翻值"：`feed()` 是异步入队，手动翻值会和
    音频线程抢时序（线程滞后时整段语音都被判成静音）——那是测试的竞态，不是代码的。
    """

    def __init__(self, value: float | None = None) -> None:
        self.value = value
        self.blocks = 0

    def prob(self, block) -> float:
        self.blocks += 1
        if self.value is not None:
            return self.value
        if not len(block):
            return 0.0
        rms = float(np.sqrt(np.mean(np.square(block))))
        return 0.9 if rms > 0.08 else 0.0


class FakeApp:
    """VoiceApp 的三个调用面。全部记录调用次数，供断言。"""

    def __init__(
        self,
        *,
        text: str = "你好，我想问个事。",
        sentences: tuple[str, ...] = ("第一句话。", "第二句话。"),
        audio_s: float = 0.30,
        delay: float = 0.0,
    ) -> None:
        self.text = text
        self.sentences = sentences
        self.audio_s = audio_s
        self.delay = delay
        self.transcribe_calls: list[bytes] = []
        self.synth_calls: list[str] = []
        self.chat_calls: list[str] = []
        self.chat_args: list[dict] = []
        self._n = 0

    # ASRProvider
    def transcribe(self, pcm16: bytes) -> dict:
        self.transcribe_calls.append(pcm16)
        return {
            "text": self.text,
            "asr_ms": 5.0,
            "first_char_ms": 3.0,
            "audio_s": len(pcm16) / (SR * 2),
        }

    # 写 WAV（内容无所谓，服务端只负责切片发出去；AGENTS §3.2 服务端不播）
    def synth_wav(self, text: str) -> tuple[str, float]:
        self.synth_calls.append(text)
        self._n += 1
        name = f"fake_{self._n}.wav"
        n = int(self.audio_s * SR)
        with wave.open(str(paths.OUT_DIR / name), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(SR)
            w.writeframes(np.zeros(n, dtype="<i2").tobytes())
        return name, 5.0

    # 流式 LLM（回调传累积全文，与 voice_app.chat_stream 一致）
    def chat_stream(self, *, conversation_id="", text="", mode="general", on_delta=None, source="text", asr_ms=None):
        self.chat_calls.append(text)
        self.chat_args.append(
            {"conversation_id": conversation_id, "text": text, "mode": mode, "source": source}
        )
        full = ""
        for s in self.sentences:
            if self.delay:
                time.sleep(self.delay)
            full += s
            if on_delta:
                on_delta(full)
        return {
            "conversation_id": "c-fake",
            "reply": full,
            "llm_ms": 10.0,
            "first_token_ms": 5.0,
            "emotion": "neutral",
            "emotion_ms": 0.0,
        }


class Collector:
    """send 回调：把消息收进列表，供断言与轮询。"""

    def __init__(self) -> None:
        self.msgs: list[dict] = []
        self.lock = threading.Lock()

    def __call__(self, msg: dict) -> None:
        with self.lock:
            self.msgs.append(msg)

    def of(self, t: str) -> list[dict]:
        with self.lock:
            return [m for m in self.msgs if m.get("t") == t]

    def find(self, pred, timeout: float = 3.0):
        end = time.time() + timeout
        while time.time() < end:
            with self.lock:
                for m in self.msgs:
                    if pred(m):
                        return m
            time.sleep(0.01)
        return None

    def index(self, target) -> int:
        with self.lock:
            for i, m in enumerate(self.msgs):
                if m is target:
                    return i
        return -1


class CallSessionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = mock.patch.object(paths, "OUT_DIR", Path(self.tmp.name))
        patcher.start()
        self.addCleanup(patcher.stop)

    def make(self, app=None, vad=None, **kw) -> tuple[call_session.CallSession, Collector, FakeVAD]:
        app = app or FakeApp(**kw)
        vad = vad or FakeVAD()
        out = Collector()
        session = call_session.CallSession(app, out, use_vad=False, vad=vad)
        session.start()
        self.addCleanup(session.close)
        return session, out, vad

    def feed_blocks(self, session, pcm: bytes) -> None:
        step = SR * 2 * BLOCK_MS // 1000
        for i in range(0, len(pcm), step):
            session.feed(pcm[i : i + step])

    # ------------------------------------------------------------------ 1. 正常一轮

    def test_segment_makes_one_turn(self) -> None:
        app = FakeApp()
        session, out, vad = self.make(app)
        self.feed_blocks(session, speech(0.9))
        self.feed_blocks(session, silence(0.9))

        asr = out.find(lambda m: m.get("t") == "asr", 3)
        self.assertIsNotNone(asr, out.msgs)
        self.assertEqual(asr["text"], app.text)
        self.assertTrue(app.transcribe_calls)

        audio = out.find(lambda m: m.get("t") == "audio", 3)
        self.assertIsNotNone(audio, out.msgs)
        self.assertEqual(audio["sr"], SR)
        self.assertTrue(audio["pcm"])

        met = out.find(lambda m: m.get("t") == "metrics", 3)
        self.assertIsNotNone(met, out.msgs)
        self.assertIsNotNone(met["first_audio_ms"])
        self.assertFalse(met["interrupted"])
        self.assertEqual(len(app.chat_calls), 1)
        # 每句一个 audio，且一句话只合成一次
        self.assertEqual(len(out.of("audio")), len(app.sentences))

    # ------------------------------------------------------------------ 2. VAD 打断

    def test_vad_barge_stops_speaking(self) -> None:
        app = FakeApp(sentences=("第一句长一点。", "第二句。", "第三句。"), audio_s=0.60)
        session, out, vad = self.make(app)
        self.feed_blocks(session, speech(0.9))
        self.feed_blocks(session, silence(0.9))

        first_audio = out.find(lambda m: m.get("t") == "audio", 3)
        self.assertIsNotNone(first_audio, out.msgs)
        # BARGE_AFTER_MS=300：开播 300ms 内不判打断（防起播爆音）
        time.sleep(0.35)
        self.feed_blocks(session, speech(0.6))

        barge = out.find(lambda m: m.get("t") == "barge", 3)
        self.assertIsNotNone(barge, out.msgs)
        self.assertEqual(barge["reason"], "vad")
        i = out.index(barge)
        time.sleep(0.4)
        after = [m for m in out.msgs[i:] if m.get("t") == "audio"]
        self.assertEqual(after, [])
        met = out.find(lambda m: m.get("t") == "metrics", 3)
        self.assertTrue(met and met["interrupted"])

    def test_playback_residual_does_not_interrupt_or_reach_segmenter(self) -> None:
        session, out, _ = self.make(FakeApp(), vad=FakeVAD(value=0.95))
        now = time.perf_counter()
        session._turn_open = True
        session._audio_started_at = now - 1
        session._play_until = now + 10
        session._playback_rms = 0.3
        with mock.patch.object(session._seg, "push", return_value=[]) as push:
            for _ in range(20):
                session._process_block(np.full(call_session.VAD_FRAME, 0.025, dtype=np.float32))
            self.assertTrue(all(call.args[0] == 0.0 for call in push.call_args_list))
            self.assertFalse(out.of("barge"))

            for _ in range(8):
                session._process_block(np.full(call_session.VAD_FRAME, 0.12, dtype=np.float32))
            self.assertEqual(out.of("barge")[0]["reason"], "vad")
            self.assertEqual(sum(call.args[0] == 0.95 for call in push.call_args_list), 8)

    # ------------------------------------------------------------------ 3. 客户端打断

    def test_client_barge(self) -> None:
        app = FakeApp(sentences=("第一句长一点。", "第二句。", "第三句。"), audio_s=0.60)
        session, out, vad = self.make(app)
        self.feed_blocks(session, speech(0.9))
        self.feed_blocks(session, silence(0.9))
        self.assertIsNotNone(out.find(lambda m: m.get("t") == "audio", 3), out.msgs)

        session.barge(played_ms=120)
        barge = out.find(lambda m: m.get("t") == "barge", 2)
        self.assertIsNotNone(barge, out.msgs)
        self.assertEqual(barge["reason"], "client")
        self.assertEqual(barge["played_ms"], 120)
        met = out.find(lambda m: m.get("t") == "metrics", 3)
        self.assertTrue(met and met["interrupted"])

    # ------------------------------------------------------------------ 4. 短促噪音

    def test_short_blip_is_ignored(self) -> None:
        app = FakeApp()
        session, out, vad = self.make(app)
        # 单帧（32ms）的"咳一声"。注意 `min_speech_ms=250` 是**含 pad** 的：
        # `Segmenter` 前后各补 100ms，所以 150ms 的短音实际能凑到 ~380ms 成段
        # （见 segmenter._close）；要测"不算一句话"就得用 ≤1 帧。
        self.feed_blocks(session, speech(0.032))
        self.feed_blocks(session, silence(0.9))
        time.sleep(0.3)
        self.assertEqual(out.of("asr"), [])
        self.assertEqual(app.transcribe_calls, [])

    # ------------------------------------------------------------------ 5. 挂断

    def test_close_stops_threads(self) -> None:
        session, out, vad = self.make(FakeApp(sentences=("很长的一句。",) * 4, audio_s=0.8))
        self.feed_blocks(session, speech(0.9))
        self.feed_blocks(session, silence(0.9))
        self.assertIsNotNone(out.find(lambda m: m.get("t") == "asr", 3), out.msgs)

        t0 = time.perf_counter()
        session.close()
        self.assertLess(time.perf_counter() - t0, 2.5)
        n = len(out.msgs)
        time.sleep(0.3)
        self.assertEqual(len(out.msgs), n, "挂断后不应再发消息")


class SentenceSplitTests(unittest.TestCase):
    def test_sentences_by_punctuation(self) -> None:
        cursor = [0]
        text = "你好。今天天气不错，我们出去走走吧！"
        self.assertEqual(call_session._take_sentences(text, cursor), ["你好。", "今天天气不错，我们出去走走吧！"])
        self.assertEqual(cursor[0], len(text))

    def test_incomplete_tail_waits(self) -> None:
        cursor = [0]
        self.assertEqual(call_session._take_sentences("你好。还没说完", cursor), ["你好。"])
        self.assertEqual(call_session._take_sentences("你好。还没说完", cursor), [])
        self.assertEqual(call_session._take_sentences("你好。还没说完。", cursor), ["还没说完。"])

    def test_soft_split_when_long(self) -> None:
        # 超过 48 字还没遇到句号 → 用逗号切一刀，否则首音会被长句拖死
        cursor = [0]
        text = "啊" * 50 + "，" + "后面还有一句。"
        out = call_session._take_sentences(text, cursor)
        self.assertEqual(len(out), 2)
        self.assertTrue(out[0].endswith("，"))
        self.assertLessEqual(len(out[0]), 51)
        self.assertEqual(out[1], "后面还有一句。")

    def test_hard_split_without_punctuation(self) -> None:
        cursor = [0]
        out = call_session._take_sentences("啊" * 120, cursor)
        self.assertEqual(len(out), 1)
        self.assertLessEqual(len(out[0]), 100)

    def test_single_punct_returned_filtered_later(self) -> None:
        # 切句层不丢东西（游标要能前进）；太短的片段在 _speak_sentence 里被跳过
        cursor = [0]
        self.assertEqual(call_session._take_sentences("。", cursor), ["。"])
        self.assertEqual(cursor[0], 1)


class WavTests(unittest.TestCase):
    def test_stereo_takes_first_channel(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "s.wav"
            with wave.open(str(path), "wb") as w:
                w.setnchannels(2)
                w.setsampwidth(2)
                w.setframerate(SR)
                left = np.full(8, 1000, dtype="<i2")
                right = np.full(8, -1000, dtype="<i2")
                w.writeframes(np.stack([left, right], axis=1).tobytes())
            sr, pcm = call_session._wav_to_pcm(path)
            self.assertEqual(sr, SR)
            self.assertEqual(len(pcm), 16)
            self.assertEqual(np.frombuffer(pcm, dtype="<i2").tolist(), [1000] * 8)

    def test_rejects_8bit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "s.wav"
            with wave.open(str(path), "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(1)
                w.setframerate(SR)
                w.writeframes(b"\x80" * 8)
            with self.assertRaises(ValueError):
                call_session._wav_to_pcm(path)


class FakeStore:
    """只实现 `get`：切模式要靠它判断"这个会话是不是还空着"。"""

    def __init__(self, empty_ids=()) -> None:
        self.empty_ids = set(empty_ids)

    def get(self, chat_id: str) -> dict:
        messages = [] if chat_id in self.empty_ids else [{"role": "user", "content": "x"}]
        return {"id": chat_id, "messages": messages}


class ModeSwitchTests(unittest.TestCase):
    """通话中切通用/陪伴：不换页，但 mode 是会话属性，必须换对会话。"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = mock.patch.object(paths, "OUT_DIR", Path(self.tmp.name))
        patcher.start()
        self.addCleanup(patcher.stop)

    def make(self, app, *, mode="general", conversation_id=""):
        vad = FakeVAD()
        out = Collector()
        session = call_session.CallSession(
            app, out, mode=mode, conversation_id=conversation_id, use_vad=False, vad=vad
        )
        session.start()
        self.addCleanup(session.close)
        return session, out, vad

    def run_one_turn(self, session, vad, out, timeout=4.0):
        self.feed_blocks(session, speech(0.9))
        self.feed_blocks(session, silence(0.9))
        return out.find(lambda m: m.get("t") == "metrics", timeout)

    def feed_blocks(self, session, pcm: bytes) -> None:
        step = SR * 2 * BLOCK_MS // 1000
        for i in range(0, len(pcm), step):
            session.feed(pcm[i : i + step])

    def test_empty_conversation_only_changes_mode(self) -> None:
        app = FakeApp()
        app.store = FakeStore(empty_ids={"c-empty"})
        session, out, vad = self.make(app, conversation_id="c-empty")

        session.set_mode("companion")

        ack = out.find(lambda m: m.get("t") == "mode", 2)
        self.assertIsNotNone(ack, out.msgs)
        self.assertEqual(ack["mode"], "companion")
        self.assertEqual(ack["conversation_id"], "c-empty", "空会话应该直接改 mode，不新建")
        self.assertEqual(out.of("barge"), [], "没在播就不该发 barge")

        self.assertIsNotNone(self.run_one_turn(session, vad, out), out.msgs)
        self.assertEqual(app.chat_args[-1]["mode"], "companion")
        self.assertEqual(app.chat_args[-1]["conversation_id"], "c-empty")

    def test_conversation_with_messages_starts_a_new_one(self) -> None:
        app = FakeApp()
        app.store = FakeStore()  # 只有 c-empty 算空，c-fake 有消息
        session, out, vad = self.make(app)

        self.assertIsNotNone(self.run_one_turn(session, vad, out), out.msgs)
        self.assertEqual(session._conversation_id, "c-fake")

        session.set_mode("companion")

        ack = out.find(lambda m: m.get("t") == "mode", 2)
        self.assertEqual(ack["conversation_id"], "", "有消息的会话要留旧的开新的")

        self.assertIsNotNone(self.run_one_turn(session, vad, out), out.msgs)
        self.assertEqual(app.chat_args[-1]["mode"], "companion")
        self.assertEqual(app.chat_args[-1]["conversation_id"], "", "新一轮应该开新会话")

    def test_switch_while_speaking_stops_audio(self) -> None:
        app = FakeApp(
            sentences=("一" * 20 + "。", "二" * 20 + "。", "三" * 20 + "。"),
            audio_s=0.5,
            delay=0.05,
        )
        app.store = FakeStore()
        session, out, vad = self.make(app)

        self.feed_blocks(session, speech(0.9))
        self.feed_blocks(session, silence(0.9))
        self.assertIsNotNone(out.find(lambda m: m.get("t") == "audio", 3), out.msgs)

        before = len(out.of("audio"))
        session.set_mode("companion")
        barge = out.find(lambda m: m.get("t") == "barge", 2)
        self.assertIsNotNone(barge, out.msgs)
        self.assertEqual(barge["reason"], "mode")

        time.sleep(0.3)
        self.assertEqual(len(out.of("audio")), before, "切模式后不该再往下发音频")

    def test_same_or_unknown_mode_just_acks(self) -> None:
        app = FakeApp()
        app.store = FakeStore()
        session, out, _ = self.make(app)

        session.set_mode("general")
        session.set_mode("bogus")
        acks = out.of("mode")
        self.assertEqual([a["mode"] for a in acks], ["general", "general"])
        self.assertEqual(out.of("barge"), [])


if __name__ == "__main__":
    unittest.main()
