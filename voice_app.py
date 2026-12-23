"""Web 版语音对话编排：ASR → LLM（共享工具循环）→ 可选 TTS。

**只依赖 Provider 抽象**（ADR-0012，ticket 05 contract）：本模块不 import
任何具体模型类（PiperEngine/StreamingASR/DeepSeekChat）；adapter 由组合根
`server.app()` 构造注入，未注入时经 `providers` 模块 getter 落到 Null，
调用即 fail-fast（`ProviderNotConfigured`）。
"""

from __future__ import annotations

import re
import threading
import time
import uuid
from typing import TYPE_CHECKING, Callable

if TYPE_CHECKING:
    from auto_turn import TurnManager

import avatar  # IF-10 形象驱动（旁路）
import paths
import providers
import signals

paths.install_sys_path()

from events import EventStore, message_external_key  # noqa: E402
from g1 import Memory  # noqa: E402
from llm import get_api_key  # noqa: E402
from promote import PERSONA_SECTION, PromotionStore  # noqa: E402
from prompts import system_prompt  # noqa: E402
from providers import (  # noqa: E402
    ASRProvider,
    LLMError,
    LLMProvider,
    Reply,
    ToolExecutor,
)
from recall import (  # noqa: E402
    INJECT_CHARS,
    recall_mode as resolve_recall_mode,
    recall_request_context,
)
from recall_gateway import RecallGateway  # noqa: E402
from skills import SkillStore  # noqa: E402
from store import ChatNotFound, ConversationStore  # noqa: E402
from voxdesk_tts import TTSEngine  # noqa: E402  （仅 Protocol 类型；具体引擎不在此 import）

MAX_TEXT_CHARS = 4000
HISTORY_MESSAGES = 20
HISTORY_CHARS = 12000

CONTEXT_WINDOW_CHARS = 15000
"""模型上下文窗口的字符预算（粗略字符近似，A4 会话边界用）。"""

CONTEXT_PROMOTE_CHARS = 12000
"""历史占到模型窗口 80% 的晋升边界（ADR-0002；15000 × 80% = 12000）。"""

CONTEXT_PROMOTE_STEP_CHARS = 1000
"""同一会话越过边界后，再增长这么多字符才再次触发晋升（防每轮重复边界）。"""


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
        turn_manager: TurnManager | None = None,
        event_store: EventStore | None = None,
        memory: Memory | None = None,
        tts_service: object | None = None,
        recall_mode: str | None = None,
        recall_gateway: object | None = None,
        promotion: PromotionStore | None = None,
        skills: SkillStore | None = None,
        byok_llm_factory: Callable[[str], LLMProvider] | None = None,
    ) -> None:
        """四个依赖都经 Provider seam 注入（ADR-0012，ticket 05 contract）。

        tts_engine：TTS seam（= `TTSEngine` Protocol），组合根 `server.app()`
        用 `make_engine` 构造。asr_provider：ASR seam（= `ASRProvider`
        Protocol），组合根构造 `SherpaASR`；解码/守卫/锁/计时都在 adapter 内。
        llm_provider：LLM seam（= `LLMProvider` Protocol），组合根构造
        `DeepSeekLLM`；≤3 轮工具循环在共享实现 `providers.run_tool_loop`
        （写一次），adapter 只做单轮 transport。tools：`ToolExecutor` port，
        组合根构造完整工具链；`_answer` 每轮按 web 开关取过滤视图（web=False
        只隐藏联网工具，本地 recall/read_skill 恒在）。

        不变式：**TTS 引擎非线程安全，调用方串行化**——`_tts_lock` 留在
        `synth_wav`/`warmup`，引擎自身不保证并发安全。ASR 的 `_asr_lock`
        已移入 `SherpaASR` adapter（locality），编排不再持 ASR 锁。
        **未注入 → Null**（经 `providers` 模块 getter，AvatarSink 范式），
        调用即 fail-fast `ProviderNotConfigured`；编排不自建任何具体模型。
        可选 turn_manager 由组合根注入（实现 ADR-0013）；未注入不影响
        原同步聊天/ASR。在线识别模型和锁仍归 adapter，不在编排层创建。
        可选 event_store（A1）由组合根注入；未注入时首次落事件才懒创建默认
        `EventStore()`（构造/import 不建库建表）。事件是旁路：写失败只告警，
        不影响聊天与 JSON 会话历史。
        可选 tts_service（B3）是 GSV 托管器（`GSVSupervisor`）——只读其 `status()`
        暴露给 `/api/health` 的 `tts_service`（duck-typed，缺失记 None）；编排不
        依赖它的具体类型，也不触发任何加载/探测。

        可选 recall_mode（A6）：`tool`（默认）/`inject`/`off`，见 `recall.py`
        模块 docstring。组合根按它决定是否把 `recall` 工具包进 tools；这里是
        `inject` 模式每轮注入侧的实现（`_build_messages`）。不传时读
        `VOXDESK_RECALL_MODE`（未知值回落 tool）。工具可用性边界：web 开关
        **只**过滤联网工具（web_search / web_fetch），`recall` 与 `read_skill`
        是本地工具、关掉联网后仍可用（M1 验收 3 / A7）；inject 是本地检索，
        不受 web 开关影响。
        可选 promotion（A4）由组合根注入 `PromotionStore`（与事件库同一
        SQLite 文件）；未注入时首次边界才懒创建，且路径优先取注入的事件库
        路径（测试可注入临时路径，不写仓库 data/）。构造本身不建库不写盘。
        上下文 80% 边界在 `chat` 落库后检查（`_maybe_promote_context`），
        晋升失败只告警、不影响回复；晋升只发生在边界，不在对话中途改状态。
        A5 起 `_build_messages` 每轮把 `promotion().compile_current(会话 mode)`
        作为 system **稳定前缀**（主链路；读失败回退基线并告警，见
        `_system_prefix`），`mode` 映射到对应 Persona 卡。
        可选 skills（A7）由组合根注入 `SkillStore`；未注入时懒创建默认
        `SkillStore()`（路径 `paths.SKILLS_DIR`，构造不扫描不写盘，测试可
        patch）。技能**索引**每轮常驻在 system 稳定前缀（
        `compile_current(mode, skill_index=...)`），**正文**不进入前缀，由
        模型经 `read_skill` 工具按需取；技能索引读取失败只告警、退化为无
        技能段，不影响聊天主链路。
        可选 byok_llm_factory（D2）由组合根注入（`providers.build_byok_llm`）：
        `chat(byok_key=...)` 时 `_llm_for` 为**本请求**造一个 LLMProvider，本轮
        **所有模型调用**（回答、情绪分类、晋升分类）共用它——用户 key 经服务器
        中转，不落盘/不缓存，请求结束即丢；不传 key 时 `app.llm()` 是唯一 LLM，
        行为逐字不变。工厂未注入却收到 key → `LLMError("BYOK 不受支持")`。
        """
        paths.ensure_dirs()
        self.store = ConversationStore()
        self._asr_provider: ASRProvider | None = asr_provider
        self._llm_provider: LLMProvider | None = llm_provider
        self._tools: ToolExecutor | None = tools
        self._tts: TTSEngine | None = tts_engine
        self._event_store: EventStore | None = event_store
        self._memory: Memory | None = memory
        self._tts_service: object | None = tts_service
        self._recall_mode = resolve_recall_mode(recall_mode)
        self._recall_gateway = recall_gateway
        self._promotion: PromotionStore | None = promotion
        self._skills: SkillStore | None = skills
        self._byok_llm_factory: Callable[[str], LLMProvider] | None = byok_llm_factory
        self._context_promote_marks: dict[str, int] = {}
        self._context_promote_lock = threading.Lock()
        self._tts_lock = threading.Lock()
        self.turns = turn_manager

    @property
    def recall_mode(self) -> str:
        """每轮回忆的开关（A6）：`tool` / `inject` / `off`。"""
        return self._recall_mode

    # ------------------------------------------------------------------ 模型

    def warmup(self) -> dict:
        """预热 ASR 与 TTS；**单个失败不阻塞另一个，也不抛出**（B3）。

        M1 验收要求「预热失败不阻塞 Web 启动」：ASR 模型缺失/损坏不能连累 TTS，
        TTS（如 GSV 未拉起）失败也不能让服务起不来。因此这里按 provider 分段
        try/except，结果 dict 在原有 `asr_ms`/`tts_ms` 之外新增 `asr_error`/
        `tts_error`（成功为 None，失败为 `"类型: 消息"`）——组合根据此打印警告、
        决定是否把降级包装切到 fallback。
        """
        result: dict = {
            "asr_ms": 0.0,
            "tts_ms": 0.0,
            "asr_error": None,
            "tts_error": None,
        }
        t0 = time.perf_counter()
        try:
            asr = self.asr()
            load = getattr(asr, "load", None)
            if callable(load):
                load()  # adapter 懒加载：与原 asr() 懒工厂构造 StreamingASR 的时序一致
        except Exception as exc:  # noqa: BLE001 - 预热失败不阻塞启动
            result["asr_error"] = f"{type(exc).__name__}: {exc}"
        result["asr_ms"] = round((time.perf_counter() - t0) * 1000, 1)

        t0 = time.perf_counter()
        try:
            tts = self.tts()
            # 真正合成一次，触发 Piper 的懒加载（降级包装则会在此切到 SAPI）
            with self._tts_lock:
                tts.synth("你好", paths.OUT_DIR / "_warm.wav")
        except Exception as exc:  # noqa: BLE001 - 预热失败不阻塞启动
            result["tts_error"] = f"{type(exc).__name__}: {exc}"
        result["tts_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        return result

    def asr(self) -> ASRProvider:
        """ASR seam = `ASRProvider` Protocol（`transcribe(bytes) -> Transcript`）。

        解码/守卫/`_asr_lock`/计时都在 adapter 内（ADR-0012，locality）；
        16k 单声道 PCM16 入口假设由 adapter 校验，重采样留客户端 app.js。
        未注入 → `providers.get_asr()`（默认 NullASR，调用即
        `ProviderNotConfigured`）；具体 `SherpaASR` 只由组合根构造。
        """
        if self._asr_provider is not None:
            return self._asr_provider
        return providers.get_asr()

    def tts(self) -> TTSEngine:
        """TTS seam = `TTSEngine` Protocol（`signature`/`voices()`/`synth(text, out_path)`）。

        不变式：**引擎非线程安全，调用方串行化**（`synth_wav` 持 `_tts_lock`）。
        WAV 边界：`synth` 只产出文件路径，服务端不播放。
        未注入 → `providers.get_tts()`（默认 NullTTS，调用即
        `ProviderNotConfigured`）；具体引擎只由组合根 `make_engine` 构造。
        """
        if self._tts is not None:
            return self._tts
        return providers.get_tts()

    def llm(self) -> LLMProvider:
        """LLM seam = `LLMProvider` Protocol（`complete(messages, *, tools, ...) -> Reply`）。

        命名与 asr()/tts()/tools() 一致（code-review 修复；原 llm_provider()，
        ticket 05 删掉的旧 llm() 懒工厂名字已释放）。

        ≤3 轮工具循环在共享实现 `providers.run_tool_loop`（写一次，
        ADR-0012）；`DeepSeekLLM` adapter 只做单轮 transport + 错误翻译，
        且懒构造（缺 key 时构造/health 不报错，首次 complete 才失败）。
        未注入 → `providers.get_llm()`（默认 NullLLM，调用即
        `ProviderNotConfigured`）；具体 adapter 只由组合根构造。
        """
        if self._llm_provider is not None:
            return self._llm_provider
        return providers.get_llm()

    def _llm_for(self, byok_key: str | None = None) -> LLMProvider:
        """本请求生命周期内**唯一**的 LLM：BYOK 有 key 用工厂实例，否则 `llm()`。

        `chat()` / `_regenerate_turn()` 每次请求只调用本方法一次，并把返回的
        同一个 provider 传给本轮所有模型调用（回答、情绪分类、隐式/上下文
        晋升分类）——BYOK 请求因此不会在任何一步回落到部署者 key。
        BYOK 实例由 `byok_llm_factory` 按请求构造，不写回 `self._llm_provider`，
        请求结束即丢引用。工厂未注入却收到 key → `LLMError("BYOK 不受支持")`。
        """
        if not byok_key:
            return self.llm()
        if self._byok_llm_factory is None:
            raise LLMError("BYOK 不受支持")
        return self._byok_llm_factory(byok_key)

    def tools(self) -> ToolExecutor:
        """ToolExecutor seam：web=True 的工具执行经此 port（search adapter）。

        未注入 → `providers.get_tools()`（默认 NullTools，调用即
        `ProviderNotConfigured`）；具体 `SearchTools` 只由组合根构造。
        """
        if self._tools is not None:
            return self._tools
        return providers.get_tools()

    def events(self) -> EventStore:
        """事件日志（A1）：组合根注入的事件库；未注入时首次使用才懒创建。

        **构造/import 不建库建表**：默认 `EventStore()` 只记住路径，首次
        追加/检索才打开 SQLite。事件是聊天的旁路，调用方（`_persist`）必须
        兜住它的异常。
        """
        if self._event_store is None:
            self._event_store = EventStore()
        return self._event_store

    def promotion(self) -> PromotionStore:
        """晋升与版本（A4）：组合根注入的 `PromotionStore`；未注入时懒创建。

        路径优先取 A1 事件库的 `db_path`（ADR-0001：同一个 SQLite 文件），
        事件库未注入时构造默认 `EventStore` 取路径（不写库）。构造不打开
        连接；只有会话边界晋升/用户操作才建表。
        """
        if self._promotion is None:
            db_path = None
            try:
                db_path = getattr(self.events(), "db_path", None)
            except Exception as exc:  # noqa: BLE001 - 路径推断失败退回默认路径
                print(
                    f"[voice_app] 晋升库路径推断失败（用默认路径）：{type(exc).__name__}: {exc}",
                    flush=True,
                )
            self._promotion = PromotionStore(db_path)
        return self._promotion

    def memory(self) -> Memory:
        """G1 authoritative memory, lazily bound to the same event store and local host."""
        if self._memory is None:
            from g1 import local_host
            self._memory = Memory(self.events(), local_host())
        return self._memory

    def skills(self) -> SkillStore:
        """技能库（A7）：组合根注入的 `SkillStore`；未注入时懒创建默认实例。

        默认 `SkillStore()` 只记 `paths.SKILLS_DIR`，**首次读取**才扫描目录；
        构造/import 不建目录、不写盘（测试 patch 路径或注入临时目录）。
        """
        if self._skills is None:
            self._skills = SkillStore()
        return self._skills

    # ------------------------------------------------------------------ ASR

    def transcribe(self, raw: bytes) -> dict:
        """经 `ASRProvider` seam 识别：编排只转发 bytes、拼响应 dict。

        解码（bytes→float32/32768）/奇数长截尾对齐（API.md §2.3，不报错）/
        空/太短/太长守卫（0.1–30s → `ASRError`，是 `ValueError`，server 400
        映射保留）/`_asr_lock`/计时都在 adapter。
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
        turn_trace: dict | None = None,
        track_playback: bool = False,
        regenerate_index: int | None = None,
        byok_key: str | None = None,
    ) -> dict:
        """一轮对话：解析会话 → 隐式阈值边界 → 组装消息 → LLM → 落库 → 播报。

        `regenerate_index` 给定时走**重新生成**分支（`_regenerate_turn`）：就地
        替换 store 里该下标的 assistant 回答、不追加 user；详见方法 docstring。
        `byok_key`（D2）非空时本请求用 `byok_llm_factory` 造的用户 key LLM
        （不改 `app.llm()` 状态）；None 时行为逐字不变。**一个请求生命周期内
        所有模型调用共用同一 provider**（`_llm_for` 只解析一次，随请求结束丢弃）。
        """
        if regenerate_index is not None:
            # 重新生成 = 就地替换（design §事件与候选）：用历史重新生成一条回答
            # 顶掉旧回答，不追加 user；事件库只追加、旧回答事件保留。
            return self._regenerate_turn(
                conversation_id=conversation_id,
                mode=mode,
                web=web,
                speak=speak,
                regenerate_index=regenerate_index,
                byok_key=byok_key,
            )
        text = str(text or "").strip()
        if not text:
            raise ValueError("text 为空")
        if len(text) > MAX_TEXT_CHARS:
            raise ValueError(f"单条消息超过 {MAX_TEXT_CHARS} 字")
        mode = mode if mode in ("general", "companion") else "general"

        llm = self._llm_for(byok_key)  # 本请求唯一 provider（BYOK 或注入的 seam）
        conversation_id, chat, mode, created_new = self._resolve_conversation(
            conversation_id, mode
        )
        try:
            self.store.capacity_guard(conversation_id)
            # ADR-0002「判断器认定」边界：聊天轮开始前尝试隐式阈值晋升。无 pending
            # 隐式信号时是纯本地检查、不调模型；有 pending 时分类最多一次。
            # 达到阈值的那一轮起 system 前缀含新规则（回复内容只因此改变）。
            self._maybe_promote_implicit(conversation_id, mode, llm=llm)
            with recall_request_context(uuid.uuid4().hex):
                messages = self._build_messages(chat, mode=mode, text=text, web=web)
                reply, llm_ms = self._answer(messages, web=web, llm=llm)
        except Exception:
            if created_new:
                try:
                    self.store.delete(conversation_id)
                except Exception:  # noqa: BLE001 - 清理失败不掩盖原始错误
                    pass
            raise

        emotion, emotion_ms = self._express(reply.text, mode=mode, llm=llm)
        response_id = uuid.uuid4().hex if track_playback else None
        self._persist(
            conversation_id,
            text=text,
            source=source,
            asr_ms=asr_ms,
            turn_trace=turn_trace,
            response_id=response_id,
            reply=reply,
            llm_ms=llm_ms,
            emotion=emotion,
            speak=speak,
        )
        # M1 用户故事 1：聊天消息里的隐式纠正（「别用列表」「太长了」）落一条
        # learning 信号；**不改变本轮回复**（用户消息已落库后记录，定位到上一
        # 条 assistant 回答）。阈值晋升在下一轮 _build_messages 之前发生。
        self._record_implicit_signal(
            conversation_id, history=chat.get("messages") or [], text=text
        )
        self._maybe_promote_context(
            conversation_id, mode, stored=chat.get("messages") or [],
            text=text, reply_text=reply.text, llm=llm,
        )
        audio, tts_ms, tts_error = self._speak(reply.text, speak=speak)
        return self._assemble(
            conversation_id,
            reply=reply,
            llm_ms=llm_ms,
            emotion=emotion,
            emotion_ms=emotion_ms,
            audio=audio,
            tts_ms=tts_ms,
            tts_error=tts_error,
            web=web,
            mode=mode,
            response_id=response_id,
        )

    # ------------------------------------------------- chat 的 7 个私有步骤
    # 纯结构 prefactor（ticket 01）：行为与分解前完全一致。
    # 四步全部经 Provider seam（ticket 02/03/04 expand，05 contract）。

    def _regenerate_turn(
        self,
        *,
        conversation_id: str,
        mode: str,
        web: bool,
        speak: bool,
        regenerate_index: int,
        byok_key: str | None = None,
    ) -> dict:
        """重新生成：用历史重新生成一条回答，**就地替换**被顶掉的旧回答。

        design §事件与候选：重新生成按就地替换处理，新回答顶掉旧回答，负信号
        绑定在被顶掉的那条上；事件里保留 `replaces_response` 指向旧回答，将来
        升级「两版并列」不必迁移历史。

        语义：
        - `regenerate_index` 是 store messages 的 0-based 下标，必须指向
          assistant；用它**前一条 user 消息**作为本轮提问，历史只到该提问为止
          （不含被顶掉的旧回答），因此新回答不会看到旧版本。
        - 生成后 `store.replace_turns` 原子替换那一条 assistant（不追加 user）；
          回答的 `created_at` 保留（该轮发生时间不变），其余字段（text/sources/
          usage/llm_ms/emotion/model/tts）更新为新回答。
        - 事件库**只追加**：新增一条 assistant message 事件（payload 带
          `replaced_index`/`replaces_response`），不改已有事件；因此 Recall 可能
          同时看到旧/新 assistant 文本（已知限制，报告已记录）。
        - 隐式阈值晋升钩子照常在本轮开始前执行（新规则也作用于重新生成的回答）；
          重新生成的消息**不**触发隐式纠正信号记录（不是用户新发言）。
        - 重新生成失败（LLM 错误/TTS 错误规则同 `chat`）不写存储：替换发生在
          生成成功之后。
        - BYOK（D2）与 `chat` 同口径：`_llm_for` 在本请求只解析一次，回答、
          情绪分类、晋升分类共用同一 provider，请求结束即丢。

        返回 `/api/chat` 响应 dict（形状同普通聊天，additive 带 `regenerated` /
        `regenerate_index`）。
        """
        if isinstance(regenerate_index, bool) or not isinstance(regenerate_index, int):
            raise ValueError("regenerate_index 必须是整数")
        if regenerate_index < 0:
            raise ValueError("regenerate_index 不能为负数")
        conversation_id = str(conversation_id or "").strip()
        if not conversation_id:
            raise ValueError("重新生成需要 conversation_id")
        chat = self.store.get(conversation_id)
        messages = chat.get("messages") or []
        if not 0 <= regenerate_index < len(messages):
            raise ChatNotFound("回答不存在")
        target = messages[regenerate_index]
        if not isinstance(target, dict) or target.get("role") != "assistant":
            raise ChatNotFound("回答不存在")
        question = ""
        user_index = regenerate_index - 1
        if user_index >= 0 and isinstance(messages[user_index], dict):
            if messages[user_index].get("role") == "user":
                question = str(messages[user_index].get("text") or "").strip()
        if not question:
            raise ValueError("找不到被重新生成回答对应的提问")

        mode = chat.get("mode") or mode
        mode = mode if mode in ("general", "companion") else "general"
        llm = self._llm_for(byok_key)  # 本请求唯一 provider（重新生成同样口径）
        self.store.capacity_guard(conversation_id)
        self._maybe_promote_implicit(conversation_id, mode, llm=llm)
        history = dict(chat)
        history["messages"] = messages[:regenerate_index]
        request_messages = self._build_messages(
            history, mode=mode, text=question, web=web, include_user=False
        )
        reply, llm_ms = self._answer(request_messages, web=web, llm=llm)
        emotion, emotion_ms = self._express(reply.text, mode=mode, llm=llm)
        assistant_msg = self._assistant_message(
            reply, llm_ms=llm_ms, emotion=emotion, speak=speak
        )
        assistant_msg["created_at"] = target.get("created_at") or assistant_msg["created_at"]
        if target.get("response_id"):
            assistant_msg["replaces_response"] = target.get("response_id")
        self.store.replace_turns(conversation_id, regenerate_index, assistant_msg)
        self._append_replace_event(
            conversation_id, assistant_msg, replaced_index=regenerate_index, replaced=target
        )
        audio, tts_ms, tts_error = self._speak(reply.text, speak=speak)
        result = self._assemble(
            conversation_id,
            reply=reply,
            llm_ms=llm_ms,
            emotion=emotion,
            emotion_ms=emotion_ms,
            audio=audio,
            tts_ms=tts_ms,
            tts_error=tts_error,
            web=web,
            mode=mode,
        )
        result["regenerated"] = True
        result["regenerate_index"] = regenerate_index
        return result

    def _append_replace_event(
        self,
        conversation_id: str,
        assistant_msg: dict,
        *,
        replaced_index: int,
        replaced: dict,
    ) -> None:
        """重新生成：**只追加**一条新的 assistant message 事件（旁路，失败只告警）。

        payload = 新回答消息字段 + `replaced_index`（store messages 下标）+
        `replaces_response`（被顶掉回答的 response_id，若有）。旧回答的 message
        事件不删不改（只追加原则）；投影/Recall 会同时看到旧/新文本（已知限制）。
        这里**不写** external_key：该下标已被被替换消息的稳定键占用，写同键会被
        幂等吞掉；迁移遇到已存在的 `msg:<会话>:<下标>` 键会跳过，重启不重复回填。
        """
        try:
            payload = dict(assistant_msg)
            payload["replaced_index"] = int(replaced_index)
            replaced_response = replaced.get("response_id") if isinstance(replaced, dict) else None
            if replaced_response:
                payload["replaces_response"] = replaced_response
            self.memory().record_message(
                conversation_id, "assistant", str(payload.get("text") or ""),
                request_id=f"replace:{conversation_id}:{uuid.uuid4().hex}",
                occurred_at=payload.get("created_at"),
                metadata={key: value for key, value in payload.items()
                          if key not in ("role", "text")},
            )
        except Exception as exc:  # noqa: BLE001 - 事件是旁路，失败不影响重新生成
            print(
                f"[voice_app] 重新生成事件追加失败（不影响结果）：{type(exc).__name__}: {exc}",
                flush=True,
            )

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

    def _skill_index(self) -> list[str]:
        """常驻技能索引行（A7）：`skills().index_lines()`；读取失败告警并退化。

        技能目录是用户内容（可能被删/权限坏），索引是主链路的增强而不是
        依赖：读不到就当这轮没有技能，聊天照常。
        """
        try:
            return self.skills().index_lines()
        except Exception as exc:  # noqa: BLE001 - 索引是增强，失败不阻断聊天
            print(
                f"[voice_app] 技能索引读取失败（本轮无技能索引）：{type(exc).__name__}: {exc}",
                flush=True,
            )
            return []

    def _system_prefix(self, mode: str) -> str:
        """编译注入的 system 前缀（A5/A7）：Persona/Policy + **技能索引** → 稳定文本。

        正常路径**逐字**等于 `promotion().compile_current(mode, skill_index=
        skills().index_lines())`（A4 编译：技能索引 > 规约 > Persona；不含日期/
        随机/每轮变量，可命中厂商前缀缓存——命中是软目标不是契约）。只注入
        技能**索引**（名称 + 一句话说明），正文由模型经 `read_skill` 工具按需取。
        组合根注入的 `PromotionStore` 用作长生命周期实例；未注入（测试/脚本）时
        用一次性连接读编译文本再关闭，**不**在事件库上留长连接（Windows 会锁住
        临时目录，也避免读前缀就常驻一个库句柄）。编译失败（库损坏 / 注入的
        fake 没有该能力）时回退行为基线 `【Persona】\\n + prompts.system_prompt(mode)`
        并告警：聊天是主链路，不因为读不到定制状态就整轮失败。
        """
        skill_index = self._skill_index()
        try:
            if self._promotion is not None:
                return self._promotion.compile_current(mode, skill_index=skill_index)
            promotion = PromotionStore(self.events().db_path)
            try:
                return promotion.compile_current(mode, skill_index=skill_index)
            finally:
                promotion.close()
        except Exception as exc:  # noqa: BLE001 - 注入是主链路，读不到就回退基线
            print(
                f"[voice_app] 编译注入失败（回退基线 Persona）：{type(exc).__name__}: {exc}",
                flush=True,
            )
            return f"{PERSONA_SECTION}\n{system_prompt(mode)}"

    def _build_messages(
        self, chat: dict, *, mode: str, text: str, web: bool, include_user: bool = True
    ) -> list[dict]:
        """稳定前缀（编译注入的 Persona/Policy + 技能索引）→ 关网声明 → 回忆注入 → 历史 → 本轮用户。

        A5/A7：首条 system 是 `promotion().compile_current(mode, skill_index=
        skills().index_lines())` 的**逐字稳定**文本（技能索引段在规约与 Persona
        之前；默认状态 = `【Persona】\\n` + 原 `prompts.system_prompt(mode)`，
        行为基线不漂）；每轮变化的东西（web 声明、回忆、历史、本轮 user）都
        排在稳定前缀之后，以尽量命中厂商前缀缓存。`mode` 由会话决定，映射到
        对应的 Persona 卡。技能正文不进入前缀，由 `read_skill` 工具按需取。
        `recall_mode == "inject"`（A6）时，在 system 之后、历史之前插一条
        「相关回忆」system 消息，内容来自 `recall(query=本轮用户 text)`；
        无命中不插。回忆是旁路：检索失败只告警，不改变回答/存储/TTS 行为。
        `include_user=False`（重新生成）：历史已包含本轮提问（被替换回答之前的
        user 消息），不再追加一条 user；`text` 只用于回忆检索关键词。
        """
        messages = [{"role": "system", "content": self._system_prefix(mode)}]
        if not web:
            messages.append(
                {
                    "role": "system",
                    "content": "本次会话的联网工具已关闭。不要声称你查询了网页；实时信息无法确认时请直接说明。",
                }
            )
        recall_injection = self._recall_injection(text)
        if recall_injection:
            messages.append({"role": "system", "content": recall_injection})
        messages.extend(self._recent_history(chat.get("messages") or []))
        if include_user:
            messages.append({"role": "user", "content": text})
        return messages

    def _recall_injection(self, text: str) -> str:
        """Inject the G1 host-bound prefetch; retrieval failure never breaks chat."""
        if self._recall_mode != "inject":
            return ""
        try:
            gateway = self._recall_gateway
            if gateway is None:
                gateway = RecallGateway(self.memory(), mode="inject", budget_chars=INJECT_CHARS)
            rows = gateway.prefetch(text)
            if rows is None:
                return ""
            return gateway.deliver_prefetch(rows)
        except Exception as exc:  # noqa: BLE001 - 回忆是旁路，失败不影响主链路
            print(
                f"[voice_app] 回忆检索失败（不影响聊天）：{type(exc).__name__}: {exc}",
                flush=True,
            )
            return ""

    def _answer(
        self, messages: list[dict], *, web: bool, llm: LLMProvider | None = None
    ) -> tuple[Reply, float]:
        """经 `LLMProvider` seam 单入口：工具视图按 web 开关过滤后交给共享工具循环。

        **BYOK（D2）**：BYOK provider 由调用方（`chat` / `_regenerate_turn`）在
        请求开始时经 `_llm_for` 解析一次，作为 `llm` 传入；本方法**不再自己造**
        BYOK 客户端，`llm=None` 时回落 `self.llm()`（独立调用/向后兼容）。一个
        请求内所有模型调用共用同一 provider，请求结束即丢引用。

        **工具可用性边界（code-review 修复）**：web 只过滤联网工具
        （`providers.WEB_TOOL_NAMES` = web_search / web_fetch）；本地工具
        （`recall` / `read_skill`）恒在，回忆方式由 `recall_mode` 决定（off 时
        组合根不挂 recall）。因此关掉联网后 M1 验收 3 / A7 的本地能力仍可用。
        web=True 时拿到组合根注入的同一 ToolExecutor 实例（契约不变）；
        web=False 时是 `FilteredToolExecutor` 过滤视图。共享 ≤3 轮工具循环
        （`providers.run_tool_loop`）语义不变：`tools=None` 才是单轮，这里永远
        传工具视图（可能为空 schema → transport 侧退化为单轮）。例外：工具
        seam **未注入**（NullTools）且 web=False 时没有本地工具可挂，退化为
        `tools=None` 单轮（web=True 仍 Null fail-fast，不静默跳过联网工具）。
        """
        t0 = time.perf_counter()
        executor = self.tools()
        if not web and isinstance(executor, providers.NullTools):
            # 工具 seam 未注入（测试/脚本场景）且联网关闭：本地工具也不存在，
            # 退化为单轮；web=True 仍保持 Null fail-fast（不静默跳过联网工具）。
            tools = None
        else:
            tools = providers.filter_tools_for_web(executor, web=web)
        provider = llm if llm is not None else self.llm()
        reply = provider.complete(messages, tools=tools, max_rounds=3)
        llm_ms = (time.perf_counter() - t0) * 1000
        return reply, llm_ms

    def _express(
        self, text: str, *, mode: str, llm: LLMProvider | None = None
    ) -> tuple[str, float]:
        """陪伴模式语气分类（失败兜底 neutral）+ IF-10 形象旁路。返回 (emotion, 耗时 ms)。

        `llm` 是调用方解析好的本请求 provider（BYOK 时为用户 key 实例）；
        None 时分类回落 `self.llm()`。分类失败不阻断回答，按 neutral 处理。
        """
        # 陪伴模式：用一次极短分类调用判断语气，供像素表情使用。
        emotion = "neutral"
        emotion_ms = 0.0
        if mode == "companion":
            t_emotion = time.perf_counter()
            try:
                emotion = self._classify_emotion(text, llm=llm)
            except Exception:  # noqa: BLE001 - 表情分类失败不影响主链路
                emotion = "neutral"
            emotion_ms = (time.perf_counter() - t_emotion) * 1000

        # IF-10：把这一轮的回答交给形象（当前是 NullAvatar，什么都不做）。
        # 形象是旁路，抛异常也不许影响播报；渲染器路线见 DEC-003。
        avatar.emit(text, emotion)
        return emotion, emotion_ms

    @staticmethod
    def _assistant_message(
        reply: Reply,
        *,
        llm_ms: float,
        emotion: str,
        speak: bool,
        response_id: str | None = None,
        created_at: str | None = None,
    ) -> dict:
        """一次回答 → 会话消息 dict（普通落库与重新生成共用，字段口径只写一次）。

        C2：`usage` **仅当 LLM 返回了归一化 usage 时**才落该字段（无 usage 不落
        键、不补零）。`response_id` 只在 track_playback 的回答上出现；重新生成
        的回答沿用调用方给的 `created_at`（保留被替换回答的那轮发生时间）。
        """
        message = {
            "role": "assistant",
            "text": reply.text,
            "sources": reply.sources,
            "tool_rounds": reply.tool_rounds,
            "tts": bool(speak),
            "model": reply.model,
            "first_token_ms": reply.first_token_ms,
            "llm_ms": round(llm_ms),
            "emotion": emotion,
            "created_at": created_at or time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        }
        if reply.usage is not None:
            message["usage"] = reply.usage
        if response_id is not None:
            message["response_id"] = response_id
        return message

    def _persist(
        self,
        conversation_id: str,
        *,
        text: str,
        source: str,
        asr_ms: float | None,
        reply: Reply,
        llm_ms: float,
        emotion: str,
        speak: bool,
        turn_trace: dict | None = None,
        response_id: str | None = None,
    ) -> None:
        """把本轮 user/assistant 两条消息原子追加进会话存储。

        assistant 消息带本轮归一化 `usage`（C2）：**仅当 LLM 返回了 usage 时**
        才落该字段（无 usage 不落键、不补零）；transport 原始 usage 已由
        `providers.DeepSeekLLM.complete` 归一化为 tokens 三键 + 可选
        `cache_hit_tokens`，存储层只做 JSON 透传。
        """
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        user_msg = {
            "role": "user",
            "text": text,
            "source": source if source in ("mic", "desktop", "text") else "text",
            "asr_ms": round(asr_ms or 0),
            "created_at": stamp,
        }
        assistant_msg = self._assistant_message(
            reply,
            llm_ms=llm_ms,
            emotion=emotion,
            speak=speak,
            response_id=response_id,
            created_at=stamp,
        )
        if turn_trace is not None:
            user_msg["auto_turn"] = turn_trace
        chat = self.store.append_turns(conversation_id, user_msg, assistant_msg)
        # 稳定幂等键：消息在会话 JSON messages 里的 0-based 下标（与迁移回填
        # 同一形状），重启后迁移不会重复回填已 live 落盘的消息。
        first_index = max(0, len(chat.get("messages") or []) - 2)
        self._append_message_events(
            conversation_id, user_msg, assistant_msg, first_index=first_index
        )

    def _append_message_events(
        self,
        conversation_id: str,
        user_msg: dict,
        assistant_msg: dict,
        *,
        first_index: int | None = None,
    ) -> None:
        """Append this turn to the authoritative G1 projection; failures stay non-fatal."""
        try:
            memory = self.memory()
        except Exception as exc:  # noqa: BLE001 - 事件是旁路
            print(
                f"[voice_app] G1 初始化失败（不影响聊天）：{type(exc).__name__}: {exc}",
                flush=True,
            )
            return
        for offset, message in enumerate((user_msg, assistant_msg)):
            external_key = (
                None
                if first_index is None
                else message_external_key(conversation_id, first_index + offset)
            )
            try:
                memory.record_message(
                    conversation_id, str(message.get("role") or ""),
                    str(message.get("text") or ""),
                    request_id=external_key or f"live:{conversation_id}:{uuid.uuid4().hex}",
                    occurred_at=message.get("created_at"),
                    metadata={key: value for key, value in message.items()
                              if key not in ("role", "text")},
                )
            except Exception as exc:  # noqa: BLE001 - 事件是旁路
                print(
                    f"[voice_app] G1 事件追加失败（不影响聊天）：{type(exc).__name__}: {exc}",
                    flush=True,
                )

    @staticmethod
    def _last_answer_locator(history: list[dict]) -> tuple[int, str | None]:
        """历史里最后一条 assistant 回答的定位 `(messages 下标, response_id)`。

        没有历史回答时返回 `(-1, None)`：隐式纠正仍可记录（用户在对下一次回答
        预先提要求），只是 payload 的 `answer` 为 null。
        """
        for index in range(len(history) - 1, -1, -1):
            message = history[index]
            if isinstance(message, dict) and message.get("role") == "assistant":
                response_id = message.get("response_id")
                return index, response_id if isinstance(response_id, str) else None
        return -1, None

    def _maybe_promote_implicit(
        self, conversation_id: str, mode: str, *, llm: LLMProvider | None = None
    ) -> None:
        """隐式阈值边界（ADR-0002「判断器认定」）：`_build_messages` 之前尝试晋升。

        分类器把「用户直接在聊天里说别用列表」这类信号的 facet 当**猜的属性**
        （`guessed=True`）；`promote(implicit_only=True)` 在**同一 facet 累计
        2 条**后才应用，因此轮 1/2 记信号、轮 3 起 system 前缀才含新规则
        （M1 用户故事 1）。`implicit_only` 保证普通显式候选仍只在归档/上下文
        边界晋升（本钩子不提前动它们）。

        `llm` 是调用方解析好的本请求 provider（BYOK 时为用户 key 实例）：
        分类调用因此不会回落到部署者 key；None 时回落 `self.llm()`。

        无 pending 隐式信号时是**纯本地检查**、不调 LLM；有 pending 时分类
        最多一次（分类后候选已存在，下轮不再调用）。晋升是旁路：失败只告警、
        不影响回复。隐式阈值与版本库同文件（ADR-0001），重启后状态仍在。
        连接语义与 `_system_prefix` 一致：组合根注入的 PromotionStore 复用其
        长生命周期实例；未注入（测试/脚本）时用一次性连接、用完关闭——不在
        事件库临时目录上留长连接（Windows 会锁住临时目录）。
        """
        try:
            injected = self._promotion
            promotion = injected
            if promotion is None:
                promotion = PromotionStore(self.events().db_path)
            try:
                result = promotion.promote(
                    "implicit_threshold",
                    conversation_id=conversation_id,
                    store=self.events(),
                    llm=llm if llm is not None else self.llm(),
                    mode=mode,
                    implicit_only=True,
                )
            finally:
                if injected is None:
                    promotion.close()
            if isinstance(result, dict) and result.get("changed"):
                print(
                    f"[voice_app] 隐式阈值晋升：版本 {result.get('version_id')}"
                    f"（{result.get('reason')}）",
                    flush=True,
                )
        except Exception as exc:  # noqa: BLE001 - 晋升是旁路，失败不影响回复
            print(
                f"[voice_app] 隐式阈值晋升失败（不影响回复）：{type(exc).__name__}: {exc}",
                flush=True,
            )

    def _record_implicit_signal(
        self, conversation_id: str, *, history: list[dict], text: str
    ) -> None:
        """聊天消息 → 隐式纠正信号（M1 用户故事 1；旁路，失败只告警）。

        启发式命中后经 `signals.record_implicit_signal` 追加一条
        `signal_type="implicit_correction"` 的 learning 事件，**不改变本轮
        回复内容**（调用点在 `_persist` 之后）。回答定位取本轮开始前的最后
        一条 assistant 消息；首轮没有回答时为 null。事件是旁路：任何失败都
        不能影响聊天，所以这里兜住全部异常，只打印警告。
        """
        try:
            correction = signals.detect_implicit_correction(text)
            if correction is None:
                return
            index, response_id = self._last_answer_locator(history)
            locator: dict = {}
            if index >= 0:
                locator["response_index"] = index
            if response_id is not None:
                locator["response_id"] = response_id
            signals.record_implicit_signal(
                self.events(),
                self.store,
                conversation_id=conversation_id,
                text=correction,
                **locator,
            )
        except Exception as exc:  # noqa: BLE001 - 信号是旁路，失败不影响聊天
            print(
                f"[voice_app] 隐式纠正信号记录失败（不影响聊天）：{type(exc).__name__}: {exc}",
                flush=True,
            )

    @staticmethod
    def _history_chars(messages: list[dict]) -> int:
        """会话历史总字符数（草稿估算：user/assistant 正文长度）。"""
        total = 0
        for message in messages:
            if not isinstance(message, dict):
                continue
            total += len(str(message.get("text") or ""))
        return total

    def _maybe_promote_context(
        self,
        conversation_id: str,
        mode: str,
        *,
        stored: list[dict],
        text: str,
        reply_text: str,
        llm: LLMProvider | None = None,
    ) -> None:
        """上下文 80% 边界（ADR-0002）：晋升失败只告警，不影响本轮回复。

        历史总字符（落库后的全部消息）达到 `CONTEXT_PROMOTE_CHARS` 时调用
        `promote(reason="context_window")`。同一会话在同一水位只触发一次，
        之后历史再涨 `CONTEXT_PROMOTE_STEP_CHARS` 才再次触发——避免越过边界
        后每轮都重复分类（无新候选时 promote 本身是纯本地检查，不调 LLM）。
        `llm` 是调用方解析好的本请求 provider（BYOK 时为用户 key 实例）；
        None 时回落 `self.llm()`。
        """
        try:
            history_chars = self._history_chars(stored) + len(text) + len(str(reply_text or ""))
            if history_chars < CONTEXT_PROMOTE_CHARS:
                return
            with self._context_promote_lock:
                last = self._context_promote_marks.get(conversation_id)
                if last is not None and history_chars - last < CONTEXT_PROMOTE_STEP_CHARS:
                    return
                self._context_promote_marks[conversation_id] = history_chars
            self._close_g1_boundary(conversation_id)
            result = self.promotion().promote(
                "context_window",
                conversation_id=conversation_id,
                store=self.events(),
                llm=llm if llm is not None else self.llm(),
                mode=mode,
            )
            if isinstance(result, dict) and result.get("changed"):
                print(
                    f"[voice_app] 上下文边界晋升：版本 {result.get('version_id')}"
                    f"（{result.get('reason')}）",
                    flush=True,
                )
        except Exception as exc:  # noqa: BLE001 - 晋升是旁路，失败不影响回复
            print(
                f"[voice_app] 上下文边界晋升失败（不影响回复）：{type(exc).__name__}: {exc}",
                flush=True,
            )

    def _close_g1_boundary(self, conversation_id: str) -> None:
        """Close the current G1 transcript at a session boundary, as a side path."""
        try:
            self.memory().close_latest(conversation_id)
        except Exception as exc:  # noqa: BLE001 - fact extraction must not break the reply
            print(
                f"[voice_app] G1 会话边界抽取失败（不影响回复）：{type(exc).__name__}: {exc}",
                flush=True,
            )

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
        reply: Reply,
        llm_ms: float,
        emotion: str,
        emotion_ms: float,
        audio: str | None,
        tts_ms: float,
        tts_error: str | None,
        web: bool,
        mode: str,
        response_id: str | None = None,
    ) -> dict:
        """拼 /api/chat 响应 dict（字段契约见 docs/impl/API.md）。

        C2 起**总是**带 `usage` 键（值可为 null）：有归一化 usage 时是
        `{prompt_tokens, completion_tokens, total_tokens, cache_hit_tokens?}`
        （缺失键不产出），无 usage 时为 None。A2 额度按钮据此显隐。
        """
        result = {
            "conversation_id": conversation_id,
            "reply": reply.text,
            "sources": reply.sources,
            "audio": audio,
            "tts_ms": round(tts_ms, 1),
            "tts_error": tts_error,
            "llm_ms": round(llm_ms),
            "first_token_ms": reply.first_token_ms,
            "tool_rounds": reply.tool_rounds,
            "model": reply.model,
            "usage": reply.usage,
            "emotion": emotion,
            "emotion_ms": round(emotion_ms, 1),
            "web": bool(web),
            "mode": mode,
        }
        if response_id is not None:
            result["response_id"] = response_id
        return result

    def _classify_emotion(self, text: str, *, llm: LLMProvider | None = None) -> str:
        """极短语气分类：positive / neutral / negative；失败向上抛由调用方兜底。

        复用 LLM seam 单入口 `complete(max_tokens=8, temperature=0.0)`
        （tools=None 单轮；无第二方法，ADR-0012）。`llm` 是调用方解析好的本
        请求 provider（BYOK 时为用户 key 实例）；None 时回落 `self.llm()`。
        """
        messages = [
            {
                "role": "system",
                "content": "你是语气分类器。只判断助手回复的情绪倾向，只输出一个词：positive、neutral 或 negative。不要解释，不要标点。",
            },
            {"role": "user", "content": str(text)[:1200]},
        ]
        provider = llm if llm is not None else self.llm()
        reply = provider.complete(messages, max_tokens=8, temperature=0.0)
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
            if msg.get("role") == "assistant" and (msg.get("playback") or {}).get("status") == "interrupted":
                content += "\n[此回复的语音播报被用户插话中断，实际听到的位置未知。]"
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
        # adapter 用可选 `loaded` 属性暴露该状态；无此能力的 provider（含
        # NullASR）记 False。status 只读可选能力，不触发任何加载/构造。
        asr_loaded = bool(getattr(self.asr(), "loaded", False))
        # tts_loaded 语义 = 模型是否已常驻（API.md §2.1），不是"已构造"：
        # make_engine(warmup=False) 构造后 / 缺模型加载失败后为 False，
        # warmup 成功加载后才 True。与 asr_loaded 对称，读 adapter 可选
        # `loaded` 能力（PiperEngine/SapiEngine 提供；NullTTS 等无此能力
        # 记 False）；构造器注入与模块 setter 注入都生效，只读不触发加载。
        tts_loaded = bool(getattr(self.tts(), "loaded", False))
        # model 原语义 = 首次对话构造 transport 后才非 None。LLM adapter
        # 用可选 `model` 属性暴露（DeepSeekLLM 懒构造 transport 前为 None；
        # NullLLM 无此能力 → None）。
        model = getattr(self.llm(), "model", None)
        return {
            "ok": True,
            "model": model,
            "default_model": "deepseek-flash",
            "api_key": bool(get_api_key()),
            "asr_loaded": asr_loaded,
            "tts_loaded": tts_loaded,
            "tts_engine": self._active_tts_engine_name(),
            "tts_degraded": bool(getattr(self.tts(), "degraded", False)),
            "tts_service": self._tts_service_status(),
            "search": "deepseek",
            "store": self.store.stats(),
        }

    def _active_tts_engine_name(self) -> str:
        """当前活跃 TTS 引擎名（B3：降级后是 fallback 的 http/sapi/piper）。"""
        engine = self.tts()
        name = getattr(engine, "engine_name", None)
        if not (isinstance(name, str) and name):
            name = getattr(engine, "name", None)  # 普通引擎（HttpEngine 等）用 name
        if isinstance(name, str) and name:
            return name
        return "unknown"

    def _tts_service_status(self) -> dict | None:
        """托管器状态快照（B3）；未注入/无 status 能力 → None，只读不触发探测。"""
        service = self._tts_service
        if service is None:
            return None
        status = getattr(service, "status", None)
        if not callable(status):
            return None
        try:
            return status()
        except Exception:  # noqa: BLE001 - 健康面不能因托管器异常而 500
            return None
