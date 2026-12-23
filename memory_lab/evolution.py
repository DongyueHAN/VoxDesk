"""Offline extractive and one-hop baselines on prefiltered sessions only."""
from __future__ import annotations

import re
from dataclasses import replace

from .contracts import Session, Turn


# Conservative sentence boundaries. Never split clauses at commas or semicolons.
_BOUNDARY = re.compile(r"(?<=[。！？])(?=[^”’」』！？])|(?<=[.!?])\s+(?=[A-Z])")
_QUALIFIER = re.compile(
    r"[不未没无否勿禁止别仅限除]|但是|条件|前提|如果|才能|取消|撤回|失效|暂时|"
    r"\b(?:no|not|never|none|cannot|without|only|unless|except|if|until|but|avoid|"
    r"forbid\w*|prohibit\w*|restrict\w*|cancel\w*|invalid\w*)\b|n['’]t\b",
    re.IGNORECASE,
)
_FACT = re.compile(
    r"\d|记住|决定|改为|改用|完成|偏好|喜欢|负责|计划|已经|需要|必须|"
    r"\b(?:remember|decided|finished|completed|prefer|love|like|plan|must|need)\b",
    re.IGNORECASE,
)


def _excerpt(session: Session) -> Session:
    """Keep two salient sentences plus any utterance with a known qualifier.

    Preserve whole utterances for qualified instructions so a following
    exception or correction cannot be detached from the original statement.
    This is a lexical heuristic, not semantic validation of every paraphrase.
    """
    units = []
    for turn in session.turns:
        if _QUALIFIER.search(turn.text):
            units.append((True, turn))
        else:
            for text in _BOUNDARY.split(turn.text):
                if text.strip():
                    units.append((False, Turn(turn.role, text.strip())))
    if len(units) <= 2:
        return session

    def relevance(index):
        _, turn = units[index]
        return (bool(_FACT.search(turn.text)), turn.role == "user", index)

    best = sorted((i for i, (keep, _) in enumerate(units) if not keep),
                  key=relevance, reverse=True)[:2]
    turns = tuple(turn for i, (keep, turn) in enumerate(units) if keep or i in best)
    return replace(session, turns=turns)


def extract(history: tuple[Session, ...]) -> tuple[Session, ...]:
    """Preserve source order, roles, session IDs and metadata. Generate no prose."""
    return tuple(_excerpt(session) for session in history)


_WIKI = re.compile(r"\[\[([^\[\]\n]+)\]\]")
_MARKED = re.compile(r"[@#]([\w-]+)")
# Conservative English identifiers: initialisms, mixed case and digit-bearing
# product names. Avoid linking every sentence beginning with 'This' or 'The'.
_NAME = re.compile(r"(?<![a-zA-Z0-9])(?=[A-Z][a-zA-Z0-9]*[A-Z0-9])[A-Z][a-zA-Z0-9]+")


def expand(history: tuple[Session, ...], seeds: tuple[str, ...], k: int) -> tuple[str, ...]:
    """Interleave an original seed with its best one-hop neighbor, then fill.

    Link priority: explicit [[session-id]] in either direction, shared non-empty
    key, then shared entity count. Unrecognized wiki targets are entity names.
    Ties use input history order. Expanded neighbors never become new seeds.
    """
    if k <= 0 or not seeds:
        return ()
    by_id = {session.id: session for session in history}
    roots = tuple(dict.fromkeys(s for s in seeds if s in by_id))[:k]
    if not roots or k == 1:
        return roots

    links, entities = {}, {}
    for session in history:
        text = session.text
        wiki = {name.strip() for name in _WIKI.findall(text) if name.strip()}
        links[session.id] = {name for name in wiki if name in by_id}
        plain = _WIKI.sub("", text)
        names = (wiki - links[session.id]).union(_MARKED.findall(plain), _NAME.findall(plain))
        entities[session.id] = {name.casefold() for name in names}

    selected, extras = {}, {}
    for root in roots:
        selected[root] = None
        if len(selected) >= k:
            break
        neighbors = []
        for sid, session in by_id.items():
            if sid in selected:
                continue
            direct = sid in links[root] or root in links[sid]
            keyed = bool(session.key) and session.key == by_id[root].key
            shared = len(entities[sid] & entities[root])
            if direct or keyed or shared:
                neighbors.append(((direct, keyed, shared), sid))
        neighbors.sort(key=lambda pair: pair[0], reverse=True)
        if neighbors:
            selected[neighbors[0][1]] = None
            for _, sid in neighbors[1:k]:
                extras[sid] = None
        if len(selected) >= k:
            break
    return tuple(selected | extras)[:k]
