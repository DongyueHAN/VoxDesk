"""Contiguous windows in the original projection. No evaluator annotations."""
from collections import Counter
import re

from .retrieval import _tokens

_COMMON = frozenset("what which when where why how was were is are have has had do did does "
                    "my me the and that this to in for of on it a an i".split())


def _anchor(row, query):
    """Favor distinctive query terms, then a compact matching turn."""
    terms = set(query) - _COMMON or set(query)
    matches = [terms.intersection(_tokens(t.text, True)) for t in row.turns]
    frequencies = Counter(word for group in matches for word in group)
    if not frequencies:
        return 0, 0, 0

    def relevance(i):
        score = sum(1 / frequencies[w] for w in sorted(matches[i]))
        return score, -len(row.turns[i].text)

    best = max(range(len(matches)), key=relevance)
    turn = row.turns[best].text
    offset = sum(len(t.text) + 1 for t in row.turns[:best])
    word = min(matches[best], key=lambda w: (frequencies[w], -len(w), w))
    found = re.search(re.escape(word), turn, re.IGNORECASE)
    return offset, len(turn), offset + (found.start() if found else 0)


def load_windows(rows, ids, budget, mode, terms):
    """Reserve space across sessions before redistributing unused capacity."""
    texts = [rows[sid].text for sid in ids]
    anchors = [_anchor(rows[sid], terms) for sid in ids]
    share = budget // max(1, len(ids))
    if mode.endswith("weighted"):
        # Rank discount and a capped bonus for long matching turns. Allocation
        # is independent of where we cut, so both placement arms get the same quotas.
        weights = [(1 + min(1, length / max(1, share))) / (i + 1)
                   for i, (_, length, _) in enumerate(anchors)]
        quotas = [int(budget * weight / sum(weights)) for weight in weights]
    else:
        quotas = [share] * len(ids)
    reserved = sum(min(len(body), quota) for body, quota in zip(texts, quotas))
    spans, context = [], []
    for sid, body, quota, anchor in zip(ids, texts, quotas, anchors):
        reserved -= min(len(body), quota)
        size = min(len(body), budget - reserved)
        if not size:
            continue
        start = 0
        if mode.startswith("window"):
            offset, length, hit = anchor
            # Keep a complete turn when possible and spend spare room on neighbors.
            desired = offset - (size - length) // 2 if length <= size else hit - size // 3
            start = max(0, min(len(body) - size, desired))
        context.append((sid, body[start:start + size]))
        spans.append((sid, start, start + size))
        budget -= size
    return tuple(context), spans
