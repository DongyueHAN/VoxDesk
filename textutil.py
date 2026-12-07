"""共享小工具：日志/展示用的短文本与 +08:00 时间戳。

`classifier` / `promote` / `skills` / `goldenset` 都需要「压缩空白 + 截断」和
「+08:00 秒级 ISO8601」；原先各有一份 `_short` / `_now_iso`（实现细节略异，容易
漂移）。集中到这里，各模块 import 一次即可——**不含业务语义**，只是格式化。

- `squeeze(text, limit, ellipsis=False)`：空白压成单行后截断；`ellipsis=True` 时
  超长末尾用 `…`（版本摘要 / 技能说明的展示口径），`False` 时硬截断（日志口径）。
- `now_iso()`：+08:00 秒级 ISO8601（版本/证据时间；不进任何编译文本）。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

TZ = timezone(timedelta(hours=8))
"""仓内统一的展示时区（Asia/Shanghai；只用于本地记录/证据，不是业务时钟）。"""


def squeeze(text: object, limit: int, *, ellipsis: bool = False) -> str:
    """空白压缩成单行后截断到 ≤limit 字；`ellipsis=True` 时超长加 `…`。"""
    collapsed = " ".join(str(text or "").split())
    if len(collapsed) <= limit:
        return collapsed
    if ellipsis:
        return collapsed[: limit - 1] + "…"
    return collapsed[:limit]


def now_iso() -> str:
    """+08:00 的秒级 ISO8601（版本/证据时间；不进编译文本）。"""
    return datetime.now(TZ).replace(microsecond=0).isoformat(timespec="seconds")
