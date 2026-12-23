"""Session strategies for the composable lab. Access limits also apply in the engine."""
from dataclasses import replace
from functools import partial

from . import chunking
from .contracts import Session, Turn
from .evolution import extract
from .storage import MemoryStore, SQLiteStore


def _dialogue(session: Session):
    return session if session.source == "dialogue" else None


def _user(session: Session):
    turns = tuple(t for t in session.turns if t.role == "user")
    return replace(session, turns=turns) if _dialogue(session) and turns else None


def _structured(rows):
    return tuple(replace(s, turns=(Turn("fact", s.key), *s.turns)) if s.key else s
                 for s in rows)


def _summary(rows, *, summarize):
    return tuple(replace(s, turns=(Turn("summary", summarize(s)),)) for s in rows)


def _scoped(rows, request):
    return tuple(s for s in rows if not s.scope or s.scope == request.scope)


def _split(rows, request):
    return tuple(s for s in rows if not s.persona or s.persona == request.persona)


def _expiry(rows, request):
    cutoff = request.as_of or request.now
    return tuple(s for s in rows if s.expires is None or s.expires > cutoff)


def _latest(rows, request, *, prefer_pinned=False):
    """Resolve keyed conflicts before expiry so stale predecessors cannot return."""
    winners = {}
    for s in sorted(rows, key=lambda row: row.at):
        if not s.key:
            continue
        slot = (s.scope, s.persona, s.key)
        previous = winners.get(slot)
        if prefer_pinned and previous and previous.pinned and not s.pinned:
            continue
        winners[slot] = s
    keep = {s.id for s in winners.values()}
    return tuple(s for s in rows if not s.key or s.id in keep)


def _exact(rows, request):
    # Never collapse independent facts that happen to have identical text.
    latest = {}
    for s in sorted(rows, key=lambda row: row.at):
        latest[s.scope, s.persona, s.key, s.source, s.turns] = s.id
    keep = set(latest.values())
    return tuple(s for s in rows if s.id in keep)


def install(registry):
    add = registry.register
    add("A1", "dialogue", _dialogue)
    add("A1", "documents", lambda s: s if s.source in ("dialogue", "document") else None)
    add("A1", "user", _user)
    add("A2", "all", lambda s: True)
    add("A2", "explicit", lambda s: s.pinned)
    add("A3", "raw", lambda rows: rows)
    add("A3", "extract", extract)
    add("A3", "structured", _structured)
    add("A4", "pool", lambda rows: rows)
    add("B1", "memory", lambda *, path: MemoryStore(), providers=("path",))
    add("B1", "sqlite", SQLiteStore, providers=("path",))
    add("B2", "session", lambda rows: rows)
    for name, split in (("turn", chunking.records), ("window", chunking.windows),
                        ("structure", partial(chunking.records, structure=True))):
        add("B2", name, partial(chunking.partition, split=split))
    add("B2", "summary_tree", _summary, providers=("summarize",))
    add("E2", "shared", lambda rows, request: tuple(s for s in rows if not s.persona))
    add("E2", "split", _split)
    add("C3", "scoped", _scoped)
    add("C3", "project", lambda rows, request: tuple(s for s in rows if s.scope == request.scope))
    add("C2", "coexist", lambda rows, request: rows)
    add("C2", "latest", _latest)
    add("C2", "evidence", partial(_latest, prefer_pinned=True))
    add("C1", "expiry", _expiry)
    add("C4", "none", lambda rows, request: rows)
    add("C4", "exact", _exact)
