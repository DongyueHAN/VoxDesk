"""Opt-in host prefetch on an already isolated, authorized message store."""
from datetime import datetime
import re

from events import TZ
from recall import injection_preview, parse_time_window, INJECT_CHARS, MAX_HITS


_PERSONAL = re.compile(r"我的|我把|我在|我给|我之前|我上次|我曾|我最终|我选|我定|我说|还记得|上次|之前说|我买|我订")
_HISTORY = re.compile(r"进度|测试结果|执行了吗|验证过吗")
_DENY = re.compile(r"(?:不要|别|无需|禁止|不用|不许).{0,8}(?:记忆|回忆|历史|记录|查|检索)")
_SPLIT = re.compile(r"只答|只用|不确定答|没有记录只答|按顺序只答|请仅回答")
_FILLER = re.compile(r"之前|最终|上次|分别|什么|多少|哪里|在哪|怎样|通过了吗|取了|给|我的|我把|我在|我|的|了|是|和|及|与|跟|把|在|吗|呢|谁")
_GENERIC = {"测试", "进度", "结果", "验证", "执行", "完成", "通过", "失败", "名字", "价格", "时间", "位置"}


def terms(text):
    """Use bounded literal substrings. Never issue an empty or single-character lookup."""
    core = _SPLIT.split(text, 1)[0]
    parts = re.findall(r"[一-鿿]{2,}|[a-zA-Z0-9]{2,}", _FILLER.sub(" ", core))
    keys = {}
    for part in parts:
        if part.isascii():
            keys[part] = None
        else:
            for i in range(len(part) - 1):
                key = part[i:i+2]
                if key not in _GENERIC:
                    keys[key] = None
    return tuple(keys)[:16]


def intent(text):
    return not _DENY.search(text) and bool(_PERSONAL.search(text) or _HISTORY.search(text))


def tool_hint(text):
    """No stored text or model-generated arguments. The actual tool loop decides."""
    if not intent(text):
        return ""
    window, remainder = parse_time_window(text)
    keys = terms(remainder)
    if not keys:
        return ""
    # Avoid removing calendar constraints when asking the model to search.
    if window.since or window.until:
        return "请先调用 recall 工具，查询时保留用户原问题中的时间范围。缺少证据只答未知。"
    key = keys[0]
    return (f"请先调用 recall 工具查询“{key}”，再根据工具返回的历史原文回答本轮问题。"
            "需要多个对象时分别查询。注意更正和否定。证据不足只答未知。")


_REFERENCE = re.compile(r"更正[，,：: ]*(?:刚才说的|之前说的|那个|这个|那件|这件|它|他|她)")


def _unresolved_update(store, rows, until):
    """Do not guess the referent of newer corrections missed by literal matching."""
    if not rows:
        return False
    # Restrict the extra search to the evidence interval. Never inject these
    # unrelated messages. A saturated page cannot establish completeness.
    first = min((r["occurred_at"], r["id"]) for r in rows.values())
    limit = 8 * MAX_HITS + 1
    updates = store.search_messages("更正", since=first[0], until=until, limit=limit)
    return len(updates) >= limit or any(
        r["role"] == "user" and r["id"] not in rows
        and (r["occurred_at"], r["id"]) > first and _REFERENCE.search(r["text"])
        for r in updates
    )


def prefetch(text, store, *, now=None):
    """Return None for non-memory requests and an empty list for a miss."""
    if not intent(text):
        return None
    now = now or datetime.now(TZ)
    if now.utcoffset() is None:
        raise ValueError("aware cutoff required")
    window, remainder = parse_time_window(text, now=now)
    keys = terms(remainder)
    today = now.astimezone(TZ).date().isoformat()
    until = window.until if window.until and window.until < today else now
    rows = {}
    for key in keys:
        # The store applies LIMIT before role filtering. A full page can hide a
        # correction while another term still finds the original. Retry once
        # for role noise, then abstain if completeness remains undecidable.
        for limit in (MAX_HITS + 1, 8 * MAX_HITS + 1):
            page = store.search_messages(key, since=window.since, until=until, limit=limit)
            for row in page:
                if row["role"] == "user" and datetime.fromisoformat(row["occurred_at"]) <= now:
                    rows[row["id"]] = row
            if len(rows) > MAX_HITS:
                return []
            if len(page) < limit:
                break
        else:
            return []

    if _unresolved_update(store, rows, until):
        return []

    # Keep tied evidence in reverse chronology, including corrections.
    def rank(row):
        return (sum(k.casefold() in row["text"].casefold() for k in keys),
                row["occurred_at"], row["id"])
    return sorted(rows.values(), key=rank, reverse=True)


def assist(text, store, *, now=None):
    rows = prefetch(text, store, now=now)
    if rows is None:
        return None
    unknown = "本轮个人历史证据不足。只回答未知，不猜测。"
    if not rows:
        return unknown
    instruction = "\n依据原文回答，注意日期、否定与更正。证据不足只答未知，严格按用户要求的格式输出。"
    payload, count = injection_preview({"hits": rows}, max_chars=INJECT_CHARS-len(instruction))
    if not payload or count != len(rows):
        return unknown
    return payload + instruction
