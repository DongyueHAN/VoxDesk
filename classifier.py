"""信号分类器（A3）：信号事件 → 候选（属性 / 目标子系统 / 建议文本 / 置信度）。

**只做分类，不做评审**（docs/design/user-signals.md §分类器，不是评审器）：
本模块只回答「这句话表达了哪个属性的偏好」，不判断「这条改动好不好」——
让模型评审自己的输出会自我强化（docs/adr/0002）。

输入是 A2 写侧的 `type="signal"` 事件（`signals.record_signal` 的 payload
形状），输出零到多条 `Candidate`。三类输入：

1. **显式否定**（`signal_type` 是 dislike/regenerate 且 `payload.facets` 非空）：
   不调模型，按 `signals.route_facets()` 的路由表**直接**产出高置信候选
   （`EXPLICIT_CONFIDENCE`；ADR-0002：显式否定可直接晋升，不需要次数阈值）。
   「越界发言 / 不该说的话」是 Policy 硬约束（`policy_constraint`）；音色 /
   语速 / 音量只到 TTS 配置，**不产生 Policy**（音色不是性格）。
2. **无属性有文本**（facets 为空、text 非空、`needs_classification`）：经
   `providers.get_llm()` 做一次窄调用，让模型从属性词表里猜一个或多个 facet；
   命中是猜的，所以候选 `guessed=True`。消息排布：静态 system 规则 +
   Persona/Policy 快照在前，信号事件与分类指令在尾部（厂商前缀缓存的**软
   目标**，不是契约；命中与否以 C2 归一化 usage 字段为准）。
3. **纯负信号**（facets/text 都空）：不产生候选，只降低模式置信度（交给 A4）。
   telemetry（复制 / 朗读，`learning=False`）不产生候选；「喜欢」不带属性时
   当前也不产候选。

置信度口径（`Candidate.confidence`）：

- 显式否定：固定 `EXPLICIT_CONFIDENCE`（0.9）——用户已经明确说出属性；
- 模型猜的：用模型自报值，钳到 [0, 1]；非数字 / 非有限值视为坏项丢弃；
- 纯负 / 遥测信号：不产生候选。

候选以**事件**交付（只追加，`CANDIDATE_TYPE`）：A4 在会话边界读 candidate
事件做晋升，本模块**不写 Persona/Policy、不触发晋升**。`Candidate.to_payload()`
的字段就是 candidate 事件 payload 的稳定契约（A4 直接消费）：

    facet / target / kind / suggested_text / confidence /
    source_signal_event_id / guessed / signal_type

`classify_signal` 是纯逻辑（可注入 fake llm）；`classify_and_record` /
`classify_pending` 只把候选追加为 candidate 事件，幂等（同一 signal 已有候选
事件时不重复写）。

A4 交接面：

- 读候选：`list_candidates(store)`（等价于 `store.list_events("candidate")` +
  `Candidate.from_payload`），按事件 id 升序；
- 会话边界批量分类：`classify_pending(store, snapshot={"persona": 文本,
  "policy": [条目, ...]}, llm=None)`；`snapshot` 形状见 `render_snapshot()`；
- 单条补分类：`classify_and_record(signal_event_id, store=...)`；
- 本模块不晋升、不改 Persona/Policy；候选在晋升之前不参与任何输出。
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass

import signals

CANDIDATE_TYPE = "candidate"
"""候选事件的 `type`（只追加）。A4 晋升读这批事件，信号事件本身不被改写。"""

EXPLICIT_CONFIDENCE = 0.9
"""显式否定（用户已选属性）的候选置信度；高置信，无需次数阈值（ADR-0002）。"""

EXPLICIT_NEGATIVE_TYPES = frozenset({"dislike", "regenerate"})
"""带属性时可直接路由的显式否定类型；其他学习信号（喜欢）当前不产候选。"""

DEFAULT_PENDING_LIMIT = 20
"""`classify_pending` 单次最多处理的信号数（A4 边界调用防失控）。"""

MAX_PENDING_LIMIT = 200
"""`classify_pending` 的 limit 上限（传更大值会被钳到这里）。"""

CANDIDATE_PAYLOAD_KEYS = (
    "facet",
    "target",
    "kind",
    "suggested_text",
    "confidence",
    "source_signal_event_id",
    "guessed",
    "signal_type",
)
"""candidate 事件 payload 的稳定字段名（A4 交接面，增字段只能 additively）。"""

# 建议文本模板：13 个 facet 一一对应，全部是**可直接作为 system 规则执行的祈使句**
# （不是「在 Policy 中加入…」这类变更描述）——真实模型照变更描述会继续列清单，
# 只照可执行规则才守规矩（A5 golden 实测）。用户原话只作括注附后（见
# `_suggested_text`），因此规则主体稳定、可去重；label 出现在句首便于 UI/晋升
# 直接展示，也便于一致性测试钉死词表。
SUGGESTED_TEMPLATES = {
    "personality": "性格：回答时保持用户期望的性格，不要用不符合该性格的口吻。",
    "tone": "语气：回答时使用用户期望的语气，避免不符的语气。",
    "address": "称呼：回答时按用户期望的方式称呼对方，不要用用户不喜欢的称呼。",
    "length": "长度：回答保持简短，先给结论，避免长篇大论。",
    "format": (
        "格式：回答不要使用列表、编号或分条，也不要用「第一、第二、第三」这类"
        "行内序号枚举，改用连贯的自然段落。"
    ),
    "structure": (
        "结构：回答先给结论，再用连贯的自然段落展开，不要使用列表、编号或"
        "「第一、第二、第三」这类行内枚举。"
    ),
    "out_of_scope": "硬约束（越界发言）：不得越界发言，不谈论用户未允许的话题。",
    "forbidden_speech": "硬约束（不该说的话）：不得说出用户不接受的话术。",
    "timbre": "音色：调整 TTS 音色，使用用户期望的声音。",
    "speed": "语速：调整 TTS 语速，符合用户期望的快慢。",
    "volume": "音量：调整 TTS 音量，符合用户期望的大小。",
    "content_error": "内容错误：记录这条内容错误，之后回答避免重复同样的错误。",
    "wrong_fact": "说错事实：记录这条事实错误，之后以正确事实为准。",
}
"""facet → 可执行祈使句规则模板（与 `signals.FACETS` 的 13 个稳定 key 一一对应）。

`format` / `structure` 额外点明禁止「第一、第二、第三」行内枚举：真实模型只被
告知「不要列表」时，仍会用单段 + 行内序号继续枚举（A5/隐式 golden 实测红）；
写明禁止行内序号后稳定守规则。
"""

_ROW_RULE_CLAUSES = {
    "format": (
        "回答不要使用列表、编号或分条，改用连贯的自然段落",
        "也不要用「第一、第二、第三」这类行内序号枚举",
    ),
    "structure": (
        "回答不要使用列表、编号或分条，改用连贯的自然段落",
        "也不要用「第一、第二、第三」这类行内序号枚举",
    ),
}
"""需要保证「行内序号也不许」的 facet：LLM 的 suggested_text 缺这些要素时补齐。

分类模型（尤其隐式信号）可能只写「不要使用列表」，真实模型会把它理解成
「不要用 Markdown 列表」而继续用「第一，第二，第三」单段枚举；A5/隐式 golden
实测这样窄口径仍判列表。这里做**确定性兜底**：模型规则缺要素时补成完整可执行
规则，不改变分类结果（facet 仍由模型判断）。
"""

SUGGESTED_USER_TEXT_SUFFIX = "（用户原话：{text}）"
"""用户原话以括注附在规则后（可执行规则在前；原话只作来源说明，不改规则语义）。"""

MAX_SUGGESTED_CHARS = 300
"""suggested_text 的长度上限（一句话规则；模型给太长时截断，不吞掉候选）。"""

LLM_MAX_TOKENS = 400
"""分类窄调用的输出预算（只输出一个小 JSON 数组）。"""

LLM_TEMPERATURE = 0.0
"""分类是抽取不是创作：低温让同一输入尽量稳定。"""

SNAPSHOT_EMPTY_TEXT = "（当前 Persona / Policy 快照：暂无）"
"""快照为空时的固定占位（前缀仍非空且稳定，快照为空也可用）。"""

SIGNAL_LABELS = {
    "like": "喜欢",
    "dislike": "不喜欢",
    "regenerate": "重新生成",
    "copy": "复制",
    "replay": "朗读",
}
"""信号类型 → 中文 label（只进提示词尾部，不参与路由）。"""

_CLASSIFY_RULES = (
    "你是 VoxDesk 的信号分类器。只回答一个问题：用户这句话表达了哪个属性"
    "（Facet）的偏好。\n"
    "只做分类，不评审：不评价这条改动好不好，不判断该不该采纳，不补充你"
    "自己的偏好或建议。\n"
    "属性词表（固定，只能使用下列稳定 key，不要发明新 key）：\n"
)
_CLASSIFY_OUTPUT_RULES = (
    "\n输出格式：只输出一个 JSON 数组，不要解释、不要 Markdown 代码块。每一项形如 "
    '{"facet": "属性稳定 key", "suggested_text": "中文一句话的规则/修订", '
    '"confidence": 0.0 到 1.0 的小数}；无法判断时输出 []。\n'
    "suggested_text 必须是**可直接作为 system 规则执行的祈使句**（例如「回答不要"
    "使用列表、编号或分条，改用自然段落。」），不是变更描述：不要写「在 Policy "
    "中加入…」「调整 Persona 的…」这类描述改动的句子，也不要解释原因。\n"
    "规则写作要点：format / structure 的规则要同时禁止「列表、编号、分条」与"
    "「第一、第二、第三」这类行内序号枚举，并要求改用连贯的自然段落；length 的"
    "规则要要求简短、先给结论、限制篇幅；out_of_scope / forbidden_speech 的规则"
    "要写成明确的硬约束（不得…）。"
)


def _facet_vocabulary() -> str:
    """system 前缀里的属性词表（稳定静态文本，跨调用逐字一致）。"""
    return "\n".join(
        f"- {item['key']}（{item['label']}）→ 目标子系统：{item['target']}"
        for item in signals.FACETS
    )


CLASSIFY_SYSTEM_PREFIX = _CLASSIFY_RULES + _facet_vocabulary() + _CLASSIFY_OUTPUT_RULES
"""静态 system 规则（不含单次信号；稳定前缀的主体）。"""


@dataclass(frozen=True)
class Candidate:
    """一条分类候选；晋升之前不参与任何输出（GLOSSARY：Candidate）。

    字段（也就是 candidate 事件 payload 的字段，A4 依赖，稳定）：

    - `facet`：`signals` 的稳定属性 key（如 `length` / `format` / `timbre`）；
    - `target`：目标子系统（persona / policy / tts / recall）；
    - `kind`：候选类型（persona_revision / policy_candidate / policy_constraint /
      tts_config / fact_record）；
    - `suggested_text`：中文一句话可执行规则/修订；
    - `confidence`：0–1 的置信度（口径见模块 docstring）；
    - `source_signal_event_id`：来源信号事件 id（0 表示未持久化的纯逻辑调用）；
    - `guessed`：facet 是否由 LLM 从文本猜出（False = 用户显式选择）；
    - `signal_type`：来源信号的类型（dislike / regenerate / ...）。
    """

    facet: str
    target: str
    kind: str
    suggested_text: str
    confidence: float
    source_signal_event_id: int = 0
    guessed: bool = False
    signal_type: str = ""

    def to_payload(self) -> dict:
        """→ candidate 事件的 payload（字段名与顺序稳定，A4 直接消费）。"""
        return {key: getattr(self, key) for key in CANDIDATE_PAYLOAD_KEYS}

    @classmethod
    def from_payload(cls, payload: dict) -> "Candidate":
        """candidate 事件 payload → `Candidate`；未知 facet / 缺字段抛 ValueError。"""
        if not isinstance(payload, dict):
            raise ValueError("候选 payload 必须是 dict")
        missing = [key for key in CANDIDATE_PAYLOAD_KEYS if key not in payload]
        if missing:
            raise ValueError(f"候选 payload 缺字段：{', '.join(missing)}")
        facet = str(payload.get("facet") or "")
        signals.facet_info(facet)  # 未知 facet → ValueError（稳定 key 校验）
        confidence = payload.get("confidence")
        if isinstance(confidence, bool) or not isinstance(confidence, (int, float)):
            raise ValueError("候选 confidence 必须是数字")
        source_id = payload.get("source_signal_event_id")
        if isinstance(source_id, bool) or not isinstance(source_id, int):
            raise ValueError("候选 source_signal_event_id 必须是整数")
        return cls(
            facet=facet,
            target=str(payload.get("target") or ""),
            kind=str(payload.get("kind") or ""),
            suggested_text=str(payload.get("suggested_text") or ""),
            confidence=float(confidence),
            source_signal_event_id=source_id,
            guessed=bool(payload.get("guessed")),
            signal_type=str(payload.get("signal_type") or ""),
        )


# ----------------------------------------------------------------- 事件读取帮助


def _signal_payload(signal: dict) -> dict:
    """取出信号 payload：接受事件 dict（get_event/list_events 形状）或裸 payload。"""
    if not isinstance(signal, dict):
        raise ValueError("信号事件必须是 dict")
    payload = signal.get("payload")
    if isinstance(payload, dict):
        return payload
    return signal


def _signal_event_id(signal: dict) -> int:
    """事件 id（未持久化的纯逻辑调用返回 0；bool 不算整数）。"""
    value = signal.get("id") if isinstance(signal, dict) else None
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return value


def _known_facets(value: object) -> list[str]:
    """payload.facets → 已知稳定 key 列表（去重保序；未知 key 丢弃不猜）。"""
    if not isinstance(value, (list, tuple)):
        return []
    facets: list[str] = []
    for item in value:
        if isinstance(item, str) and item in signals.FACET_KEYS and item not in facets:
            facets.append(item)
    return facets


def _signal_type(payload: dict) -> str:
    return str(payload.get("signal_type") or "").strip()


def _signal_text(payload: dict) -> str:
    return str(payload.get("text") or "").strip()


def _is_learning(signal_type: str, payload: dict) -> bool:
    """学习回路信号：payload.learning 优先，缺失时按 signals 白名单推断。"""
    flag = payload.get("learning")
    if isinstance(flag, bool):
        return flag
    return signal_type in signals.LEARNING_SIGNAL_TYPES


def _needs_classification(
    payload: dict, *, learning: bool, facets: list[str], text: str
) -> bool:
    flag = payload.get("needs_classification")
    if isinstance(flag, bool):
        return flag
    return bool(learning and not facets and text)


# --------------------------------------------------------------- 提示词构造（稳定前缀）

def _snapshot_text(value: object) -> str:
    """快照里的一个文本值 → 文本（dict 优先取 `text` 字段，否则稳定 JSON）。"""
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        text = value.get("text")
        if isinstance(text, str) and text.strip():
            return text.strip()
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return str(value).strip()


def _snapshot_policy(value: object) -> list[str]:
    """快照里的 Policy → 条目文本列表（字符串 / 字符串列表 / dict 都接受）。"""
    if value is None:
        return []
    items = list(value) if isinstance(value, (list, tuple)) else [value]
    lines: list[str] = []
    for item in items:
        text = _snapshot_text(item)
        if text:
            lines.append(text)
    return lines


def render_snapshot(snapshot: dict | None = None) -> str:
    """Persona/Policy 快照 → 稳定前缀里的文本；空快照给固定占位（仍可用）。

    A4 传 `snapshot` 形状：None 或
    `{"persona": 文本 | {"text": 文本, ...}, "policy": 文本 | list[文本 | dict]}`
    （policy 的 dict 项优先取 `text` 字段）。额外键忽略；同一 snapshot 逐字
    稳定——信号事件不进前缀，进尾部。
    """
    if not isinstance(snapshot, dict) or not snapshot:
        return SNAPSHOT_EMPTY_TEXT
    lines: list[str] = []
    persona = _snapshot_text(snapshot.get("persona"))
    if persona:
        lines.append(f"Persona：{persona}")
    policy = _snapshot_policy(snapshot.get("policy"))
    if policy:
        lines.append("Policy：")
        lines.extend(f"- {item}" for item in policy)
    return "\n".join(lines) if lines else SNAPSHOT_EMPTY_TEXT


def build_system_prefix(snapshot: dict | None = None) -> str:
    """稳定 system 前缀 = 静态分类规则 + 当前 Persona/Policy 快照文本。

    同一 snapshot 下逐字稳定（信号事件不进前缀），以命中厂商前缀缓存——
    命中是软目标不是契约（以 C2 归一化 usage 字段为准）。
    """
    return (
        f"{CLASSIFY_SYSTEM_PREFIX}\n\n"
        "当前 Persona 与 Policy 快照（只作分类参考，不要求改动它们）：\n"
        f"{render_snapshot(snapshot)}"
    )


def build_classify_tail(signal: dict) -> str:
    """尾部：本次信号事件 + 分类指令（信号内容不进入 system 前缀）。"""
    payload = _signal_payload(signal)
    signal_type = _signal_type(payload)
    label = SIGNAL_LABELS.get(signal_type, signal_type or "未知")
    lines = [
        "【本次信号】",
        f"信号类型：{signal_type or '未知'}（{label}）",
        f"用户原话：{_signal_text(payload)}",
    ]
    facets = _known_facets(payload.get("facets"))
    if facets:
        labels = "、".join(
            f"{signals.facet_info(facet)['label']}（{facet}）" for facet in facets
        )
        lines.append(f"用户已选属性：{labels}")
    lines.extend(
        [
            "",
            "【分类指令】",
            "只判断上面这句话表达了哪个属性的偏好（可多选），不评审改动好坏；"
            "按 system 里的属性词表与输出格式（facet / suggested_text / "
            "confidence），只输出 JSON 数组。",
        ]
    )
    return "\n".join(lines)


def build_classify_messages(snapshot: dict | None, signal: dict) -> list[dict]:
    """构造分类窄调用的消息：稳定前缀在前，信号事件与指令在尾部。

    两条消息：system（静态规则 + Persona/Policy 快照）+ user（信号 + 指令）。
    同一 snapshot 下 system 逐字稳定，与具体信号无关（前缀缓存的软目标）。
    """
    return [
        {"role": "system", "content": build_system_prefix(snapshot)},
        {"role": "user", "content": build_classify_tail(signal)},
    ]


# --------------------------------------------------------------------- 纯逻辑出口


def _suggested_text(facet: str, text: str) -> str:
    """facet 可执行规则模板 +（可选）用户原话括注；原话为空时规则独立成句。

    规则主体是祈使句（`SUGGESTED_TEMPLATES`），用户原话只作来源括注附后：
    这样同一条规则在不同原话下主体稳定、可去重，A4 原样晋升后可直接执行。
    """
    template = SUGGESTED_TEMPLATES.get(facet) or f"按用户对属性「{facet}」的偏好调整回答。"
    if not text:
        return template
    return template + SUGGESTED_USER_TEXT_SUFFIX.format(text=text)


def _candidate_for(
    facet: str,
    *,
    suggested_text: str,
    source_signal_event_id: int,
    guessed: bool,
    confidence: float,
    signal_type: str,
) -> Candidate:
    route = signals.facet_info(facet)
    return Candidate(
        facet=route["key"],
        target=route["target"],
        kind=route["kind"],
        suggested_text=suggested_text,
        confidence=float(confidence),
        source_signal_event_id=source_signal_event_id,
        guessed=guessed,
        signal_type=signal_type,
    )


def classify_signal(
    signal: dict,
    *,
    snapshot: dict | None = None,
    llm=None,
) -> list[Candidate]:
    """一条信号事件 → 零到多条候选（纯逻辑；只有猜属性时调一次 LLM）。

    `signal` 是 A1 `get_event`/`list_events` 返回的事件 dict（也可直接传裸
    payload dict）；`snapshot` 是当前 Persona/Policy 文本（A4 传入，形状见
    `render_snapshot`）；`llm` 缺省取 `providers.get_llm()`，测试可注入
    fake（协议同 `providers.LLMProvider.complete`）。

    显式否定（dislike/regenerate + facets）**不调 LLM**；facets 与 text 都空
    的纯负信号、以及 telemetry（复制/朗读）返回空列表（降置信度是 A4 的事）。
    坏响应/模型异常不抛穿，返回空候选并打印一行告警（分类是旁路，不阻塞会话
    边界）。
    """
    payload = _signal_payload(signal)
    signal_type = _signal_type(payload)
    facets = _known_facets(payload.get("facets"))
    text = _signal_text(payload)
    if not _is_learning(signal_type, payload):
        return []
    source_id = _signal_event_id(signal)

    if facets:
        # 显式否定：用户已选属性，直接按路由表产出高置信候选，不问模型。
        if signal_type not in EXPLICIT_NEGATIVE_TYPES:
            return []
        return [
            _candidate_for(
                facet,
                suggested_text=_suggested_text(facet, text),
                source_signal_event_id=source_id,
                guessed=False,
                confidence=EXPLICIT_CONFIDENCE,
                signal_type=signal_type,
            )
            for facet in facets
        ]

    # 无属性有文本 → LLM 猜属性（纯负信号、坏事件都不触发模型调用）。
    if text and _needs_classification(payload, learning=True, facets=facets, text=text):
        return _classify_text(
            signal,
            text=text,
            source_signal_event_id=source_id,
            signal_type=signal_type,
            snapshot=snapshot,
            llm=llm,
        )
    return []


def _classify_text(
    signal: dict,
    *,
    text: str,
    source_signal_event_id: int,
    signal_type: str,
    snapshot: dict | None,
    llm,
) -> list[Candidate]:
    """无属性有文本的窄调用：一次 `LLMProvider.complete` + 健壮 JSON 解析。

    只问「这句话表达了哪个属性的偏好」（不评审）；坏响应/模型异常不抛穿，
    返回空候选并打印一行告警（分类是旁路，不阻塞会话边界）。
    """
    provider = llm if llm is not None else _default_llm()
    messages = build_classify_messages(snapshot, signal)
    try:
        reply = provider.complete(
            messages, max_tokens=LLM_MAX_TOKENS, temperature=LLM_TEMPERATURE
        )
    except Exception as exc:  # noqa: BLE001 - 分类旁路：任何模型错误都不抛穿
        _warn(f"LLM 调用失败，返回空候选：{type(exc).__name__}: {exc}")
        return []
    response_text = reply if isinstance(reply, str) else getattr(reply, "text", "")
    return _parse_candidates(
        str(response_text or ""),
        source_signal_event_id=source_signal_event_id,
        signal_type=signal_type,
        signal_text=text,
    )


def _default_llm():
    """缺省客户端经 `providers.get_llm()`（A3 走 seam，不碰 llm.py 内部）。"""
    import providers  # noqa: PLC0415 - 懒 import，纯逻辑测试不构造客户端

    return providers.get_llm()


def _warn(message: str) -> None:
    """分类告警（与 events 迁移的告警风格一致：旁路错误只打印，不抛）。"""
    print(f"[classifier] {message}", flush=True)


def _short(text: object, limit: int = 120) -> str:
    """日志里的一行短文本（压缩空白 + 截断）。"""
    return " ".join(str(text or "").split())[:limit]


def _extract_json_array(text: str) -> list | None:
    """从模型回复里提取 JSON 数组；容忍前后缀/代码块，失败返回 None。"""
    raw = str(text or "").strip()
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        parsed = None
    if isinstance(parsed, list):
        return parsed
    start = raw.find("[")
    end = raw.rfind("]")
    if start == -1 or end <= start:
        return None
    try:
        parsed = json.loads(raw[start : end + 1])
    except (json.JSONDecodeError, TypeError):
        return None
    return parsed if isinstance(parsed, list) else None


def _normalize_confidence(value: object) -> float | None:
    """模型自报置信度 → [0, 1] 的 float；坏值（bool/非数字/NaN/Inf）返回 None。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        try:
            value = float(value.strip())
        except ValueError:
            return None
    if not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not math.isfinite(number):
        return None
    return max(0.0, min(1.0, number))


def _ensure_executable_rule(facet: str, text: str) -> str:
    """把模型给的规则补齐成可执行规则（只对 format / structure 兜底）。

    真实模型只写「不要使用列表」时，会理解成「不要 Markdown 列表」，然后用单段
    + 「第一，第二，第三」继续枚举（A5/隐式 golden 实测）。这里按固定要素补齐：
    禁止列表/编号/分条 + 禁止行内序号枚举；不改 facet、不覆盖模型给的其它内容。
    """
    clauses = _ROW_RULE_CLAUSES.get(facet)
    if clauses is None or not text:
        return text
    list_clause, ordinal_clause = clauses
    rule = text.strip().rstrip("。；; ")
    if not any(word in rule for word in ("列表", "编号", "分条")):
        rule = f"{list_clause}；{rule}"
    if not any(word in rule for word in ("第一", "序号", "枚举")):
        rule = f"{rule}；{ordinal_clause}"
    return (rule + "。")[:MAX_SUGGESTED_CHARS]


def _model_suggested_text(value: object, facet: str, signal_text: str) -> str:
    """模型给的建议文本；缺/空则退回 facet 模板（不丢候选），超长截断。

    format / structure 的规则再做一次确定性补齐（`_ensure_executable_rule`）：
    规则必须是**可执行**的完整约束，不能只是「不要使用列表」的半句。
    """
    text = str(value or "").strip()
    if not text:
        return _suggested_text(facet, signal_text)
    return _ensure_executable_rule(facet, text[:MAX_SUGGESTED_CHARS])


def _parse_candidates(
    text: str,
    *,
    source_signal_event_id: int,
    signal_type: str,
    signal_text: str,
) -> list[Candidate]:
    """模型回复 → 候选；未知 facet / 坏置信度丢弃，重复 facet 保首个。"""
    items = _extract_json_array(text)
    if items is None:
        _warn(f"分类响应不是 JSON 数组，返回空候选：{_short(text)!r}")
        return []
    candidates: list[Candidate] = []
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        facet = str(item.get("facet") or "").strip()
        if facet not in signals.FACET_KEYS or facet in seen:
            continue
        confidence = _normalize_confidence(item.get("confidence"))
        if confidence is None:
            continue
        candidates.append(
            _candidate_for(
                facet,
                suggested_text=_model_suggested_text(
                    item.get("suggested_text"), facet, signal_text
                ),
                source_signal_event_id=source_signal_event_id,
                guessed=True,
                confidence=confidence,
                signal_type=signal_type,
            )
        )
        seen.add(facet)
    return candidates


# --------------------------------------------------------------- A4 交接：候选事件


def list_candidates(
    store,
    *,
    source_signal_event_id: int | None = None,
) -> list[Candidate]:
    """candidate 事件 → `Candidate` 列表（A4 晋升的读入口）；坏 payload 跳过告警。

    读的是 A1 事件库的原始追加顺序（`EventStore.list_events`），不依赖
    timeline 投影；`source_signal_event_id` 给定时只留该信号产出的候选。
    """
    wanted = None
    if source_signal_event_id is not None:
        wanted = int(source_signal_event_id)
    candidates: list[Candidate] = []
    for event in store.list_events(CANDIDATE_TYPE):
        payload = event.get("payload") if isinstance(event, dict) else None
        try:
            candidate = Candidate.from_payload(payload)
        except (TypeError, ValueError) as exc:
            event_id = event.get("id") if isinstance(event, dict) else "?"
            _warn(f"跳过坏候选事件 #{event_id}：{exc}")
            continue
        if wanted is not None and candidate.source_signal_event_id != wanted:
            continue
        candidates.append(candidate)
    return candidates


def _candidate_external_key(signal_event_id: int, candidate: Candidate) -> str:
    """候选事件的稳定 external_key（同一 signal+facet 只写一次，防并发重复）。"""
    return f"a3:candidate:{signal_event_id}:{candidate.facet}:{candidate.kind}"


def classify_and_record(
    signal_event_id: int,
    *,
    store,
    snapshot: dict | None = None,
    llm=None,
) -> list[Candidate]:
    """读一条 signal 事件 → 分类 → 把每条候选追加为 `type="candidate"` 事件。

    幂等：同一 signal 已有 candidate 事件时**不重复分类、不重复写入**（A4 会在
    会话边界反复调用）；返回**本次写入**的候选列表（已有候选/没有候选都返回
    `[]`）。非 signal 事件、不存在的事件 id 返回 `[]` 且只打印告警——分类是
    旁路，不阻塞会话边界。本函数不晋升、不改 Persona/Policy。
    """
    try:
        event_id = int(signal_event_id)
    except (TypeError, ValueError):
        raise ValueError("signal_event_id 必须是整数") from None
    event = store.get_event(event_id)
    if event is None:
        _warn(f"signal 事件不存在：#{event_id}")
        return []
    if event.get("type") != signals.SIGNAL_TYPE:
        _warn(f"不是信号事件，跳过分类：#{event_id}（type={event.get('type')!r}）")
        return []
    if list_candidates(store, source_signal_event_id=event_id):
        return []
    written: list[Candidate] = []
    for candidate in classify_signal(event, snapshot=snapshot, llm=llm):
        store.append_event(
            CANDIDATE_TYPE,
            conversation_id=event.get("conversation_id") or "",
            response_id=event.get("response_id"),
            payload=candidate.to_payload(),
            external_key=_candidate_external_key(event_id, candidate),
        )
        written.append(candidate)
    return written


def _pending_signal_events(store) -> list[dict]:
    """`learning=True` 且尚无 candidate 事件的 signal 事件（按事件 id 升序）。"""
    events = store.list_events(signals.SIGNAL_TYPE)
    classified = {candidate.source_signal_event_id for candidate in list_candidates(store)}
    pending: list[dict] = []
    for event in events:
        payload = event.get("payload")
        payload = payload if isinstance(payload, dict) else {}
        if not _is_learning(_signal_type(payload), payload):
            continue
        if event.get("id") in classified:
            continue
        pending.append(event)
    return pending


def classify_pending(
    store,
    *,
    snapshot: dict | None = None,
    llm=None,
    limit: int = DEFAULT_PENDING_LIMIT,
) -> list[Candidate]:
    """扫描待分类的学习信号并分类（A4 在会话边界调用；`limit` 防失控）。

    「待分类」= `learning=True` 且尚无 candidate 事件的 signal 事件；按事件
    id 升序处理最多 `limit` 条（钳到 ≤`MAX_PENDING_LIMIT`，≤0 不做事）。显式
    否定不调模型、直接产候选；无属性有文本的信号才走一次 LLM。没有候选的
    纯负/「喜欢」信号会在下次边界被再次扫描（不调模型、无副作用）；模型坏
    响应不留占位事件，留待下次重试。本函数**不触发晋升、不改 Persona/Policy**。
    """
    try:
        requested = int(limit)
    except (TypeError, ValueError):
        raise ValueError("limit 必须是整数") from None
    effective = max(0, min(requested, MAX_PENDING_LIMIT))
    if effective == 0:
        return []
    written: list[Candidate] = []
    for event in _pending_signal_events(store)[:effective]:
        written.extend(
            classify_and_record(event["id"], store=store, snapshot=snapshot, llm=llm)
        )
    return written
