"""usage 归一化：各厂商原始 usage → 统一 tokens 形状（C2；spec：docs/spec/llm-providers.md）。

归一化结果只含**厂商真正给出的**字段（不补零、不猜）：

    prompt_tokens       输入 tokens（OpenAI 兼容族 `prompt_tokens`；Anthropic `input_tokens`）
    completion_tokens   输出 tokens（OpenAI 兼容族 `completion_tokens`；Anthropic `output_tokens`）
    total_tokens        合计（仅响应里带 `total_tokens` 的厂商产出；Anthropic 不返回，不产生）
    cache_hit_tokens    缓存命中（路径来自 `Template.cache_hit_field`；缺失/坏值不产出）

字段缺失的键**不产出**；`raw` 为 None / 空 dict / 非 dict → None；所有字段都不可用
→ 也返回 None（下游「无 usage → 不显示」）。显示侧只认归一化字段，不认厂商
（docs/design/user-signals.md「额度显示」）。

值只接受**非负整数**：bool 不算数字（`True` 不是 1）；整数值的 float 归一成 int
（`8.0` → `8`；JSON 数字在部分网关会解成 float）；负值 / 小数 / 字符串 / NaN /
Inf 一律视为坏值，该键不产出且**不抛异常**（坏厂商响应不拖垮对话）。缓存命中 0
是有效值（字段存在就是信号，显示侧按键是否存在显隐）。

缓存字段路径约定：`Template.cache_hit_field` 与 spec 表一致，是**完整响应路径**
（带 `usage.` 前缀，如 `usage.prompt_tokens_details.cached_tokens`），而本函数的
`raw` 是响应里的 usage 子对象（transport 的 `data.get("usage")`）；解析时剥掉
首段 `usage`，也兼容把完整响应传进来的防御性用法。

边界：transport（`llm.OpenAIChat` / `llm_claude.ClaudeChat`）继续原样返回原始
usage（C1 假 HTTP 测试面不动）；归一化只在 `providers.DeepSeekLLM.complete` 的
出口用 `dataclasses.replace` 做一次，`Reply` 仍 frozen。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:  # 仅类型引用：本模块保持纯 stdlib，不拉起模板/客户端
    from llm_templates import Template

_TOKEN_SOURCES: dict[str, tuple[str, ...]] = {
    "prompt_tokens": ("prompt_tokens",),
    "completion_tokens": ("completion_tokens",),
    "total_tokens": ("total_tokens",),
}
"""OpenAI 兼容族 / 默认来源字段（本族名优先；坏值不回退到别名）。"""

_CLAUDE_TOKEN_SOURCES: dict[str, tuple[str, ...]] = {
    "prompt_tokens": ("input_tokens", "prompt_tokens"),
    "completion_tokens": ("output_tokens", "completion_tokens"),
    "total_tokens": ("total_tokens",),
}
"""Anthropic：`input_tokens`/`output_tokens` 映射到统一键；合计厂商不返，不补。"""


def _as_non_negative_int(value: object) -> int | None:
    """值 → 非负 int；坏值返回 None（bool 不算数字，小数不猜）。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, float) and value.is_integer() and value >= 0:
        return int(value)
    return None


def _walk(raw: dict, path: str) -> object | None:
    """按点分路径取值；中间段不是 dict 时返回 None（未知路径容错，不抛）。"""
    current: object = raw
    for part in path.split("."):
        if not part:
            continue
        if not isinstance(current, dict):
            return None
        current = current.get(part)
    return current


def _cache_hit_raw(raw: dict, cache_field: str) -> object | None:
    """解析模板登记的缓存命中原始路径（完整响应路径或 usage 子对象路径均可）。"""
    field = str(cache_field or "").strip()
    if not field:
        return None
    value = _walk(raw, field)
    if value is not None:
        return value
    if field.startswith("usage."):
        return _walk(raw, field[len("usage.") :])
    return None


def normalize_usage(
    raw: dict | None,
    template: Template | None = None,
) -> dict | None:
    """原始 usage → `{prompt_tokens, completion_tokens, total_tokens, cache_hit_tokens?}`。

    只产出存在的键（缺失/坏值不产出、不补零、不猜）；无 usage 或全部不可用返回
    None。`template` 提供缓存字段路径（`Template.cache_hit_field`，按协议族映射
    Anthropic 的 input/output 字段名）；`template=None` 时只归一化 tokens 三键。
    """
    if not isinstance(raw, dict) or not raw:
        return None

    family = getattr(template, "family", "") or ""
    sources = _CLAUDE_TOKEN_SOURCES if family == "claude" else _TOKEN_SOURCES

    normalized: dict = {}
    for key, field_names in sources.items():
        for field_name in field_names:
            if field_name not in raw:
                continue
            value = _as_non_negative_int(raw.get(field_name))
            if value is not None:
                normalized[key] = value
            break  # 本族字段存在但坏值：不猜别名
    cache_field = getattr(template, "cache_hit_field", "") or ""
    cache_hit = _as_non_negative_int(_cache_hit_raw(raw, cache_field))
    if cache_hit is not None:
        normalized["cache_hit_tokens"] = cache_hit
    return normalized or None
