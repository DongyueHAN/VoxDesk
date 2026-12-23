"""Offline host decisions for registered tool strategies. No host or LLM is called here."""
from __future__ import annotations

import json
from pathlib import Path
import re

from .contracts import Request

from .matrix import PLANS

_EXPERIMENTS = {p.id for p in PLANS.values()
                if p.strategies["D1"] in ("tool", "skill", "hybrid")}
_REQUIRED = {"experiment", "case_id", "query"}


def _unique_fields(pairs):
    fields = {}
    for key, value in pairs:
        if key in fields:
            raise ValueError("duplicate field")
        fields[key] = value
    return fields


def _nonblank(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def load_replay(path: Path) -> dict[tuple[str, str], str | None]:
    """Read one host decision per (experiment, case_id).

    A nonblank query requests retrieval. JSON null is an explicit skip. A
    missing key is an unobserved decision and must not be counted as a skip.
    Optional usage counters are self-reported and excluded from the decisions.
    An allowlist keeps evaluator-only fields out of replay inputs. The recorder
    is responsible for producing queries without access to answer keys.
    """
    decisions = {}
    with path.open(encoding="utf-8-sig") as stream:
        for line_no, line in enumerate(stream, 1):
            if not line.strip():
                continue
            try:
                row = json.loads(line, object_pairs_hook=_unique_fields)
                if (not isinstance(row, dict) or set(row) - _REQUIRED - {"usage"}
                        or not _REQUIRED <= row.keys()):
                    raise ValueError("expected experiment, case_id, query and optional usage")
                experiment, case_id, query = row["experiment"], row["case_id"], row["query"]
                if not _nonblank(experiment) or experiment not in _EXPERIMENTS:
                    raise ValueError("expected a registered host experiment")
                if not _nonblank(case_id) or case_id != case_id.strip():
                    raise ValueError("invalid case_id")
                if query is not None and not _nonblank(query):
                    raise ValueError("query must be nonblank text or null")
                usage = row.get("usage", {})
                if not isinstance(usage, dict) or any(
                    not name.endswith("_tokens") or type(value) is not int or value < 0
                    for name, value in usage.items()
                ):
                    raise ValueError("usage requires nonnegative integer *_tokens counters")
                key = (experiment, case_id)
                if key in decisions:
                    raise ValueError("duplicate experiment and case_id")
                decisions[key] = query
            except ValueError as exc:
                raise ValueError(f"replay line {line_no}: {exc}") from exc
    if not decisions:
        raise ValueError("empty replay")
    return decisions


_EXPLICIT = re.compile(r"记得|回忆|上次|上周|之前|过去|昨天|remember|last (?:week|time)", re.I)
_PERSONAL = re.compile(r"我的|我家|偏好|进度|习惯|项目|\bmy\b", re.I)
_INDIRECT = re.compile(r"接着|继续|照旧|推荐|帮我点|按惯例|\bcontinue\b", re.I)
_PREAMBLE = re.compile(r"^(?:请|能不能|帮我|回忆一下|你还记得|还记得|[，、 ])+")


def scripted(request: Request, skill: str) -> str | None:
    """Deterministic non-LLM smoke double. Its scores do not measure a real host.

    Tool alone recognizes explicit references. A skill index adds personal
    keywords. Full instructions enable indirect requests and strip some fillers.
    This intentionally exercises both tool branches without any case metadata.
    """
    text = request.text.strip()
    full = "仅在当前上下文不足时查询" in skill
    if not (_EXPLICIT.search(text) or (skill.strip() and _PERSONAL.search(text))
            or (full and _INDIRECT.search(text))):
        return None
    if full:
        return _PREAMBLE.sub("", text).strip(" ？?") or text
    return text
