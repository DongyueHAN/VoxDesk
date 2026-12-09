"""VoxDesk-Web：浏览器语音对话 + DeepSeek 联网工具 + Piper 播报 + 本地会话存储。

只用标准库。模型、ASR、TTS 源码和模型都在本仓库内，外部目录只读。
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, unquote, urlparse

ROOT = Path(__file__).resolve().parent
STATIC = ROOT / "static"
OUT = ROOT / "out"
OUT.mkdir(exist_ok=True)

sys.path.insert(0, str(ROOT))

import events  # noqa: E402
import llm_templates  # noqa: E402
import paths  # noqa: E402
import promote  # noqa: E402
import signals  # noqa: E402
import timbre  # noqa: E402
import voice_app  # noqa: E402  （import 时装好 tts/audio 的 sys.path）
from llm import DeepSeekError, build_transport, get_api_key, load_env  # noqa: E402
from providers import DeepSeekLLM, LLMError, SearchTools, SherpaASR  # noqa: E402
from recall import RecallToolExecutor, recall_mode  # noqa: E402
from skills import SkillStore, SkillsToolExecutor  # noqa: E402
from store import StoreError  # noqa: E402
from auto_turn import TurnError, TurnManager  # noqa: E402
from turn_scorer import SmartTurnProcess  # noqa: E402
from voxdesk_tts import (  # noqa: E402
    FallbackTTSEngine,
    GSVSupervisor,
    TTSConfig,
    load_config,
    make_engine,
)

MAX_ASR_BYTES = 2 * 1024 * 1024
MAX_TIMBRE_BYTES = 2 * 1024 * 1024
MAX_JSON_BYTES = 128 * 1024

_TRUE_STRINGS = frozenset({"1", "true", "yes"})
_FALSE_STRINGS = frozenset({"0", "false", "no"})


def _as_bool(value: object, default: bool) -> bool:
    """把 JSON 值/查询参数显式解析为布尔（S1，旧 API.md §8 #3）。

    JSON 布尔照用；字符串 ``true/false/0/1/yes/no`` 大小写不敏感；数字
    0/1 对应假/真；缺失（None）与未知值一律返回 ``default``——不抛 400，
    保持既有宽进兼容。

    **与 `tts/config.py` 的 bool 解析有意不统一**：这里是 HTTP 入参的宽进口径
    （未知值回落默认、不报错，保持既有 API 兼容），TTS 配置是启动期配置、坏值
    必须 fail-fast（非法 bool 抛 ValueError 并带字段名）。两个域的错误策略不同，
    共用一个解析器只会把启动期校验和 HTTP 兼容混在一起。
    """
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        text = value.strip().lower()
        if text in _TRUE_STRINGS:
            return True
        if text in _FALSE_STRINGS:
            return False
        return default
    if isinstance(value, (int, float)):
        if value == 0:
            return False
        if value == 1:
            return True
    return default


APP: voice_app.VoiceApp | None = None
_wavs: dict[str, Path] = {}
_wav_lock = threading.Lock()


_web_key_lock = threading.Lock()
_restart_event = threading.Event()
_server_generation = secrets.token_hex(12)
_web_providers = {
    "deepseek": "DeepSeek",
    "openai": "OpenAI",
    "claude": "Anthropic Claude",
    "qwen": "通义千问（阿里云百炼）",
    "glm": "智谱 GLM",
}


def _read_web_llm() -> tuple[str, str]:
    try:
        value = json.loads(paths.WEB_LLM_CONFIG.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return "", ""
    if not isinstance(value, dict) or value.get("provider") not in _web_providers or not value.get("key"):
        raise ValueError("本机 API 密钥配置无效")
    return value["provider"], value["key"]


def _llm_for_web_config(provider: str, key: str):
    if key:
        template = llm_templates.BY_NAME[provider]
        return DeepSeekLLM(transport_factory=lambda: build_transport(
            template=template, api_key=key, base_url=template.default_base_url,
        ))
    if os.environ.get("VOXDESK_LLM", "").strip().lower() == "echo":
        from call_dev import EchoLLM

        return EchoLLM()
    return DeepSeekLLM()


def _save_web_llm(provider: str, key: str) -> None:
    path = paths.WEB_LLM_CONFIG
    if not key:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", prefix=path.name + ".", dir=path.parent, delete=False
    )
    staged = Path(handle.name)
    try:
        with handle:
            json.dump({"provider": provider, "key": key}, handle)
        staged.replace(path)
    finally:
        staged.unlink(missing_ok=True)


def _web_key_status() -> dict:
    provider, key = _read_web_llm()
    demo = os.environ.get("VOXDESK_LLM", "").strip().lower() == "echo"
    return {
        "saved": bool(key),
        "provider": provider or "deepseek",
        "providers": _web_providers,
        "mode": "api" if key else "demo" if demo else "configured" if get_api_key() else "missing",
        "generation": _server_generation,
    }


def _build_tts_engine(config: TTSConfig):
    """按配置造 TTS 引擎；`http` 默认包降级到 SAPI（B3 降级入口）。

    primary 恒为配置选中的引擎。`engine == "http"` 且 `fallback_enabled`
    （默认 True）时用 `FallbackTTSEngine` 包一个 sapi 备用引擎：GSV 挂掉/未就绪
    时声音不断。用户尚未提供参考音频（`engine_ready()` 为 False，M1 现状）时
    包装器**初始即降级**——首个 synth 直接走 SAPI，不干等 HTTP 超时。
    piper/sapi 引擎不做包装（它们进程内就绪，失败即失败）。
    """
    # v1 通话页移植：VOXDESK_TTS 强制指定（piper/sapi/say）。Mac 开发机跑通话页
    # 显式 VOXDESK_TTS=say（sapi/GSV 都只在 Windows 就绪）；不做平台自动兜底，
    # 保持组合根契约测试（默认 http / 降级 sapi）跨平台不变。
    override = (os.environ.get("VOXDESK_TTS") or "").strip().lower()
    if override == "qwen-clear":
        port = int(os.environ.get("VOXDESK_QWEN_PORT", "18836"))
        return make_engine(
            "http", base_url=f"http://127.0.0.1:{port}", timeout=45,
            ref_audio_path="qwen-clear.wav", warmup=False,
        )
    if override == "say":
        voice = os.environ.get("VOXDESK_SAY_VOICE", "Flo (中文（中国大陆）)")
        primary = make_engine("say", voice=voice, warmup=False)
        fallback = make_engine("say", voice="Tingting", warmup=False)
        return FallbackTTSEngine(primary, fallback)
    if override:
        return make_engine(override, config=config, warmup=False)
    primary = make_engine(config.engine, config=config, warmup=False)
    if config.engine != "http" or not config.fallback_enabled:
        return primary
    fallback = make_engine("sapi", config=config, warmup=False)
    if config.engine_ready():
        return FallbackTTSEngine(primary, fallback)
    return FallbackTTSEngine(
        primary,
        fallback,
        degraded=True,
        fallback_reason="缺少参考音频或逐字稿（用户未配置），已回落到系统音色",
    )


def app(
    config: TTSConfig | None = None,
    *,
    supervisor: object | None = None,
) -> voice_app.VoiceApp:
    """**唯一组合根**（ADR-0012，ticket 05 contract）：构造全部 adapter 并
    经 seam 注入编排；voice_app 不再 import/构造任何具体模型类，未注入
    只会落到 Null（fail-fast ProviderNotConfigured）。换模型只动这里。

    TTS（B2/B3）：引擎由 `data/tts_config.json` 选择（默认 http = GSV 参考音色，
    可配 piper/sapi；见 `voxdesk_tts.config`）。`make_engine(warmup=False)` 构造
    不加载模型，加载发生在 main() 的 warmup() 首次 synth；引擎非线程安全，
    串行化由 voice_app 的 _tts_lock 负责。`http` 默认经 `FallbackTTSEngine`
    包一层 SAPI 降级（`fallback_enabled=false` 可关）；`supervisor`（可选，B3
    托管器）注入 VoiceApp 只用于 `/api/health` 的 `tts_service` 只读状态。
    `config`（可选）由 `main()` 的准备阶段传入，避免重复读配置/重复解析。
    ASR（ticket 03）：SherpaASR 构造同样不加载模型——底层 StreamingASR 在
    首次 transcribe/load() 才懒构造（保持原懒加载时序）；缺模型时
    app()/health 不报错（asr_loaded=False），加载失败只在 warmup/首次识别。
    _asr_lock 在 SherpaASR adapter 内，调用方可并发。
    LLM（ticket 04）：DeepSeekLLM 构造**不构造 DeepSeekChat**（其 __init__
    缺 API key 会 raise）——首次 complete 才懒构造 transport（保持原懒构造
    时序）；缺 key 时 app()/health 不报错（api_key=false），失败只在首次
    对话。≤3 轮工具循环在共享实现 providers.run_tool_loop（写一次），
    adapter 只做单轮 transport。
    SearchTools（ToolExecutor adapter）构造不发网络请求。
    事件库（A1）：构造 `EventStore` 并在这里做一次遗留 JSON 会话回填
    （`migrate_legacy_store` 幂等，失败只打印警告、不阻塞启动），然后注入
    `VoiceApp`——事件是聊天的旁路，组合根负责开库与 day-zero 迁移。
    晋升与版本（A4）：构造 `PromotionStore(event_store.db_path)`，与事件日志
    **同一个 SQLite 文件**（ADR-0001），注入 `VoiceApp`；归档边界由本文件的
    archive 路由触发晋升，上下文 80% 边界由 `VoiceApp.chat` 触发。
    回忆（A6）：`VOXDESK_RECALL_MODE` 决定检索怎么用——`tool`（默认）用
    `RecallToolExecutor` 在 `SearchTools` 上组合出 `recall(query)` 工具再注入；
    `inject` 不挂工具、由 `VoiceApp` 每轮注入；`off` 两者都不做。工具模式与
    `VoiceApp` 共用同一个 `EventStore` 实例（读侧投影一致）；读配置前先
    `load_env()`，让 `.env` 里的 `VOXDESK_RECALL_MODE` 生效。
    技能（A7）：构造**一个** `SkillStore()`（默认 `paths.SKILLS_DIR`，gitignored
    用户内容；构造不扫描不写盘），注入 `VoiceApp`（`skills=`，`_system_prefix`
    用它的 `index_lines()` 让技能索引常驻编译前缀），并把它包进工具链
    `SkillsToolExecutor(RecallToolExecutor(SearchTools, event_store), skill_store)`
    ——`read_skill` 工具按需取正文；索引与正文共用同一 store，口径一致。
    工具可用性边界（code-review 修复）：组合根只表达**一条全量工具链**；
    `voice_app._answer` 每轮按 web 开关取 `providers.filter_tools_for_web`
    过滤视图——web=False 只隐藏联网工具（web_search/web_fetch），本地
    recall/read_skill 恒在（M1 验收 3 / A7 要求关掉联网后本地能力仍可用）。
    """
    global APP
    if APP is None:
        load_env()  # 配置统一从 .env 进环境（A6 起也承载 VOXDESK_RECALL_MODE）
        event_store = events.EventStore()
        try:
            migrated = event_store.migrate_legacy_store()
            if migrated["appended"] or migrated["existing"] or migrated["errors"]:
                print(
                    f"[events] 遗留会话回填：{migrated['files']} 文件 / "
                    f"{migrated['messages']} 消息，新增事件 {migrated['appended']}，"
                    f"已存在 {migrated['existing']}，跳过 {len(migrated['errors'])} 项",
                    flush=True,
                )
        except Exception as exc:  # noqa: BLE001 - 迁移失败不阻塞启动
            print(
                f"[events] 遗留会话迁移失败（不阻塞启动）：{type(exc).__name__}: {exc}",
                flush=True,
            )
        if config is None:
            config = load_config(paths.TTS_CONFIG)
        engine = _build_tts_engine(config)
        asr = SherpaASR(paths.ASR_MODEL_DIR)
        provider, web_key = _read_web_llm()
        llm = _llm_for_web_config(provider, web_key)
        mode = recall_mode()
        skill_store = SkillStore()  # A7：索引常驻 + read_skill 按需取正文
        tools = SearchTools()
        if mode == "tool":
            tools = RecallToolExecutor(tools, event_store)  # 与 A1 事件库同一实例
        # 顺序：search（+ recall）→ skill；read_skill 始终挂（与 recall 开关无关）。
        tools = SkillsToolExecutor(tools, skill_store)
        promotion = promote.PromotionStore(event_store.db_path)  # 与事件库同一 SQLite 文件
        def make_vad():
            from voxdesk_audio.vad import SileroVAD
            return SileroVAD(paths.VAD_MODEL)
        turns = TurnManager(asr, vad_factory=make_vad, scorer_factory=SmartTurnProcess)
        APP = voice_app.VoiceApp(
            tts_engine=engine, asr_provider=asr, llm_provider=llm, tools=tools,
            turn_manager=turns, event_store=event_store, tts_service=supervisor,
            recall_mode=mode, promotion=promotion, skills=skill_store,
            web_key_configured=bool(web_key),
        )
    return APP


@dataclass
class PrepareResult:
    """`main()` 准备阶段的产物（B3）：main 消费，测试只读。

    `warmup` 是 `voice_app.warmup()` 的 dict（整体异常时可为 None）；
    `warnings` 是「不阻塞启动但要说清楚」的降级原因，main 逐条打印。
    """

    app: voice_app.VoiceApp
    config: TTSConfig
    supervisor: object | None = None
    warmup: dict | None = None
    warnings: list[str] = field(default_factory=list)


def _default_app_factory(
    config: TTSConfig, supervisor: object | None
) -> voice_app.VoiceApp:
    return app(config=config, supervisor=supervisor)


def _degrade_tts_engine(engine: object, reason: str) -> bool:
    """把降级包装（`FallbackTTSEngine`）切到 fallback；裸引擎返回 False。"""
    degrade = getattr(engine, "degrade", None)
    if not callable(degrade):
        return False
    try:
        degrade(reason)
    except Exception:  # noqa: BLE001 - 降级失败只影响音色，不阻塞启动
        return False
    return True


def prepare(
    *,
    config: TTSConfig | None = None,
    supervisor_factory: Callable[[TTSConfig], object] | None = None,
    app_factory: Callable[[TTSConfig, object | None], voice_app.VoiceApp] | None = None,
) -> PrepareResult:
    """B3 启动准备阶段：托管 GSV → 组合根 → 预热；失败只降级/告警，绝不阻塞。

    顺序有意如此：先拉起 GSV 再 warmup，预热那次 synth 才能直接命中 GSV
    （首句不慢）；GSV 拉不起来也不影响后面构造 app 与 Web 启动——降级包装
    切到 SAPI，对话/播报照常（票面验收）。

    托管条件：`engine == "http"` 且 `gsv_autostart`。`engine_ready()` 为 False
    （用户尚未提供参考音频的现状）时**不拉起** GSV：`GSVSupervisor.start()`
    自己判 `disabled`，不探端口、不 spawn、不干等冷启动。

    `config` / `supervisor_factory` / `app_factory` 只给测试注入；生产走默认。
    """
    paths.ensure_dirs()
    cfg = config if config is not None else load_config(paths.TTS_CONFIG)
    warnings: list[str] = []
    supervisor: object | None = None
    supervisor_failure: str | None = None

    override = (os.environ.get("VOXDESK_TTS") or "").strip().lower()
    if cfg.engine == "http" and cfg.gsv_autostart and override != "qwen-clear":
        factory = supervisor_factory or GSVSupervisor
        state = "failed"
        try:
            supervisor = factory(cfg)
            state = supervisor.start()
        except Exception as exc:  # noqa: BLE001 - 托管异常不阻塞启动
            supervisor_failure = f"GSV 托管器异常（{type(exc).__name__}: {exc}）"
            warnings.append(supervisor_failure)
            if supervisor is not None:
                try:
                    supervisor.stop()  # 收拾可能已半启动的进程
                except Exception:  # noqa: BLE001 - 尽力而为
                    pass
            supervisor = None
        if state == "failed":
            if supervisor_failure is None:
                status = supervisor.status() if supervisor is not None else {}
                supervisor_failure = (
                    f"GSV 托管失败（{status.get('last_error') or '未知原因'}）"
                )
            warnings.append(f"{supervisor_failure}，TTS 将回落系统音色")
        elif state == "disabled" and supervisor is not None:
            status = supervisor.status()
            warnings.append(f"GSV 未启动：{status.get('last_error') or '配置未就绪'}")
    elif cfg.engine == "http" and override != "qwen-clear":
        warnings.append(
            "gsv_autostart=false：不托管 GSV 进程（使用已在运行的外部服务）"
        )

    builder = app_factory or _default_app_factory
    app_obj = builder(cfg, supervisor)
    engine = app_obj.tts()
    if supervisor_failure is not None:
        if _degrade_tts_engine(engine, supervisor_failure):
            warnings.append("TTS 已切换为系统音色（SAPI），对话照常")
        else:
            warnings.append(
                "当前 TTS 未启用降级包装（fallback_enabled=false），"
                "GSV 不可用时将无声"
            )

    warmup: dict | None = None
    degraded_before_warmup = bool(getattr(engine, "degraded", False))
    try:
        warmup = app_obj.warmup()
    except Exception as exc:  # noqa: BLE001 - 预热失败不阻塞 Web 启动
        warnings.append(f"预热失败（不阻塞启动）：{type(exc).__name__}: {exc}")
        _degrade_tts_engine(engine, f"TTS 预热失败：{type(exc).__name__}: {exc}")
    else:
        if warmup.get("tts_error"):
            warnings.append(f"TTS 预热失败（不阻塞启动）：{warmup['tts_error']}")
            _degrade_tts_engine(engine, f"TTS 预热失败：{warmup['tts_error']}")
        if warmup.get("asr_error"):
            warnings.append(f"ASR 预热失败（不阻塞启动）：{warmup['asr_error']}")
        # 降级包装可能在预热 synth 里**内部**切了 fallback（fallback 成功 →
        # warmup 不抛、tts_error 为空），这里把状态变化补成显式告警。
        if not degraded_before_warmup and bool(getattr(engine, "degraded", False)):
            reason = getattr(engine, "fallback_reason", None) or "未知原因"
            warnings.append(f"TTS 主引擎预热失败，已降级到系统音色：{reason}")

    try:
        timbre.warmup(paths.OUT_DIR / "_warm.wav")
    except Exception as exc:  # noqa: BLE001 - 音色是旁路，预热失败不影响聊天
        warnings.append(f"音色预热失败（不阻塞启动）：{type(exc).__name__}: {exc}")

    return PrepareResult(
        app=app_obj,
        config=cfg,
        supervisor=supervisor,
        warmup=warmup,
        warnings=warnings,
    )


def archive_boundary_promote(application: voice_app.VoiceApp, conversation_id: str) -> dict | None:
    """归档边界晋升（A4，ADR-0002）：**失败只告警，归档响应不受影响**。

    归档成功后调用 `PromotionStore.promote(reason="archive")`；边界会话 mode
    从已归档会话读取（Persona 修订落到对应 Persona 卡，Policy 全局）。
    返回晋升结果（changed 时打印一行日志），任何异常都不抛给 HTTP 层。
    """
    try:
        mode = "general"
        try:
            mode = application.store.get(conversation_id, archived=True).get("mode") or "general"
        except Exception:  # noqa: BLE001 - 读不到 mode 就按默认 general
            pass
        result = application.promotion().promote(
            "archive",
            conversation_id=conversation_id,
            store=application.events(),
            llm=application.llm(),
            mode=mode,
        )
        if isinstance(result, dict) and result.get("changed"):
            print(
                f"[promote] 归档边界晋升：版本 {result.get('version_id')}"
                f"（{conversation_id}）",
                flush=True,
            )
        return result
    except Exception as exc:  # noqa: BLE001 - 晋升是旁路，不能让归档失败
        print(
            f"[promote] 归档边界晋升失败（不影响归档）：{type(exc).__name__}: {exc}",
            flush=True,
        )
        return None


def register_wav(name: str) -> None:
    with _wav_lock:
        _wavs[name] = OUT / name
        while len(_wavs) > 20:
            old = next(iter(_wavs))
            _wavs.pop(old).unlink(missing_ok=True)


def _static_target(relative: str) -> Path | None:
    """把 `/static/` 后的相对路径解析为 STATIC 内的真实文件路径（S1）。

    先解百分号编码，再拼接并 ``resolve()`` 规范化——展开 ``..``、Windows
    反斜杠、盘符/绝对路径与符号链接——最后必须仍在 STATIC 内；越界一律
    返回 None，由调用方回与未知路径相同的 404（不泄漏文件存在性、不回显
    路径）。
    """
    try:
        decoded = unquote(relative)
        if "\x00" in decoded:
            return None
        target = (STATIC / decoded).resolve()
        if not target.is_relative_to(STATIC.resolve()):
            return None
        return target
    except (OSError, ValueError):
        return None


class Handler(BaseHTTPRequestHandler):
    call_port: int | None = None
    server_version = "VoxDeskWeb/0.5"

    # ------------------------------------------------------------------ GET
    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)
        if path in ("/", "/index.html", "/app", "/app.html"):
            self._file(STATIC / "app.html", "text/html; charset=utf-8")
        elif path in ("/call", "/call.html"):
            # 通话页独立壳（开发/预览用）；主入口是主页陪伴模式嵌入式。
            self._file(STATIC / "call.html", "text/html; charset=utf-8")
        elif path in ("/voice", "/voice.html"):
            # 旧声纹页已于 v3.3.0 退役（w0.4 遗留、与主应用脱节）：302 到主应用。
            self._redirect("/")
        elif path == "/api/avatar":
            import avatar as _avatar
            self._json(_avatar.contract())
            return
        elif path == "/api/call/config":
            self._json({"port": self.call_port})
        elif path == "/api/settings/api-key":
            if not self._local_key_request():
                self._json({"error": "API 密钥设置仅限本机页面"}, 403)
                return
            with _web_key_lock:
                self._json(_web_key_status())
        elif path == "/api/health":
            self._json(app().status())
        elif path == "/api/versions":
            promotion = app().promotion()
            self._json({
                "versions": promotion.list_versions(),
                "current_version_id": promotion.current_state()["current_version_id"],
            })
        elif path.startswith("/api/versions/"):
            self._version_get(path)
        elif path == "/api/current":
            self._json(app().promotion().current_state())
        elif path == "/api/chats":
            archived = _as_bool(query.get("archived", ["0"])[0], False)
            self._json(app().store.list(archived=archived))
        elif path.startswith("/api/chats/"):
            chat_id = path.rsplit("/", 1)[-1]
            archived = _as_bool(query.get("archived", ["0"])[0], False)
            try:
                self._json(app().store.get(chat_id, archived=archived))
            except StoreError as exc:
                self._error(exc)
        elif path.startswith("/api/wav/"):
            name = path.rsplit("/", 1)[-1]
            wav = _wavs.get(name)
            if not wav or not wav.exists():
                self._json({"error": "wav not found"}, 404)
            else:
                self._file(wav, "audio/wav")
        elif path.startswith("/api/timbre/"):
            name = path.rsplit("/", 1)[-1]
            wav = _wavs.get(name)
            if not wav or not wav.exists():
                self._json({"error": "wav not found"}, 404)
                return
            try:
                self._json(timbre.analyze_wav(wav))
            except Exception as exc:  # noqa: BLE001
                self._json({"error": f"{type(exc).__name__}: {exc}"}, 500)
        elif path.startswith("/static/"):
            target = _static_target(path[len("/static/"):])
            if target is None or not target.is_file():
                # 越界、缺失与目录统一 404：不泄漏存在性、不回显路径（S1）
                self._json({"error": "not found"}, 404)
                return
            # 通话页/皮套人资产走 /static/：CSS/JS 必须给正确 MIME，否则浏览器拒用样式表。
            ctype = {
                ".png": "image/png",
                ".wav": "audio/wav",
                ".webp": "image/webp",
                ".jpg": "image/jpeg",
                ".jpeg": "image/jpeg",
                ".svg": "image/svg+xml",
                ".css": "text/css; charset=utf-8",
                ".js": "application/javascript; charset=utf-8",
                ".json": "application/json; charset=utf-8",
                ".html": "text/html; charset=utf-8",
            }.get(target.suffix.lower(), "application/octet-stream")
            self._file(target, ctype)
        elif path in ("/app.css", "/app.js", "/call.css", "/call.js", "/call-capture.js", "/auto-turn.js", "/continuous-dialogue.js", "/turn-worklet.js", "/turn-resampler.js", "/favicon.ico"):
            ctype = "text/css; charset=utf-8" if path.endswith(".css") else (
                "application/javascript; charset=utf-8" if path.endswith(".js") else "image/x-icon"
            )
            self._file(STATIC / path.lstrip("/"), ctype)
        else:
            self._json({"error": "not found"}, 404)

    # ------------------------------------------------------------------ POST
    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        try:
            if path == "/api/settings/api-key":
                self._api_key_post()
                return
            if path == "/api/playback/interrupted":
                body = self._read_json()
                if app().turns is None:
                    raise TurnError("自动话轮未配置", 503)
                turn = app().turns.get(str(body.get("turn_id") or ""))
                ref = turn.playback_ref
                if turn.capture_mode != "headphone" or turn.speech_started is None or not ref or ref.get("conversation_id") != body.get("conversation_id") or ref.get("response_id") != body.get("response_id"):
                    raise TurnError("插话与回复的关联无效", 409)
                result = app().store.mark_playback_interrupted(ref["conversation_id"], ref["response_id"], turn.id, body)
                self._json({"ok": True, "response_id": ref["response_id"], "playback": result})
                return
            if path.startswith("/api/turn/"):
                self._turn_post(path)
                return
            if path == "/api/asr":
                self._asr_post()
                return
            if path == "/api/chat":
                self._chat_post()
                return
            if path == "/api/signals":
                self._signals_post()
                return
            if path == "/api/versions/rollback":
                self._rollback_post()
                return
            if path.startswith("/api/policies/") and path.endswith("/toggle"):
                self._policy_toggle_post(path)
                return
            if path == "/api/ocr":
                import ocr as _ocr
                self._json({"error": "not_implemented", **_ocr.contract()}, 501)
                return
            if path == "/api/timbre":
                self._timbre_post()
                return
            if path == "/api/chats":
                body = self._read_json()
                mode = str(body.get("mode") or "general")
                chat = app().store.create(mode=mode)
                self._json(chat, 201)
                return
            if path.startswith("/api/chats/") and path.endswith("/archive"):
                chat_id = path.split("/")[3]
                result = app().store.archive(chat_id)
                archive_boundary_promote(app(), chat_id)  # A4：失败不影响归档响应
                self._json(result)
                return
            if path.startswith("/api/chats/") and path.endswith("/restore"):
                chat_id = path.split("/")[3]
                self._json(app().store.restore(chat_id))
                return
            self._json({"error": "not found"}, 404)
        except TurnError as exc:
            self._json({"error": str(exc), "type": "TurnError"}, exc.status)
        except promote.PromotionError as exc:
            # 用户操作错误契约：未知版本/Policy、无版本可回退 → 404；
            # 其余（参数形状）→ 400。沿用既有 400/404 风格。
            self._json(
                {"error": str(exc), "type": type(exc).__name__},
                int(getattr(exc, "status", 400) or 400),
            )
        except StoreError as exc:
            self._error(exc)
        except (DeepSeekError, LLMError) as exc:
            # LLMError 是 seam 对 DeepSeekError 的翻译（ADR-0012）；
            # wire 契约保持 502 + type=DeepSeekError 标签不变（API.md §2.4）。
            self._json({"error": str(exc), "type": "DeepSeekError"}, 502)
        except ValueError as exc:
            self._json({"error": str(exc), "type": "ValueError"}, 400)
        except Exception as exc:  # noqa: BLE001
            self._json({"error": f"{type(exc).__name__}: {exc}"}, 500)

    def _local_key_request(self, *, write: bool = False) -> bool:
        host = self.headers.get("Host", "").lower()
        port = self.server.server_address[1]
        if self.client_address[0] not in {"127.0.0.1", "::1"}:
            return False
        if host not in {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"}:
            return False
        if not write:
            return True
        return (
            self.headers.get("Origin") == f"http://{host}"
            and self.headers.get_content_type() == "application/json"
        )

    def _api_key_post(self) -> None:
        if not self._local_key_request(write=True):
            self._json({"error": "API 密钥设置仅限本机页面"}, 403)
            return
        try:
            if not 0 < int(self.headers.get("Content-Length", "0")) <= 4096:
                raise ValueError
            body = self._read_json()
            provider, key = body.get("provider"), body.get("key")
            if not isinstance(provider, str) or provider not in _web_providers or not isinstance(key, str):
                raise ValueError
            key = key.strip()
            if key and (not 8 <= len(key) <= 512 or not all(33 <= ord(ch) <= 126 for ch in key)):
                raise ValueError
        except ValueError:
            self._json({"error": "密钥格式无效，请检查所选服务商和完整密钥"}, 400)
            return

        with _web_key_lock:
            if _restart_event.is_set():
                self._json({"error": "VoxDesk 正在重启，请稍后重试"}, 409)
                return
            try:
                _save_web_llm(provider, key)
            except OSError:
                self._json({"error": "本机无法保存 API 密钥，当前设置未更改"}, 500)
                return
            _restart_event.set()
            try:
                self._json({"restarting": True, "generation": _server_generation}, 202)
            finally:
                threading.Thread(target=self.server.shutdown, daemon=True).start()

    # ------------------------------------------------------------------ PATCH / DELETE
    def do_PATCH(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if not path.startswith("/api/chats/"):
            self._json({"error": "not found"}, 404)
            return
        chat_id = path.rsplit("/", 1)[-1]
        try:
            body = self._read_json()
            chat = app().store.rename(chat_id, str(body.get("title") or ""))
            self._json(chat)
        except StoreError as exc:
            self._error(exc)
        except Exception as exc:  # noqa: BLE001
            self._json({"error": str(exc)}, 500)

    def do_DELETE(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if not path.startswith("/api/chats/"):
            self._json({"error": "not found"}, 404)
            return
        chat_id = path.rsplit("/", 1)[-1]
        try:
            self._json(app().store.delete(chat_id))
        except StoreError as exc:
            self._error(exc)
        except Exception as exc:  # noqa: BLE001
            self._json({"error": str(exc)}, 500)

    # ------------------------------------------------------------------ API
    def _turn_post(self, path: str) -> None:
        turns = app().turns
        if turns is None:
            raise TurnError("自动话轮未配置", 503)
        if path == "/api/turn/audio":
            length = int(self.headers.get("Content-Length") or 0)
            if not 0 < length <= 8192:
                raise TurnError("音频批次超过 8 帧或为空", 400)
            raw = self.rfile.read(length)
            turn = turns.get(self.headers.get("X-Turn-Id", ""))
            result = turn.feed(raw, int(self.headers.get("X-Sequence", "0")),
                               float(self.headers.get("X-Sent-Ms", "nan")))
        else:
            body = self._read_json()
            if path == "/api/turn/start":
                capture_mode = str(body.get("capture_mode") or "single")
                ref = body.get("playback_ref")
                if ref is not None:
                    if capture_mode != "headphone" or not isinstance(ref, dict) or set(ref) != {"conversation_id", "response_id"}:
                        raise TurnError("播放关联格式无效", 400)
                    app().store.get_response(str(ref["conversation_id"]), str(ref["response_id"]))
                result = turns.start(str(body.get("policy") or "fixed1376"), capture_mode, ref)
            elif path in ("/api/turn/status", "/api/turn/cancel"):
                turn = turns.get(str(body.get("turn_id") or ""))
                result = turn.cancel() if path.endswith("cancel") else turn.snapshot()
            else:
                self._json({"error": "not found"}, 404)
                return
        self._json(result)

    def _asr_post(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            self._json({"error": "没有收到音频数据"}, 400)
            return
        if length > MAX_ASR_BYTES:
            self._json({"error": "音频过大"}, 413)
            return
        raw = self.rfile.read(length)
        result = app().transcribe(raw)
        self._json(result)

    def _chat_post(self) -> None:
        body = self._read_json()
        trace = None
        if body.get("turn_id"):
            if app().turns is None:
                raise TurnError("自动话轮未配置", 503)
            trace = app().turns.get(str(body["turn_id"])).claim()
            body["text"] = trace["text"]
            body["source"] = "mic"
        # 重新生成（C，design §事件与候选）：`regenerate_index` 是 store messages
        # 里被顶掉的 assistant 下标；给定时**就地替换**、不追加 user。提问取自
        # 该回答前一条 user 消息，所以 text 可空（前端仍会带上）。
        regenerate_index = body.get("regenerate_index")
        if regenerate_index is not None and (
            isinstance(regenerate_index, bool) or not isinstance(regenerate_index, int)
        ):
            raise ValueError("regenerate_index 必须是整数")
        text = str(body.get("text") or "").strip()
        if not text and regenerate_index is None:
            self._json({"error": "text 为空"}, 400)
            return
        result = app().chat(
            conversation_id=str(body.get("conversation_id") or ""),
            text=text,
            mode=str(body.get("mode") or "general"),
            speak=_as_bool(body.get("speak"), True),
            web=_as_bool(body.get("web"), True),
            source=str(body.get("source") or "text"),
            asr_ms=float(body.get("asr_ms") or 0),
            turn_trace=trace,
            track_playback=_as_bool(body.get("track_playback"), False),
            regenerate_index=regenerate_index,
        )
        name = result.get("audio")
        if name:
            register_wav(name)
            result["audio"] = f"/api/wav/{name}"
            try:
                t0 = time.perf_counter()
                result["timbre"] = timbre.analyze_wav(OUT / name)
                result["timbre_ms"] = round((time.perf_counter() - t0) * 1000, 1)
            except Exception as exc:  # noqa: BLE001 - 音色失败不影响聊天
                result["timbre"] = None
                result["timbre_error"] = f"{type(exc).__name__}: {exc}"
        self._json(result)

    def _signals_post(self) -> None:
        """尾注信号（A2）：校验后写成 A1 `signal` 事件，响应 additive。

        输入形状：{signal_type, conversation_id, response_index|response_id,
        facets?, text?}。校验错误 400（ValueError），会话/回答定位失败 404
        （StoreError 的 ChatNotFound）——沿用既有路由的 400/404 契约。
        事件库经 `app().events()` 取组合根注入的实例，不新建全局连接。
        """
        body = self._read_json()
        result = signals.record_signal(
            app().events(),
            app().store,
            signal_type=body.get("signal_type"),
            conversation_id=body.get("conversation_id"),
            facets=body.get("facets", ()),
            text=body.get("text", ""),
            response_index=body.get("response_index"),
            response_id=body.get("response_id"),
        )
        self._json({"ok": True, **result})

    def _version_get(self, path: str) -> None:
        """`GET /api/versions/<id>`：版本详情（snapshot/diff）；未知/非法 id → 404。"""
        raw = path[len("/api/versions/"):]
        if not raw.isdigit():
            self._json({"error": "not found"}, 404)
            return
        try:
            self._json(app().promotion().get_version(int(raw)))
        except promote.PromotionError as exc:
            self._json(
                {"error": str(exc), "type": type(exc).__name__},
                int(getattr(exc, "status", 404) or 404),
            )

    def _rollback_post(self) -> None:
        """`POST /api/versions/rollback`：**只有用户**能发起的回退（ADR-0002）。

        body `{"version_id": int|null}`；null = 回退到当前版本的上一版。回退
        总是追加一个新版本（reason=user_rollback），不就地改写历史。
        """
        body = self._read_json()
        version_id = body.get("version_id")
        if version_id is not None and (
            isinstance(version_id, bool) or not isinstance(version_id, int)
        ):
            raise ValueError("version_id 必须是整数或 null")
        self._json(app().promotion().rollback(version_id))

    def _policy_toggle_post(self, path: str) -> None:
        """`POST /api/policies/<id>/toggle`：单条 Policy 停用/启用。

        `enabled` 必须是 JSON 布尔（显式 bool 校验，不做 `bool("false")` 强转，
        S1 口径）；未知 Policy 404。
        """
        policy_id = unquote(path[len("/api/policies/"):-len("/toggle")])
        body = self._read_json()
        enabled = body.get("enabled")
        if not isinstance(enabled, bool):
            raise ValueError("enabled 必须是布尔值")
        self._json({"ok": True, **app().promotion().set_policy_enabled(policy_id, enabled)})

    def _timbre_post(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            self._json({"error": "没有收到音频数据"}, 400)
            return
        if length > MAX_TIMBRE_BYTES:
            self._json({"error": "音频过大"}, 413)
            return
        raw = self.rfile.read(length)
        self._json(timbre.analyze_pcm16(raw))

    # ------------------------------------------------------------------ 工具
    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_JSON_BYTES:
            raise ValueError("请求体过大")
        raw = self.rfile.read(length) if length else b"{}"
        try:
            body = json.loads(raw.decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"JSON 无效：{exc}") from exc
        if not isinstance(body, dict):
            raise ValueError("JSON 必须是对象")
        return body

    def _json(self, obj: dict, code: int = 200) -> None:
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _error(self, exc: StoreError) -> None:
        self._json({"error": str(exc), "type": type(exc).__name__}, int(getattr(exc, "status", 500) or 500))

    def _redirect(self, location: str, code: int = 302) -> None:
        self.send_response(code)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def _file(self, path: Path, ctype: str = "application/octet-stream") -> None:
        if not path.exists():
            self._json({"error": f"{path.name} 不存在"}, 404)
            return
        data = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, fmt: str, *args) -> None:
        print(f"[web] {self.address_string()} {fmt % args}", flush=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8800)
    # v1 通话页移植：全双工通话走独立 WS 端口（与 HTTP 同进程、不同监听）。
    ap.add_argument("--call-port", type=int, default=8801)
    ap.add_argument("--no-call", action="store_true", help="不启动通话 WS（只跑文字/HTTP）")
    args = ap.parse_args()

    print("准备 TTS 运行时并预热模型…", flush=True)
    t0 = time.perf_counter()
    prepared = prepare()  # 托管 GSV + 组合根 + 预热；失败只降级/告警，不抛
    for warning in prepared.warnings:
        print(f"[startup] {warning}", flush=True)
    elapsed_ms = (time.perf_counter() - t0) * 1000
    warm = prepared.warmup or {}
    if not warm or warm.get("asr_error") or warm.get("tts_error"):
        print(
            f"预热未完成（不阻塞启动，详见 [startup] 警告）· 总 {elapsed_ms:.0f}ms",
            flush=True,
        )
    else:
        print(
            f"模型就绪：ASR {warm['asr_ms']}ms · TTS {warm['tts_ms']}ms · "
            f"总 {elapsed_ms:.0f}ms",
            flush=True,
        )
    call_server = None
    Handler.call_port = None
    if not args.no_call:
        import call_ws  # noqa: PLC0415 - 通话页移植，缺依赖只影响通话不影响文字

        browser_hosts = {args.host}
        if args.host in {"127.0.0.1", "localhost"}:
            browser_hosts.update({"127.0.0.1", "localhost"})
        origins = {f"http://{host}:{args.port}" for host in browser_hosts}
        call_server = call_ws.start(prepared.app, host=args.host, port=args.call_port, origins=origins)
        Handler.call_port = args.call_port
        print(f"通话 WS：ws://{args.host}:{args.call_port}", flush=True)
    print(f"就绪：http://{args.host}:{args.port}", flush=True)
    ThreadingHTTPServer.daemon_threads = True
    http_server = ThreadingHTTPServer((args.host, args.port), Handler)
    try:
        http_server.serve_forever()
    finally:
        http_server.server_close()
        # 退出清理：先停通话 WS，再停托管器（atexit 是兜底），不让子进程残留。
        if call_server is not None:
            try:
                call_server.shutdown()
            except Exception as exc:  # noqa: BLE001 - 退出清理不再抛
                print(f"[startup] 停止通话 WS 失败：{type(exc).__name__}: {exc}", flush=True)
        supervisor = prepared.supervisor
        if supervisor is not None:
            try:
                supervisor.stop()
            except Exception as exc:  # noqa: BLE001 - 退出清理不再抛
                print(
                    f"[startup] 停止 GSV 托管器失败：{type(exc).__name__}: {exc}",
                    flush=True,
                )
    if _restart_event.is_set():
        print("[startup] 网页 API 设置已保存，正在重启", flush=True)
        os.execv(sys.executable, [sys.executable, str(ROOT / "server.py"), *sys.argv[1:]])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
