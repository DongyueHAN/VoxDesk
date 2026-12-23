"""D5 controls for literal, authorized candidates in rerank order."""
from dataclasses import dataclass
from functools import partial
import re
from typing import NamedTuple

from .contracts import Excerpt
from .retrieval import _tokens


class ParentExcerpt(NamedTuple):
    """Ranked child ID, but text and offsets refer to its authorized parent."""
    sid: str
    text: str
    start: int
    end: int


@dataclass(frozen=True)
class Delivery:
    excerpts: tuple[Excerpt | ParentExcerpt, ...]
    report: dict

    def __iter__(self):
        return iter(self.excerpts)


# Conservative extractive baseline, not a semantic contradiction detector.
_QUALIFIER = re.compile(
    r"更正|纠正|改为|改成|取消|作废|撤回|其实|不|没|未|否|别|禁止|失败|"
    r"\b(?:no|never|not|without|instead|correction|cancelled|failed)\b|n't\b", re.I)


def _compress(row, terms):
    """Keep whole turns from first to last anchor, including qualified statements."""
    starts, ends, pos = [], [], 0
    for turn in row.turns:
        end = pos + len(turn.text)
        if terms.intersection(_tokens(turn.text, True)) or _QUALIFIER.search(turn.text):
            starts.append(pos)
            ends.append(end)
        pos = end + 1
    if not starts:
        return 0, len(row.text)
    return starts[0], ends[-1]


def _deliver(rows, ranking, request, *, mode):
    remaining = request.limits.context_budget
    terms = set(ranking.details.get("terms") or _tokens(request.text, True))
    selected, skipped, issues = [], {}, {}
    seen, slots, coverage = {}, {}, {}
    for row in rows:
        parent = getattr(row, "parent", row)
        if parent.key:
            slot = (parent.scope, parent.persona, parent.key)
            previous = slots.setdefault(slot, parent)
            if previous.text != parent.text:
                issues[row.id] = "conflict"

        source = parent if mode == "expand" else row
        text = source.text
        if mode in ("dedup", "expand"):
            # Equal strings in another namespace, version or state slot may
            # have independent meaning. Expansion collapses only sibling hits.
            key = parent.id if mode == "expand" else (
                parent.scope, parent.persona, parent.key, parent.source, parent.origin,
                parent.turns, row.turns)
            if key in seen:
                skipped[row.id] = seen[key]
                continue
            seen[key] = row.id

        start, end = _compress(row, terms) if mode == "compress" else (0, len(text))
        if not text[start:end].strip():
            issues[row.id] = "empty"
            continue
        if end - start > remaining:
            # A clipped prefix could turn a correction back into the old value.
            issues[row.id] = "budget"
            continue
        excerpt = ParentExcerpt if mode == "expand" else Excerpt
        selected.append(excerpt(row.id, text[start:end], start, end))
        remaining -= end - start
        if source is not parent:
            coverage.setdefault(parent.id, (parent, []))[1].append(
                (row.chunk.start + start, row.chunk.start + end))

    # A ranked child can be literal yet omit its sibling's correction.
    # Audit only the authorized parent. Do not add unranked text to this arm.
    for parent, intervals in coverage.values():
        pos = 0
        for turn in parent.turns:
            end = pos + len(turn.text)
            if _QUALIFIER.search(turn.text) and not any(
                    a <= pos and end <= b for a, b in intervals):
                issues.setdefault(parent.id, "missing_qualifier")
                break
            pos = end + 1

    return Delivery(tuple(selected), dict(
        status="insufficient" if issues or not selected else "delivered",
        issues=issues, duplicates=skipped, coordinates="parent" if mode == "expand" else "candidate",
    ))


def install(registry):
    for mode in ("passthrough", "dedup", "expand", "compress"):
        registry.register("D5", mode, partial(_deliver, mode=mode),
                          requires={"A3": ("raw",), "B2": ("session", "turn", "window", "structure")})
