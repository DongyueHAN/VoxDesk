"""VoxDesk-Web：浏览器语音对话 + DeepSeek 联网工具 + Piper 播报 + 本地会话存储。

只用标准库。模型、ASR、TTS 源码和模型都在本仓库内，外部目录只读。
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from dataclasses import dataclass, field
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, unquote, urlparse

ROOT = Path(__file__).resolve().parent
STATIC = ROOT / "static"
OUT = ROOT / "out"
OUT.mkdir(exist_ok=True)

sys.path.insert(0, str(ROOT))

import deploy  # noqa: E402
import events  # noqa: E402
import paths  # noqa: E402
import promote  # noqa: E402
import signals  # noqa: E402
import timbre  # noqa: E402
import voice_app  # noqa: E402  （import 时装好 tts/audio 的 sys.path）
from llm import DeepSeekError, active_template, load_env  # noqa: E402
from g1 import Memory, local_host  # noqa: E402
from providers import (  # noqa: E402
    DeepSeekLLM,
    LLMError,
    SearchTools,
    SherpaASR,
    build_byok_llm,
)
from recall import (INJECT_CHARS, RECALL_CONTENT_CHARS, RecallToolExecutor,
                    recall_mode)  # noqa: E402
from recall_gateway import RecallGateway  # noqa: E402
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
MAX_BYOK_KEY_CHARS = 512
"""BYOK key 的长度上限（D2）：超长按 400 拒绝，不把巨型字符串带进上游。"""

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
DEPLOY: deploy.DeployState | None = None
"""受控演示状态（D1）：`None` 表示尚未加载；测试可直接覆盖本模块变量。"""
_wavs: dict[str, Path] = {}
_wav_lock = threading.Lock()
_deploy_lock = threading.Lock()


def _build_tts_engine(config: TTSConfig):
    """按配置造 TTS 引擎；`http` 默认包降级到 SAPI（B3 降级入口）。

    primary 恒为配置选中的引擎。`engine == "http"` 且 `fallback_enabled`
    （默认 True）时用 `FallbackTTSEngine` 包一个 sapi 备用引擎：GSV 挂掉/未就绪
    时声音不断。用户尚未提供参考音频（`engine_ready()` 为 False，M1 现状）时
    包装器**初始即降级**——首个 synth 直接走 SAPI，不干等 HTTP 超时。
    piper/sapi 引擎不做包装（它们进程内就绪，失败即失败）。
    """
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
        memory = Memory(event_store, local_host())
        try:
            imported = memory.import_legacy_messages()
            if imported:
                print(f"[g1] 旧消息回填：{imported} 条", flush=True)
        except Exception as exc:  # noqa: BLE001 - G1 migration is additive; old data remains
            print(
                f"[g1] 旧消息回填失败（不阻塞启动）：{type(exc).__name__}: {exc}",
                flush=True,
            )
        if config is None:
            config = load_config(paths.TTS_CONFIG)
        engine = _build_tts_engine(config)
        asr = SherpaASR(paths.ASR_MODEL_DIR)
        llm = DeepSeekLLM()
        mode = recall_mode()
        gateway = RecallGateway(
            memory, mode=mode,
            budget_chars=INJECT_CHARS if mode == "inject" else RECALL_CONTENT_CHARS,
        )
        skill_store = SkillStore()  # A7：索引常驻 + read_skill 按需取正文
        tools = SearchTools()
        if mode == "tool":
            tools = RecallToolExecutor(tools, gateway=gateway)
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
            memory=memory, recall_mode=mode, recall_gateway=gateway,
            promotion=promotion, skills=skill_store,
            byok_llm_factory=build_byok_llm,
        )
    return APP


def _deploy_state() -> deploy.DeployState:
    """D1：惰性加载部署配置并缓存（`main()` 启动期也会先走一次做 fail-fast）。

    文件不存在 → 演示模式关闭（`DeployState.disabled()`，行为与 v3.3.1 完全
    一致）；文件存在但坏 → `deploy.DeployConfigError` 向上抛，不静默降级成
    "不鉴权"。测试覆盖 `server.DEPLOY` 即可绕过磁盘配置。
    """
    global DEPLOY
    if DEPLOY is None:
        with _deploy_lock:
            if DEPLOY is None:
                config = deploy.load_deploy_config(paths.DEPLOY_CONFIG)
                if config is None:
                    DEPLOY = deploy.DeployState.disabled(active_template=active_template)
                else:
                    DEPLOY = deploy.DeployState(
                        config,
                        active_template=active_template,
                        audit_root=paths.ROOT,  # D3：相对审计路径按仓根解析
                    )
    return DEPLOY


def _cookie_token(cookie_header: str | None, name: str) -> str | None:
    """从 `Cookie` 头取指定名字的 token；缺失/解析失败 → None。"""
    if not cookie_header:
        return None
    try:
        jar = SimpleCookie()
        jar.load(cookie_header)
    except (CookieError, ValueError):
        return None
    morsel = jar.get(name)
    return morsel.value if morsel is not None else None


def _deploy_set_cookie(name: str, value: str, *, max_age: int) -> str:
    """`docs/spec/deployment-demo.md`「方案」鉴权条的 Cookie 属性：HttpOnly + SameSite=Lax + Path=/ + Max-Age。"""
    return f"{name}={value}; HttpOnly; SameSite=Lax; Path=/; Max-Age={max_age}"


def _parse_byok_key(body: dict) -> str | None:
    """从 `/api/chat` body 取 BYOK key（D2）：缺失/None → 无 key。

    显式校验形状：非字符串 / 空串 / 超过 512 字符 → `ValueError`（server 统一
    400）。错误文案**不回显 key**；key 只在本请求内存里传给用户 key 的 LLM。
    """
    value = body.get("byok_key")
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("byok_key 必须是字符串")
    if not value:
        raise ValueError("byok_key 不能为空")
    if len(value) > MAX_BYOK_KEY_CHARS:
        raise ValueError(f"byok_key 超过 {MAX_BYOK_KEY_CHARS} 字符")
    return value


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

    if cfg.engine == "http" and cfg.gsv_autostart:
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
    elif cfg.engine == "http":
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
    application._close_g1_boundary(conversation_id)  # noqa: SLF001 - side path, never raises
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
    server_version = "VoxDeskWeb/0.5"

    # ------------------------------------------------------------------ GET
    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)
        if self._deploy_gate(path):
            return
        if path in ("/", "/index.html", "/app", "/app.html"):
            self._file(STATIC / "app.html", "text/html; charset=utf-8")
        elif path in ("/voice", "/voice.html"):
            # 旧声纹页已于 v3.3.0 退役（w0.4 遗留、与主应用脱节）：302 到主应用。
            self._redirect("/")
        elif path == "/api/avatar":
            import avatar as _avatar
            self._json(_avatar.contract())
            return
        elif path == "/api/health":
            self._json(app().status())
        elif path == "/api/deploy/status":
            # D3：传调用方 IP，让 rate_limit 反映该 IP 当前窗口的剩余次数。
            self._json(_deploy_state().status(ip=self.client_address[0]))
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
            ctype = "image/png" if target.suffix.lower() == ".png" else "application/octet-stream"
            self._file(target, ctype)
        elif path in ("/app.css", "/app.js", "/auto-turn.js", "/continuous-dialogue.js", "/turn-worklet.js", "/turn-resampler.js", "/favicon.ico"):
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
            if self._deploy_gate(path):
                return
            if path == "/api/deploy/login":
                self._deploy_login_post()
                return
            if path == "/api/deploy/logout":
                self._deploy_logout_post()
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

    # ------------------------------------------------------------------ PATCH / DELETE
    def do_PATCH(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if self._deploy_gate(path):
            return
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
        if self._deploy_gate(path):
            return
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
        # D2：BYOK 与免费额度都要在**解析 body 之后**判断——鉴权/限流门在
        # 解析 body 前运行，看不到 byok_key（deploy.check_request 刻意不含额度）。
        state = _deploy_state()
        byok_key = _parse_byok_key(body)
        # D3 审计：解析出 byok_key 后记 byok 与活动模板名（异常/未注入 → null）。
        # key 本身绝不进审计字段。
        self._deploy_audit_update(
            byok=byok_key is not None, template=state.active_template_name()
        )
        if byok_key is not None and not state.supports_byok():
            self._json(
                {"error": "当前模型模板不支持 BYOK", "type": "DeployBYOKUnsupported"},
                400,
            )
            return
        if byok_key is None:
            denial = state.quota_denial(byok=False)
            if denial is not None:
                self._json(denial.payload, denial.status, headers=denial.headers)
                return
        else:
            # US4：BYOK 不扣免费池，但计入今日 BYOK 使用次数（通过额度检查后）。
            state.note_byok_request()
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
            byok_key=byok_key,
        )
        # 只在 chat **成功返回后**计量；BYOK 请求不扣免费池（record_usage 内判）。
        self._deploy_audit_update(
            model=result.get("model"), usage=result.get("usage")
        )
        state.record_usage(result.get("usage"), byok=byok_key is not None)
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

    # ---------------------------------------------------------- 部署路由
    def _deploy_login_post(self) -> None:
        """`POST /api/deploy/login`：口令 → HttpOnly 会话 Cookie（`docs/spec/deployment-demo.md`「方案」鉴权条）。

        body 坏/非对象仍走既有 `ValueError` → 400；口令错/缺失 → 401
        `DeployAuthError`。演示模式关闭时没有可校验口令，按错误口令处理。
        """
        state = _deploy_state()
        body = self._read_json()
        password = body.get("password")
        session = state.login(password) if isinstance(password, str) else None
        if session is None:
            self._json({"error": "演示口令不正确", "type": "DeployAuthError"}, 401)
            return
        self._json(
            {"ok": True, "expires_at": deploy.iso8601(session.expires_at)},
            headers={
                "Set-Cookie": _deploy_set_cookie(
                    state.cookie_name,
                    session.token,
                    max_age=int(round(state.session_ttl_seconds)),
                )
            },
        )

    def _deploy_logout_post(self) -> None:
        """`POST /api/deploy/logout`：注销会话并清 Cookie（`Max-Age=0`）。"""
        state = _deploy_state()
        state.logout(_cookie_token(self.headers.get("Cookie"), state.cookie_name))
        self._json(
            {"ok": True},
            headers={"Set-Cookie": _deploy_set_cookie(state.cookie_name, "", max_age=0)},
        )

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

    # ------------------------------------------------------------------ 部署门
    def _deploy_gate(self, path: str) -> bool:
        """D1 鉴权门（D3 的限流也挂在这条 `check_request` 链上）。

        只拦 `/api/*`：静态页/资源不拦（页面能开，由前端弹登录框，F1）。
        `POST /api/deploy/login` 的免鉴权在 `DeployState._check_auth` 里豁免，
        所以它仍然会进 D3 的限流。返回 True 表示拒绝响应已写好。

        启动期 `main()` 对坏配置 fail-fast（返回 2）；启动之后配置文件仍可能被
        改坏，请求期 `_deploy_state()` 抛 `DeployConfigError` 时在这里兜底成
        既有 `{error, type}` 形状的 500，不让连接直接断掉。

        D3：通过门的 `/api/*` 请求在这里建立审计上下文（起点/ip，聊天字段后
        填）；被 401/429 拒绝的请求不建立，`_json` 因而不会写审计行。
        """
        self._audit_context = None  # 同一 handler 复用（keep-alive）时清残留
        if not path.startswith("/api/"):
            return False
        try:
            state = _deploy_state()
        except deploy.DeployConfigError as exc:
            self._json({"error": str(exc), "type": "DeployConfigError"}, 500)
            return True
        denial = state.check_request(
            deploy.RequestInfo(
                ip=self.client_address[0],
                path=path,
                cookie_token=_cookie_token(
                    self.headers.get("Cookie"), state.cookie_name
                ),
            )
        )
        if denial is None:
            self._deploy_audit_start(self.client_address[0])
            return False
        self._json(denial.payload, denial.status, headers=denial.headers)
        return True

    # ------------------------------------------------------------------ 审计
    def _deploy_audit_start(self, ip: str) -> None:
        """D3：门放行后建立本请求的审计上下文（聊天字段先为 null/False）。"""
        self._audit_context = {
            "started": time.perf_counter(),
            "ip": ip,
            "template": None,
            "model": None,
            "usage": None,
            "byok": False,
            "written": False,
        }

    def _deploy_audit_update(self, **fields) -> None:
        """把聊天上下文（模板/模型/usage/是否 BYOK）记进当前请求的审计行。"""
        context = getattr(self, "_audit_context", None)
        if context is None:
            return
        for name in ("template", "model", "usage", "byok"):
            if name in fields:
                context[name] = fields[name]

    def _deploy_audit_finish(self) -> None:
        """写一行审计（同一请求只写一次）；审计失败绝不冒泡影响响应。

        `docs/spec/deployment-demo.md`「方案」审计条只记 7 个字段：状态码/路径/query/Cookie/正文/错误
        文案一律不传给 `write_audit`。非 `/api/*` 无上下文 → no-op。
        """
        context = getattr(self, "_audit_context", None)
        if context is None or context.get("written"):
            return
        context["written"] = True
        try:
            duration_ms = round((time.perf_counter() - context["started"]) * 1000, 1)
            _deploy_state().write_audit(
                {
                    "ip": context["ip"],
                    "template": context["template"],
                    "model": context["model"],
                    "usage": context["usage"],
                    "byok": context["byok"],
                    "duration_ms": duration_ms,
                }
            )
        except Exception as exc:  # noqa: BLE001 - 审计是旁路，失败不拖垮响应
            print(f"[deploy] 审计收尾失败（已忽略）：{type(exc).__name__}", flush=True)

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

    def _json(
        self, obj: dict, code: int = 200, headers: dict[str, str] | None = None
    ) -> None:
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        # D3：审计先于写响应落盘——客户端一拿到响应，本请求的行已经写完
        # （避免"响应已发出但审计还在写"的竞态；无上下文则 no-op）。
        self._deploy_audit_finish()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        for name, value in (headers or {}).items():
            self.send_header(name, value)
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
        self._deploy_audit_finish()  # D3：`/api/wav/*` 成功也记一行（先于响应）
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
    args = ap.parse_args()

    try:
        _deploy_state()  # 部署配置 fail-fast：坏配置启动即报，不静默关闭鉴权
    except deploy.DeployConfigError as exc:
        print(f"[startup] 部署配置错误：{exc}", flush=True)
        return 2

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
    print(f"就绪：http://{args.host}:{args.port}", flush=True)
    ThreadingHTTPServer.daemon_threads = True
    try:
        ThreadingHTTPServer((args.host, args.port), Handler).serve_forever()
    finally:
        # 退出清理：显式停托管器（atexit 是兜底），不让 GSV 子进程残留。
        supervisor = prepared.supervisor
        if supervisor is not None:
            try:
                supervisor.stop()
            except Exception as exc:  # noqa: BLE001 - 退出清理不再抛
                print(
                    f"[startup] 停止 GSV 托管器失败：{type(exc).__name__}: {exc}",
                    flush=True,
                )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
