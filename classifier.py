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
- 穷尽/遥测：不产生候选。

候选以**事件**交付（只追加，`CANDIDATE_TYPE`）：A4 在会话边界读 candidate
事件做晋升，本模块**不写 Persona/Policy、不触发晋升**。`Candidate.to_payload()`
的字段就是 candidate 事件 payload 的稳定契约（A4 直接消费）：

    facet / target / kind / suggested_text / confidence /
    source_signal_event_id / guessed / signal_type

`classify_signal` 是纯逻辑（可注入 fake llm）；`classify_and_record` /
`classify_pending` 只把候选追加为 candidate 事件，幂等（同一 signal 已有候选
事件时不重复写）。
"""

from __future__ import annotations

from dataclasses import dataclass

import signals

CANDIDATE_TYPE = "candidate"
"""候选事件的 `type`（只追加）。A4 晋升读这批事件，信号事件本身不被改写。"""

EXPLICIT_CONFIDENCE = 0.9
"""显式否定（用户已选属性）的候选置信度；高置信，无需次数阈值（ADR-0002）。"""

EXPLICIT_NEGATIVE_TYPES = frozenset({"dislike", "regenerate"})
"""带属性时可直接路由的显式否定类型；其他学习信号（喜欢）当前不产候选。"""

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

# 建议文本模板：覆盖 design 全部属性语义（label 出现在句子里，便于 UI/晋升
# 直接展示）；有用户原话时以「模板：原话」形式拼接，无原话时模板独立可用。
SUGGESTED_TEMPLATES = {
    "personality": "按这次反馈调整 Persona 的性格设定",
    "tone": "按这次反馈调整 Persona 的语气",
    "address": "按这次反馈调整 Persona 的称呼方式",
    "length": "在 Policy 中加入回答长度约束",
    "format": "在 Policy 中加入回答格式约束",
    "structure": "在 Policy 中加入回答结构约束",
    "out_of_scope": "在 Policy 中加入硬约束，禁止越界发言",
    "forbidden_speech": "在 Policy 中加入硬约束（不该说的话），禁止这些话术",
    "timbre": "调整 TTS 音色配置",
    "speed": "调整 TTS 语速配置",
    "volume": "调整 TTS 音量配置",
    "content_error": "记录一条内容错误的事实纠正",
    "wrong_fact": "记录一条说错事实的纠正",
}
"""facet → 中文一句话建议模板（与 `signals.FACETS` 的 13 个稳定 key 一一对应）。"""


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


# --------------------------------------------------------------------- 纯逻辑出口


def _suggested_text(facet: str, text: str) -> str:
    """facet 规则模板 + 用户原话；原话为空时模板独立成句。"""
    template = SUGGESTED_TEMPLATES.get(facet) or f"记录用户对属性「{facet}」的偏好"
    return f"{template}：{text}" if text else template


def _candidate_for(
    facet: str,
    *,
    text: str,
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
        suggested_text=_suggested_text(route["key"], text),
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
                text=text,
                source_signal_event_id=source_id,
                guessed=False,
                confidence=EXPLICIT_CONFIDENCE,
                signal_type=signal_type,
            )
            for facet in facets
        ]

    # 无属性有文本 → LLM 猜属性（下一步实现；纯负信号直接没有候选）。
    if _needs_classification(payload, learning=True, facets=facets, text=text):
        return _classify_text(
            payload,
            text=text,
            source_signal_event_id=source_id,
            signal_type=signal_type,
            snapshot=snapshot,
            llm=llm,
        )
    return []


def _classify_text(
    payload: dict,
    *,
    text: str,
    source_signal_event_id: int,
    signal_type: str,
    snapshot: dict | None,
    llm,
) -> list[Candidate]:
    """无属性有文本的窄调用（下一步：稳定前缀提示 + 健壮 JSON 解析）。"""
    return []
