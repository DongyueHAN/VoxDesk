"""Web 版语音对话编排：ASR → 多轮 DeepSeek（工具）→ 可选 Piper TTS。"""

from __future__ import annotations

import re
import threading
import time
import uuid

import avatar  # IF-10 形象驱动（旁路）
import paths

paths.install_sys_path()

from llm import AgentReply, DeepSeekChat, get_api_key  # noqa: E402
from prompts import system_prompt  # noqa: E402
from providers import (  # noqa: E402
    ASRProvider,
    LegacyChatLLM,
    LLMProvider,
    SearchTools,
    SherpaASR,
    ToolExecutor,
)
from search import DeepSeekSearch  # noqa: E402
from store import ConversationStore  # noqa: E402
from voxdesk_audio import StreamingASR  # noqa: E402  （懒兜底工厂用；ticket 05 删）
from voxdesk_tts import PiperEngine, TTSEngine  # noqa: E402

MAX_TEXT_CHARS = 4000
HISTORY_MESSAGES = 20
HISTORY_CHARS = 12000


def clean_for_tts(text: str) -> str:
    """去掉 Markdown/来源标记/URL，留下适合朗读的短文本。"""
    s = str(text or "")
    s = re.sub(r"```.*?```", "", s, flags=re.S)
    s = re.sub(r"`([^`]*)`", r"\1", s)
    s = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", s)
    s = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", s)
    s = re.sub(r"https?://\S+", "", s)
    s = re.sub(r"\[\d+\]", "", s)
    s = re.sub(r"^[#>*\-+\s]+", "", s, flags=re.M)
    s = re.sub(r"[*_~]{1,3}", "", s)
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r"\n{2,}", "。", s)
    s = s.strip()
    return s[:1200]


class VoiceApp:
    def __init__(
        self,
        tts_engine: TTSEngine | None = None,
        asr_provider: ASRProvider | None = None,
        llm_provider: LLMProvider | None = None,
        tools: ToolExecutor | None = None,
    ) -> None:
        """tts_engine：经 TTS seam（= `TTSEngine` Protocol）注入的 adapter，
        由组合根 `server.app()` 用 `make_engine` 构造（ADR-0012）。
        asr_provider：经 ASR seam（= `ASRProvider` Protocol）注入的 adapter，
        组合根构造 `SherpaASR`（ticket 03）；解码/守卫/锁/计时都在 adapter 内。
        llm_provider：经 LLM seam（= `LLMProvider` Protocol）注入的 adapter，
        组合根构造 `DeepSeekLLM`（ticket 04）；≤3 轮工具循环在共享实现
        `providers.run_tool_loop`（写一次），adapter 只做单轮 transport。
        tools：经 `ToolExecutor` port 注入的工具 adapter（组合根构造
        `SearchTools`）；web=True 时传给 `complete`。

        不变式：**TTS 引擎非线程安全，调用方串行化**——`_tts_lock` 留在
        `synth_wav`/`warmup`，引擎自身不保证并发安全。ASR 的 `_asr_lock`
        已移入 `SherpaASR` adapter（locality），编排不再持 ASR 锁。
        expand–contract：不注入时 `tts()`/`asr()`/`llm_provider()`/`tools()`
        懒兜底（ticket 05 才删除）。
        """
        paths.ensure_dirs()
        self.store = ConversationStore()
        self.search = DeepSeekSearch()
        self._llm: DeepSeekChat | None = None
        self._asr_provider: ASRProvider | None = asr_provider
        self._llm_provider: LLMProvider | None = llm_provider
        self._tools: ToolExecutor | None = tools
        self._tts: TTSEngine | None = tts_engine
        self._tts_lock = threading.Lock()

    # ------------------------------------------------------------------ 模型

    def warmup(self) -> dict:
        t0 = time.perf_counter()
        asr = self.asr()
        load = getattr(asr, "load", None)
        if callable(load):
            load()  # adapter 懒加载：与原 asr() 懒工厂构造 StreamingASR 的时序一致
        asr_ms = (time.perf_counter() - t0) * 1000
        t0 = time.perf_counter()
        tts = self.tts()
        # 真正合成一次，触发 Piper 的懒加载
        with self._tts_lock:
            tts.synth("你好", paths.OUT_DIR / "_warm.wav")
        tts_ms = (time.perf_counter() - t0) * 1000
        return {"asr_ms": round(asr_ms, 1), "tts_ms": round(tts_ms, 1)}

    def asr(self) -> ASRProvider:
        """ASR seam = `ASRProvider` Protocol（`transcribe(bytes) -> Transcript`）。

        解码/守卫/`_asr_lock`/计时都在 adapter 内（ADR-0012，locality）；
        16k 单声道 PCM16 入口假设由 adapter 校验，重采样留客户端 app.js。
        expand–contract 兼容期：未注入时懒构造 `SherpaASR` 兜底（引擎仍经
        本模块的 `StreamingASR` 工厂、首次使用才加载，保原懒加载时序与
        旧调用方/测试绿）；删懒兜底与具体 import 属 ticket 05（contract）。
        """
        if self._asr_provider is None:
            self._asr_provider = SherpaASR(
                engine_factory=lambda: StreamingASR(paths.ASR_MODEL_DIR)
            )
        return self._asr_provider

    def tts(self) -> TTSEngine:
        """TTS seam = `TTSEngine` Protocol（`signature`/`voices()`/`synth(text, out_path)`）。

        不变式：**引擎非线程安全，调用方串行化**（`synth_wav` 持 `_tts_lock`）。
        WAV 边界：`synth` 只产出文件路径，服务端不播放。
        expand–contract 兼容期：未注入时仍走懒工厂构造具体 `PiperEngine`，
        保旧调用方/测试绿；删懒工厂与具体 import 属 ticket 05（contract）。
        """
        if self._tts is None:
            self._tts = PiperEngine(paths.PIPER_MODEL, warmup=True)
        return self._tts

    def llm(self) -> DeepSeekChat:
        """旧懒工厂（expand–contract 兼容兜底用；ticket 05 删）。

        构造时序原样：首次使用才构造 `DeepSeekChat`，缺 key 在此 raise。
        """
        if self._llm is None:
            self._llm = DeepSeekChat()
        return self._llm

    def llm_provider(self) -> LLMProvider:
        """LLM seam = `LLMProvider` Protocol（`complete(messages, *, tools, ...) -> Reply`）。

        ≤3 轮工具循环在共享实现 `providers.run_tool_loop`（写一次，
        ADR-0012）；`DeepSeekLLM` adapter 只做单轮 transport + 错误翻译，
        且懒构造（缺 key 时构造/health 不报错，首次 complete 才失败）。
        expand–contract 兼容期：未注入时用 `LegacyChatLLM` 懒包旧 `llm()`
        对象兜底（保旧错误语义与特征化测试绿）；删兜底属 ticket 05。
        """
        if self._llm_provider is None:
            self._llm_provider = LegacyChatLLM(self.llm())
        return self._llm_provider

    def tools(self) -> ToolExecutor:
        """ToolExecutor seam：web=True 的工具执行经此 port（search adapter）。

        expand–contract 兼容期：未注入时懒包 `self.search` 兜底
        （ticket 05 删）。
        """
        if self._tools is None:
            self._tools = SearchTools(self.search)
        return self._tools

    # ------------------------------------------------------------------ ASR

    def transcribe(self, raw: bytes) -> dict:
        """经 `ASRProvider` seam 识别：编排只转发 bytes、拼响应 dict。

        解码（bytes→float32/32768）/守卫（偶数长、0.1–30s → `ASRError`，
        是 `ValueError`，server 400 映射保留）/`_asr_lock`/计时都在 adapter。
        响应字段与 seam 前完全一致（/api/asr 契约，docs/impl/API.md）。
        """
        transcript = self.asr().transcribe(raw)
        return {
            "text": transcript.text.strip(),
            "asr_ms": round(transcript.total_ms, 1),
            "first_char_ms": round(transcript.first_char_ms, 1)
            if transcript.first_char_ms is not None
            else None,
            "audio_s": round(transcript.audio_s, 2),
        }

    # ------------------------------------------------------------------ 对话

    def chat(
        self,
        *,
        conversation_id: str = "",
        text: str = "",
        mode: str = "general",
        speak: bool = True,
        web: bool = True,
        source: str = "text",
        asr_ms: float | None = None,
    ) -> dict:
        text = str(text or "").strip()
        if not text:
            raise ValueError("text 为空")
        if len(text) > MAX_TEXT_CHARS:
            raise ValueError(f"单条消息超过 {MAX_TEXT_CHARS} 字")
        mode = mode if mode in ("general", "companion") else "general"

        conversation_id, chat, mode, created_new = self._resolve_conversation(
            conversation_id, mode
        )
        try:
            self.store.capacity_guard(conversation_id)
            messages = self._build_messages(chat, mode=mode, text=text, web=web)
            agent, llm_ms = self._answer(messages, web=web)
        except Exception:
            if created_new:
                try:
                    self.store.delete(conversation_id)
                except Exception:  # noqa: BLE001 - 清理失败不掩盖原始错误
                    pass
            raise

        emotion, emotion_ms = self._express(agent.text, mode=mode)
        self._persist(
            conversation_id,
            text=text,
            source=source,
            asr_ms=asr_ms,
            agent=agent,
            llm_ms=llm_ms,
            emotion=emotion,
            speak=speak,
        )
        audio, tts_ms, tts_error = self._speak(agent.text, speak=speak)
        return self._assemble(
            conversation_id,
            agent=agent,
            llm_ms=llm_ms,
            emotion=emotion,
            emotion_ms=emotion_ms,
            audio=audio,
            tts_ms=tts_ms,
            tts_error=tts_error,
            web=web,
            mode=mode,
        )

    # ------------------------------------------------- chat 的 7 个私有步骤
    # 纯结构 prefactor（ticket 01）：行为与分解前完全一致。
    # TTS/ASR 已经 seam 调用（ticket 02/03）；LLM seam 见 ticket 04。

    def _resolve_conversation(
        self, conversation_id: str, mode: str
    ) -> tuple[str, dict, str, bool]:
        """取已有会话（其 mode 优先）或新建；返回 (id, 会话, mode, 是否空会话)。"""
        if conversation_id:
            chat = self.store.get(conversation_id)
            mode = chat.get("mode") or mode
        else:
            chat = self.store.create(mode=mode)
            conversation_id = chat["id"]
        created_new = not chat.get("messages")
        return conversation_id, chat, mode, created_new

    def _build_messages(self, chat: dict, *, mode: str, text: str, web: bool) -> list[dict]:
        """system 提示（+关网声明）→ 截断历史 → 本轮用户消息。"""
        messages = [{"role": "system", "content": system_prompt(mode)}]
        if not web:
            messages.append(
                {
                    "role": "system",
                    "content": "本次会话的联网工具已关闭。不要声称你查询了网页；实时信息无法确认时请直接说明。",
                }
            )
        messages.extend(self._recent_history(chat.get("messages") or []))
        messages.append({"role": "user", "content": text})
        return messages

    def _answer(self, messages: list[dict], *, web: bool) -> tuple[AgentReply, float]:
        """经 `LLMProvider` seam 单入口：web=True 传 ToolExecutor（共享 ≤3 轮
        工具循环）；web=False tools=None 单轮。返回 (回答, 耗时 ms)。

        `Reply` → `AgentReply` 映射，下游（_persist/_assemble）字段契约不变
        （/api/chat 响应 dict 形状与 seam 前完全一致）。
        """
        t0 = time.perf_counter()
        reply = self.llm_provider().complete(
            messages, tools=self.tools() if web else None, max_rounds=3
        )
        agent = AgentReply(
            text=reply.text,
            sources=reply.sources,
            tool_rounds=reply.tool_rounds,
            first_token_ms=reply.first_token_ms,
            llm_ms=reply.llm_ms,
            model=reply.model,
            usage=reply.usage,
        )
        llm_ms = (time.perf_counter() - t0) * 1000
        return agent, llm_ms

    def _express(self, text: str, *, mode: str) -> tuple[str, float]:
        """陪伴模式语气分类（失败兜底 neutral）+ IF-10 形象旁路。返回 (emotion, 耗时 ms)。"""
        # 陪伴模式：用一次极短分类调用判断语气，供像素表情使用。
        # 分类失败不阻断回答，按 neutral 处理。
        emotion = "neutral"
        emotion_ms = 0.0
        if mode == "companion":
            t_emotion = time.perf_counter()
            try:
                emotion = self._classify_emotion(text)
            except Exception:  # noqa: BLE001 - 表情分类失败不影响主链路
                emotion = "neutral"
            emotion_ms = (time.perf_counter() - t_emotion) * 1000

        # IF-10：把这一轮的回答交给形象（当前是 NullAvatar，什么都不做）。
        # 形象是旁路，抛异常也不许影响播报；渲染器路线见 DEC-003。
        avatar.emit(text, emotion)
        return emotion, emotion_ms

    def _persist(
        self,
        conversation_id: str,
        *,
        text: str,
        source: str,
        asr_ms: float | None,
        agent: AgentReply,
        llm_ms: float,
        emotion: str,
        speak: bool,
    ) -> None:
        """把本轮 user/assistant 两条消息原子追加进会话存储。"""
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        user_msg = {
            "role": "user",
            "text": text,
            "source": source if source in ("mic", "desktop", "text") else "text",
            "asr_ms": round(asr_ms or 0),
            "created_at": stamp,
        }
        assistant_msg = {
            "role": "assistant",
            "text": agent.text,
            "sources": agent.sources,
            "tool_rounds": agent.tool_rounds,
            "tts": bool(speak),
            "model": agent.model,
            "first_token_ms": agent.first_token_ms,
            "llm_ms": round(llm_ms),
            "emotion": emotion,
            "created_at": stamp,
        }
        self.store.append_turns(conversation_id, user_msg, assistant_msg)

    def _speak(self, text: str, *, speak: bool) -> tuple[str | None, float, str | None]:
        """可选 TTS：失败不丢文字，错误进 tts_error。返回 (wav 名, 耗时 ms, 错误)。"""
        if not speak:
            return None, 0.0, None
        try:
            audio, tts_ms = self.synth_wav(text)
            return audio, tts_ms, None
        except Exception as exc:  # noqa: BLE001 - TTS 失败不丢文字
            return None, 0.0, f"{type(exc).__name__}: {exc}"

    def _assemble(
        self,
        conversation_id: str,
        *,
        agent: AgentReply,
        llm_ms: float,
        emotion: str,
        emotion_ms: float,
        audio: str | None,
        tts_ms: float,
        tts_error: str | None,
        web: bool,
        mode: str,
    ) -> dict:
        """拼 /api/chat 响应 dict（字段契约见 docs/impl/API.md）。"""
        return {
            "conversation_id": conversation_id,
            "reply": agent.text,
            "sources": agent.sources,
            "audio": audio,
            "tts_ms": round(tts_ms, 1),
            "tts_error": tts_error,
            "llm_ms": round(llm_ms),
            "first_token_ms": agent.first_token_ms,
            "tool_rounds": agent.tool_rounds,
            "model": agent.model,
            "emotion": emotion,
            "emotion_ms": round(emotion_ms, 1),
            "web": bool(web),
            "mode": mode,
        }

    def _classify_emotion(self, text: str) -> str:
        """极短语气分类：positive / neutral / negative；失败向上抛由调用方兜底。

        复用 LLM seam 单入口 `complete(max_tokens=8, temperature=0.0)`
        （tools=None 单轮；无第二方法，ADR-0012）。
        """
        messages = [
            {
                "role": "system",
                "content": "你是语气分类器。只判断助手回复的情绪倾向，只输出一个词：positive、neutral 或 negative。不要解释，不要标点。",
            },
            {"role": "user", "content": str(text)[:1200]},
        ]
        reply = self.llm_provider().complete(messages, max_tokens=8, temperature=0.0)
        raw = (reply.text or "").strip().lower()
        for label in ("negative", "positive", "neutral"):
            if label in raw:
                return label
        return "neutral"

    def _recent_history(self, stored: list[dict]) -> list[dict]:
        usable = [
            m
            for m in stored
            if m.get("role") in ("user", "assistant") and str(m.get("text") or "").strip()
        ][-HISTORY_MESSAGES:]
        selected: list[dict] = []
        budget = HISTORY_CHARS
        for msg in reversed(usable):
            content = str(msg.get("text") or "")
            if len(content) > budget:
                break
            selected.append({"role": msg["role"], "content": content})
            budget -= len(content)
        selected.reverse()
        return selected

    # ------------------------------------------------------------------ TTS

    def synth_wav(self, text: str) -> tuple[str, float]:
        """经 `TTSEngine` seam 合成 WAV，返回 (文件名, 耗时 ms)。

        不变式：引擎非线程安全，调用方串行化——`_tts_lock` 必须留在这里
        （AGENTS §3 硬约束 3）；WAV 是边界，只返回文件路径、服务端不播。
        """
        spoken = clean_for_tts(text)
        if not spoken:
            raise ValueError("可朗读文本为空")
        name = f"{uuid.uuid4().hex[:12]}.wav"
        path = paths.OUT_DIR / name
        with self._tts_lock:
            t0 = time.perf_counter()
            self.tts().synth(spoken, path)
            ms = (time.perf_counter() - t0) * 1000
        return name, ms

    # ------------------------------------------------------------------ 状态

    def status(self) -> dict:
        # asr_loaded 原语义 = 底层 StreamingASR 已构造（懒加载后才 True）。
        # adapter 用可选 `loaded` 属性暴露该状态；无此能力的 provider 记 False。
        asr_loaded = bool(getattr(self._asr_provider, "loaded", False))
        # model 原语义 = 首次对话构造客户端后才非 None。注入的 LLM adapter
        # 用可选 `model` 属性暴露（DeepSeekLLM 懒构造 transport 前为 None）。
        if self._llm is not None:
            model = self._llm.model
        else:
            model = getattr(self._llm_provider, "model", None)
        return {
            "ok": True,
            "model": model,
            "default_model": "deepseek-flash",
            "api_key": bool(get_api_key()),
            "asr_loaded": asr_loaded,
            "tts_loaded": self._tts is not None,
            "search": "deepseek",
            "store": self.store.stats(),
        }
