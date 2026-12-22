"""Session rankings for the offline experiments. The engine supplies permitted history.

Resolve time expressions against the replay clock, never the machine clock. Keep
all supplied history unless the query itself specifies a window. Newer dates
break ties, then later input positions. Every invocation owns its own indexes.
"""
from __future__ import annotations

import math
import re
import sqlite3
from contextlib import closing
from time import perf_counter_ns

from events import EventStore, TZ
from recall import parse_time_window, recall

from .contracts import Embed, Ranking, Request, Session


_WORD = re.compile(r"[a-z0-9]+")
_MIXED = re.compile(r"[a-z0-9]+|[\u3400-\u4dbf\u4e00-\u9fff]+")
_RRF_CONSTANT = 60


def _tokens(text: str, mixed: bool):
    """Keep English words intact. Adjacent Han characters form overlapping pairs."""
    for part in (_MIXED if mixed else _WORD).findall(text.lower()):
        if part.isascii() or len(part) == 1:
            yield part
        else:
            for i in range(len(part) - 1):
                yield part[i:i + 2]


def _legacy(history: tuple[Session, ...], request: Request) -> Ranking:
    # Preserve the production per-message hit and character limits. Only then
    # collapse messages to sessions. This measures no LLM/tool decision.
    with EventStore(":memory:") as store:
        for session in history:
            for turn in session.turns:
                store.append_message(session.id, dict(
                    role=turn.role, text=turn.text, created_at=session.at.isoformat()
                ))
        start = perf_counter_ns()
        result = recall(request.text, store=store, now=request.now)
        elapsed = (perf_counter_ns() - start) / 1_000_000
    details = {key: result[key] for key in ("keyword", "since", "until", "truncated")}
    details["ms"] = elapsed
    ids = dict.fromkeys(hit["conversation_id"] for hit in result["hits"])
    return Ranking(tuple(ids)[:request.k], details)


def _lexical(sessions: list[Session], terms: list[str], mixed: bool, by_score: bool) -> list[str]:
    return list(_lexical_scores(sessions, terms, mixed, by_score))


def _lexical_scores(sessions: list[Session], terms: list[str], mixed: bool,
                    by_score: bool = True) -> dict[str, float | None]:
    """In rank order, preserve SQLite's native BM25 scores (lower is better)."""
    if not terms:
        return {}
    # Only tokens, never the raw user string, enter the FTS query language.
    expr = " OR ".join(f'"{term}"' for term in terms)
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE VIRTUAL TABLE docs USING fts5(sid UNINDEXED, body)")
        db.executemany("INSERT INTO docs VALUES (?, ?)", (
            (s.id, " ".join(_tokens(s.text, True)) if mixed else s.text)
            for s in sessions
        ))
        # Insertion order is newest first. FTS5 BM25 puts better matches first
        # when sorted ascending. Both controls use identical OR candidates.
        order = "bm25(docs), rowid" if by_score else "rowid"
        metric = "bm25(docs)" if by_score else "NULL"
        return dict(db.execute(f"SELECT sid, {metric} FROM docs WHERE docs MATCH ? ORDER BY {order}",
                               (expr,)))


def _dense(sessions: list[Session], query: str, embed: Embed) -> list[str]:
    return list(_dense_scores(sessions, query, embed))


def _dense_scores(sessions: list[Session], query: str, embed: Embed) -> dict[str, float]:
    if not query or not sessions:
        return {}
    vectors = embed([query] + [s.text for s in sessions])
    if len(vectors) != len(sessions) + 1:
        raise ValueError("embed must return one vector per input")
    size = len(vectors[0])
    if not size or any(len(v) != size or not all(map(math.isfinite, v)) for v in vectors):
        raise ValueError("expected finite vectors with the same positive dimension")
    norm = math.hypot(*vectors[0])
    if not norm:
        return {}
    unit = [x / norm for x in vectors[0]]
    scores = []
    for session, vector in zip(sessions, vectors[1:], strict=True):
        length = math.hypot(*vector)
        if length:  # Cosine similarity is undefined for zero vectors.
            cosine = math.fsum(a * (b / length) for a, b in zip(unit, vector))
            scores.append((session.id, cosine))
    return dict(sorted(scores, key=lambda item: item[1], reverse=True))


def _fuse(sessions: list[Session], lexical: list[str], dense: list[str]) -> list[str]:
    return list(_rrf_scores(sessions, lexical, dense))


def _rrf_scores(sessions: list[Session], lexical: list[str], dense: list[str]) -> dict[str, float]:
    # Fuse all ranked candidates before applying k, so a common runner-up
    # can outrank an item that appeared only once.
    scores = {}
    for ids in (lexical, dense):
        for position, sid in enumerate(ids, start=1):
            scores[sid] = scores.get(sid, 0.0) + 1 / (_RRF_CONSTANT + position)
    ids = sorted((s.id for s in sessions if s.id in scores), key=scores.get, reverse=True)
    return {sid: scores[sid] for sid in ids}


def rank(history: tuple[Session, ...], request: Request, strategies: dict[str, str],
         *, embed: Embed | None = None) -> Ranking:
    """Rank authorized sessions without reading labels or any persistent database."""
    method = strategies["D3"]
    if method == "legacy":
        return _legacy(history, request)

    # Stable sort ascending, then reverse to prefer the later input on ties.
    sessions = sorted(history, key=lambda s: s.at)[::-1]
    query = request.text.strip()
    since = until = None
    if strategies["D2"] == "time":
        window, query = parse_time_window(query, now=request.now)
        since, until = window.since, window.until
        if since and until:
            sessions = [s for s in sessions if since <= s.at.astimezone(TZ).date().isoformat() <= until]

    details = dict(keyword=query, since=since, until=until)
    if method not in ("recent", "boolean", "dense", "hybrid"):
        raise ValueError(f"unsupported retrieval method: {method}")
    if method in ("dense", "hybrid") and embed is None:
        raise ValueError("dense retrieval requires an injected embed function")

    if method == "recent" or (since and not _MIXED.search(query.lower())):
        ids = [s.id for s in sessions]
    elif method == "dense":
        ids = _dense(sessions, query, embed)
    else:
        mixed = strategies["B3"] in ("ngram", "mixed")
        terms = list(dict.fromkeys(_tokens(query, mixed)))
        details["terms"] = terms
        ids = _lexical(sessions, terms, mixed, strategies["D4"] != "recent")
        if method == "hybrid":
            details["rrf_constant"] = _RRF_CONSTANT
            ids = _fuse(sessions, ids, _dense(sessions, query, embed))
    return Ranking(tuple(dict.fromkeys(ids))[:request.k], details)
