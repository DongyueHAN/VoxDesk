"""用户信号面（A2）：属性词表、属性→子系统路由、信号事件写入。

尾注（回答下方的操作条）是**与本次回答绑定的信号面**：不朗读、不进入
正文、不进入模型输出（docs/design/user-signals.md）。本模块只做信号的
**写侧**，分三块：

- `FACETS` / `facet_info()`：属性维度的稳定 key + 中文 label（尾注弹窗与
  A3 分类器共用同一份词表）。
- `route_facets()`：属性 → 目标子系统。**最容易做错的地方**（design
  §属性维度决定路由）：同一条「不喜欢」里不同属性指向完全不同的子系统。
  音色/语速/音量只路由到 TTS 配置，**不产生 Policy**；性格/语气/称呼归
  Persona；长度/格式/结构与越界发言归 Policy；内容错误/说错事实只记事实
  类记录，**不产生 Policy**。一句话：音色不是性格。
- `record_signal()`：把一次用户动作校验后经 A1 `EventStore` 追加为
  `type="signal"` 事件；事件必须能定位到具体那条 assistant 回答
  （会话 messages 下标 + response_id + created_at）。

信号类型白名单（design §七个按钮；分享不建）：
    like / dislike / regenerate → learning=True，进学习回路
    copy / replay               → learning=False，弱遥测（说明有用）
「额度」按钮只显示 usage，不产生事件（design：额度只是显示）。

分类器（A3）不在本票：「不喜欢」一个属性都没选但有文本时，这里只记录
文本 + 空 facets，并标 `needs_classification=True`；猜属性是 A3 的活。
"""

from __future__ import annotations

import re

from store import ChatNotFound

# 事件类型沿用 A1 的开放字符串（events.py 的 `type` 列；A1 测试已用 "signal"）。
SIGNAL_TYPE = "signal"

# 学习回路只收显式评价与重新生成；复制/朗读是弱遥测（design §事件与候选）。
LEARNING_SIGNAL_TYPES = frozenset({"like", "dislike", "regenerate"})
SIGNAL_TYPES = ("like", "dislike", "regenerate", "copy", "replay")

IMPLICIT_SIGNAL_TYPE = "implicit_correction"
"""聊天消息里启发式识别出的**隐式纠正**信号（M1 用户故事 1：连说三次「别用列表」）。

与尾注白名单 `SIGNAL_TYPES` 分开：隐式信号**只能**由聊天路径的启发式识别写入，
不开放给 `/api/signals`（尾注是用户显式操作）。写出的仍是 A2 的 `type="signal"`
事件，payload 多一个 `implicit=True`，`learning=True` / `needs_classification=True`
（facets 为空，属性由 A3 从文本猜）；隐式信号**不改变本轮回复**，只进候选池，
等「同一 facet 的隐式信号 ≥2」（ADR-0002「阈值只用于隐式信号」）才晋升生效。
"""

MAX_TEXT_CHARS = 1000

MAX_IMPLICIT_CORRECTION_CHARS = 200
"""一条隐式纠正文本的截断长度（信号文本上限仍是 `MAX_TEXT_CHARS`）。"""

_IMPLICIT_CLAUSE_SPLIT = re.compile(r"[。！？；!?;\n，,]+")
"""把用户消息切成短句/分句：隐式纠正通常只占其中一句（如「别用列表」）。"""

_IMPLICIT_PATTERNS = (
    # 格式：列表 / 清单 / 编号 / 分条 / Markdown（「别用列表」「不用列表」「别列清单」…）
    re.compile(
        r"(?:别|不要|不用|不需要|不许|不准)(?:再|又)?"
        r"(?:用|使用|列|给|写|整|搞|分|用这种|用那些)?(?:我)?(?:这种|那些)?"
        r"(?:列表|清单|编号|分条|条目|markdown|表格)",
        re.IGNORECASE,
    ),
    re.compile(r"(?:别|不要)(?:再)?(?:列|分)了?"),  # 短句「别列了」「别分了」
    # 长度：「太长了」「太啰嗦」「说短点」「简短一点」「说重点」…
    re.compile(
        r"太长(?:了|啦)?|太啰嗦|太冗长|太繁琐|"
        r"(?:回答|回复|说的|内容|文字|篇幅|你)(?:太|有点太|过于)(?:长|冗长|啰嗦|多)|"
        r"(?:说|讲|回答|写)(?:得|的)?(?:短|简短|精炼|精简|简洁)(?:点|一点|些)?|"
        r"简短(?:点|一点|些)?|精简(?:点|一点)?|短(?:点|一点|些)|"
        r"少(?:说|写)(?:点|一点)|说重点|别(?:再)?那么长|不要(?:再)?那么长"
    ),
    # 语气 / 风格：「别这样」「不要这么说」「换个说法」「语气太冲」「自然一点」…
    re.compile(
        r"别这样|不要这样|别这么说|不要这样说|换个说法|换个语气|"
        r"别用这种(?:语气|腔调)|不要用这种(?:语气|腔调)|语气(?:太|别|不要)|"
        r"太(?:冲|正式|生硬|官方)了?|(?:自然|随意|口语|亲切|温柔)(?:一)?点|"
        r"(?:别|不要)(?:这么|那么)(?:官方|生硬|正式|客气)"
    ),
    # 结构：「别分点」「不要用小标题」「别用序号」…
    re.compile(r"(?:别|不要|不用)(?:再)?(?:分点|用小标题|用标题|分层|用序号)"),
    # 边界 / 不该说的话：「别说这个」「别聊政治」「别叫我宝贝」「越界了」…
    re.compile(r"(?:别|不要|不用|不许)(?:再)?(?:叫我|喊我|称我)"),
    re.compile(
        r"(?:别|不要)(?:再)?(?:提|说|聊|谈)(?:这个|这些|那个|那些|这类|这种)|"
        r"越界|不该(?:说|提|聊|谈)|不应该(?:说|提|聊|谈)"
    ),
)
"""隐式纠正的启发式模式表（按分句匹配；命中即返回该分句）。

口径是**启发式**不是分类器：只负责「这句话像不像一次纠正」；表达了哪个属性
由 A3 分类器从文本猜（`needs_classification=True`）。因此宁可宽一点——真正的
facet 判断、阈值与晋升都在下游；误报最多多一条待分类信号，不会直接改规矩。
"""

# 属性维度：key 是稳定标识（写事件、A3 分类器输出），label 只用于展示。
# 路由字段 target/kind 见 design §属性维度决定路由。
FACETS = (
    {"key": "personality", "label": "性格", "target": "persona", "kind": "persona_revision"},
    {"key": "tone", "label": "语气", "target": "persona", "kind": "persona_revision"},
    {"key": "address", "label": "称呼", "target": "persona", "kind": "persona_revision"},
    {"key": "length", "label": "长度", "target": "policy", "kind": "policy_candidate"},
    {"key": "format", "label": "格式", "target": "policy", "kind": "policy_candidate"},
    {"key": "structure", "label": "结构", "target": "policy", "kind": "policy_candidate"},
    {"key": "out_of_scope", "label": "越界发言", "target": "policy", "kind": "policy_constraint"},
    {
        "key": "forbidden_speech",
        "label": "不该说的话",
        "target": "policy",
        "kind": "policy_constraint",
    },
    {"key": "timbre", "label": "音色", "target": "tts", "kind": "tts_config"},
    {"key": "speed", "label": "语速", "target": "tts", "kind": "tts_config"},
    {"key": "volume", "label": "音量", "target": "tts", "kind": "tts_config"},
    {"key": "content_error", "label": "内容错误", "target": "recall", "kind": "fact_record"},
    {"key": "wrong_fact", "label": "说错事实", "target": "recall", "kind": "fact_record"},
)
FACET_KEYS = tuple(item["key"] for item in FACETS)
_FACET_BY_KEY = {item["key"]: item for item in FACETS}


def facet_info(key: str) -> dict:
    """按稳定 key 取属性定义（key/label/target/kind 的副本）；未知抛 ValueError。"""
    try:
        return dict(_FACET_BY_KEY[str(key)])
    except KeyError:
        raise ValueError(f"未知属性：{key!r}") from None


def normalize_facets(facets: object) -> list[str]:
    """把 facets 入参归一化为去重后的稳定 key 列表；未知 key / 非列表抛 ValueError。

    只认精确的稳定 key（不 strip、不猜大小写）：写进事件的是 key，展示才用
    label，避免「Length」「length 」这类近似值污染候选数据。
    """
    if facets is None:
        return []
    if isinstance(facets, str) or not isinstance(facets, (list, tuple)):
        raise ValueError("facets 必须是属性 key 的列表")
    normalized: list[str] = []
    for item in facets:
        if not isinstance(item, str) or item not in _FACET_BY_KEY:
            raise ValueError(f"未知属性：{item!r}")
        if item not in normalized:
            normalized.append(item)
    return normalized


def route_facets(facets: object) -> list[dict]:
    """属性 key 列表 → 路由条目 `[{facet,label,target,kind}]`（顺序同入参，去重）。

    A3（分类器产出候选）与 A4（晋升）复用同一张表；音色/语速/音量在这里
    只会得到 target=tts，不会产生 Policy 候选。
    """
    routes: list[dict] = []
    for key in normalize_facets(facets):
        info = _FACET_BY_KEY[key]
        routes.append(
            {
                "facet": info["key"],
                "label": info["label"],
                "target": info["target"],
                "kind": info["kind"],
            }
        )
    return routes


def _normalize_text(text: object) -> str:
    if text is None:
        return ""
    if not isinstance(text, str):
        raise ValueError("text 必须是字符串")
    normalized = text.strip().replace("\x00", "")
    if len(normalized) > MAX_TEXT_CHARS:
        raise ValueError(f"信号文本超过 {MAX_TEXT_CHARS} 字")
    return normalized


def detect_implicit_correction(text: object) -> str | None:
    """从一条聊天消息里识别**隐式纠正**，返回纠正分句；没命中返回 None。

    M1 用户故事 1 的入口：用户不一定点「不喜欢」，而是直接说「别用列表」
    「太长了，说短点」。这是启发式（见 `_IMPLICIT_PATTERNS`），只判断「像不像
    一次纠正」，**不判断属性**——facet 由 A3 分类器从文本猜，两条同 facet 的
    隐式信号才达到晋升阈值（ADR-0002）。纯函数、零 IO，聊天路径在用户消息
    落库后调用；返回值是命中的那个分句（截断到
    `MAX_IMPLICIT_CORRECTION_CHARS`），不是整条消息。
    """
    if not isinstance(text, str):
        return None
    message = text.strip().replace("\x00", "")
    if not message:
        return None
    for raw in _IMPLICIT_CLAUSE_SPLIT.split(message):
        clause = raw.strip()
        if not clause:
            continue
        if any(pattern.search(clause) for pattern in _IMPLICIT_PATTERNS):
            return clause[:MAX_IMPLICIT_CORRECTION_CHARS]
    return None


def _load_conversation(store, conversation_id: str) -> dict:
    """取会话：活跃优先，归档也允许（尾注对历史回答仍可评价）。

    找不到抛 `store.ChatNotFound`（HTTP 层沿用 404 契约）。事件是旁路，
    归档会话的写入只落到事件库、不改 JSON 会话历史。
    """
    try:
        return store.get(conversation_id)
    except ChatNotFound:
        try:
            return store.get(conversation_id, archived=True)
        except ChatNotFound:
            raise ChatNotFound("会话不存在") from None


def resolve_answer(
    store,
    conversation_id: object,
    *,
    response_index: object = None,
    response_id: object = None,
) -> tuple[int, dict]:
    """在会话历史里定位一条 assistant 回答，返回 (messages 下标, 消息 dict)。

    `response_index` 是 `store.get(conversation_id)["messages"]` 的 0-based
    下标（前端渲染时带出）；`response_id` 是可选（只有 track_playback 的回答
    才有）。两者都给时必须一致。定位失败抛 `ChatNotFound`（404）：会话不存在、
    下标越界、目标不是 assistant、response_id 不匹配都算「回答不存在」；
    参数形状错误抛 ValueError（400）。
    """
    conversation_id = str(conversation_id or "").strip()
    if not conversation_id:
        raise ValueError("conversation_id 不能为空")

    wanted_id: str | None = None
    if response_id is not None:
        if not isinstance(response_id, str):
            raise ValueError("response_id 必须是字符串")
        wanted_id = response_id.strip() or None

    if response_index is not None:
        if isinstance(response_index, bool) or not isinstance(response_index, int):
            raise ValueError("response_index 必须是整数")
        if response_index < 0:
            raise ValueError("response_index 不能为负数")
    elif wanted_id is None:
        raise ValueError("必须提供 response_index 或 response_id")

    chat = _load_conversation(store, conversation_id)
    messages = chat.get("messages") or []

    if response_index is not None:
        if not 0 <= response_index < len(messages):
            raise ChatNotFound("回答不存在")
        message = messages[response_index]
        if message.get("role") != "assistant":
            raise ChatNotFound("回答不存在")
        if wanted_id is not None and message.get("response_id") != wanted_id:
            raise ValueError("回答标识不匹配")
        return response_index, message

    index = next(
        (
            i
            for i, message in enumerate(messages)
            if message.get("role") == "assistant" and message.get("response_id") == wanted_id
        ),
        None,
    )
    if index is None:
        raise ChatNotFound("回答不存在")
    return index, messages[index]


def record_signal(
    event_store,
    store,
    *,
    signal_type: object,
    conversation_id: object,
    facets: object = (),
    text: object = "",
    response_index: object = None,
    response_id: object = None,
    occurred_at: object = None,
) -> dict:
    """校验一次用户信号并追加为 A1 `type="signal"` 事件。

    返回 additive 结果 dict（server 的 `/api/signals` 直接展开）：
    `event_id` / `signal_type` / `conversation_id` / `learning` /
    `needs_classification` / `answer`（定位器）/ `facets`（路由条目）。

    payload 形状（写侧原始数据，只追加）：
        signal_type, facets（稳定 key 列表）, text, learning,
        needs_classification, answer{response_index,response_id,created_at},
        replaces（仅 regenerate，指向被顶掉的回答）,
        usage（仅当回答消息有 C2 归一化额度时携带）。
    """
    signal_type = str(signal_type or "").strip()
    if signal_type not in SIGNAL_TYPES:
        raise ValueError(f"未知信号类型：{signal_type!r}")
    normalized_facets = normalize_facets(facets)
    normalized_text = _normalize_text(text)
    index, message = resolve_answer(
        store,
        conversation_id,
        response_index=response_index,
        response_id=response_id,
    )
    conversation_id = str(conversation_id or "").strip()
    answer = {
        "response_index": index,
        "response_id": message.get("response_id"),
        "created_at": message.get("created_at"),
    }
    learning = signal_type in LEARNING_SIGNAL_TYPES
    needs_classification = signal_type == "dislike" and not normalized_facets and bool(normalized_text)
    payload: dict = {
        "signal_type": signal_type,
        "facets": normalized_facets,
        "text": normalized_text,
        "learning": learning,
        "needs_classification": needs_classification,
        "answer": dict(answer),
    }
    if signal_type == "regenerate":
        # 就地替换的偏差：存储层仍会留下新 assistant 消息（见 A2 报告），
        # 事件里用 replaces 指向被顶掉的回答，历史数据不必迁移（design）。
        payload["replaces"] = dict(answer)
    usage = message.get("usage")
    if isinstance(usage, dict) and usage:
        payload["usage"] = usage

    event_id = event_store.append_event(
        SIGNAL_TYPE,
        conversation_id=conversation_id,
        response_id=answer["response_id"],
        occurred_at=occurred_at,
        payload=payload,
    )
    return {
        "event_id": event_id,
        "signal_type": signal_type,
        "conversation_id": conversation_id,
        "learning": learning,
        "needs_classification": needs_classification,
        "answer": dict(answer),
        "facets": route_facets(normalized_facets),
    }


def record_implicit_signal(
    event_store,
    store,
    *,
    conversation_id: object,
    text: object,
    response_index: object = None,
    response_id: object = None,
    occurred_at: object = None,
) -> dict:
    """把一条聊天消息命中的隐式纠正追加为 `learning` 的 signal 事件（旁路）。

    M1 用户故事 1：用户没有点尾注按钮，而是在聊天里直接说「别用列表」。
    `text` 是 `detect_implicit_correction()` 返回的纠正分句；`response_index` /
    `response_id` 指向前一条 assistant 回答（首轮没有上一条回答时可为 None，
    事件照样记录——用户是在对下一次回答预先提要求）。

    payload 比 A2 的显式信号多一个 `implicit=True`；facets 恒为空、由 A3 从
    文本猜属性；事件**不改变本轮回复**。`store` 只用于解析回答定位（可选），
    写入只落到事件库（只追加）。返回 additive 摘要，供测试/日志消费。
    """
    conversation_id = str(conversation_id or "").strip()
    if not conversation_id:
        raise ValueError("conversation_id 不能为空")
    normalized_text = _normalize_text(text)
    if not normalized_text:
        raise ValueError("隐式纠正文本不能为空")
    answer: dict | None = None
    answer_response_id: str | None = None
    if response_index is not None or response_id is not None:
        index, message = resolve_answer(
            store,
            conversation_id,
            response_index=response_index,
            response_id=response_id,
        )
        answer = {
            "response_index": index,
            "response_id": message.get("response_id"),
            "created_at": message.get("created_at"),
        }
        answer_response_id = answer["response_id"]
    payload = {
        "signal_type": IMPLICIT_SIGNAL_TYPE,
        "facets": [],
        "text": normalized_text,
        "learning": True,
        "needs_classification": True,
        "implicit": True,
        "answer": answer,
    }
    event_id = event_store.append_event(
        SIGNAL_TYPE,
        conversation_id=conversation_id,
        response_id=answer_response_id,
        occurred_at=occurred_at,
        payload=payload,
    )
    return {
        "event_id": event_id,
        "signal_type": IMPLICIT_SIGNAL_TYPE,
        "conversation_id": conversation_id,
        "learning": True,
        "needs_classification": True,
        "implicit": True,
        "text": normalized_text,
        "answer": answer,
    }
