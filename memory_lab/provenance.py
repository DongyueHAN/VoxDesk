"""Versioned sources and verifiable, record-local character offsets for the lab.

Only the caller can authorize access. Never resolve against an unfiltered store.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from hashlib import sha256
import json
from typing import TYPE_CHECKING, Iterable

if TYPE_CHECKING:
    from .contracts import Session, Turn


def _digest(*parts):
    return sha256(json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def _required(*values):
    if not all(isinstance(v, str) and v.strip() for v in values):
        raise ValueError("nonempty identity required")


@dataclass(frozen=True)
class Source:
    id: str
    kind: str
    version: str

    def __post_init__(self):
        _required(self.id, self.kind, self.version)


@dataclass(frozen=True)
class Record:
    id: str
    kind: str
    text: str
    parent_id: str | None = None
    locator: str = ""

    def __post_init__(self):
        _required(self.id, self.kind)
        if self.parent_id is not None:
            _required(self.parent_id)
        if not isinstance(self.text, str) or not isinstance(self.locator, str):
            raise ValueError("text and locator must be strings")


@dataclass(frozen=True)
class Chunk:
    id: str
    source: Source
    start: int
    end: int
    parent_sid: str = ""
    previous_id: str | None = None
    next_id: str | None = None


def partition_id(root: Chunk, start: int, end: int):
    return _digest(root.id, start, end)


@dataclass(frozen=True)
class Evidence:
    chunk_id: str
    source: Source
    record_id: str
    record_kind: str
    parent_id: str | None
    locator: str
    start: int
    end: int
    projected_start: int
    projected_end: int
    checksum: str


def make_session(source: Source, records: Iterable[Record], at: datetime, **policy) -> Session:
    """One version per row. Input order is source order, parents precede children."""
    from .contracts import Session, Turn

    if source.kind not in ("session", "dialogue", "coding_session", "document"):
        raise ValueError("unsupported source kind")
    if set(policy) - {"persona", "scope", "key", "expires", "pinned", "allowed"}:
        raise ValueError("source identity cannot be overridden")
    seen = {}
    turns = []
    for r in records:
        if r.id in seen or (r.parent_id is not None and r.parent_id not in seen):
            raise ValueError("duplicate ID or missing earlier parent")
        parent = seen.get(r.parent_id)
        if r.kind == "tool_call" and parent not in ("message", "assistant"):
            raise ValueError("tool call requires an earlier message")
        if r.kind == "tool_result" and parent != "tool_call":
            raise ValueError("tool result requires an earlier call")
        seen[r.id] = r.kind
        turns.append(Turn(r.kind, r.text, record_id=r.id, parent_id=r.parent_id, locator=r.locator))
    if not turns:
        raise ValueError("empty source")
    sid = "source-" + _digest(source.kind, source.id, source.version)
    return Session(sid, at, tuple(turns), origin=source, **policy,
                   source="document" if source.kind == "document" else "dialogue")


def _content(row: Session):
    return [(t.role, t.text, t.record_id, t.parent_id, t.locator) for t in row.turns]


def _snapshot(row: Session):
    # Reusing the same record text in a different namespace must not rebind a citation.
    return _digest(row.id, row.scope, row.persona, row.key, row.at.isoformat(),
                   row.expires.isoformat() if row.expires else None, _content(row))


def source_of(row: Session):
    return row.origin or Source(row.id, row.source, _digest(_content(row)))


def make_chunk(original: Session, projected: Session) -> Chunk:
    if replace(projected, turns=original.turns) != original:
        raise ValueError("projection changed source")
    source = source_of(original)
    key = _digest(source.kind, source.id, source.version, _snapshot(original),
                  _content(projected))
    return Chunk(key, source, 0, len(projected.text), original.id)


def _record_id(index: int, turn: Turn):
    return turn.record_id or f"turn:{index}"


def _match(original: Session, turn: Turn):
    """A derived turn must be uniquely locatable, including overlapping matches."""
    if turn.role in ("summary", "fact"):
        return None
    match = None
    for i, candidate in enumerate(original.turns):
        if turn.role != candidate.role or (turn.record_id and turn.record_id != candidate.record_id):
            continue
        offset = candidate.text.find(turn.text)
        if offset >= 0:
            if match is not None or candidate.text.find(turn.text, offset + 1) >= 0:
                return None
            match = (i, offset)
    return match


def _checksum(snapshot: str, ev: Evidence):
    return _digest(snapshot, ev.source.id, ev.source.kind, ev.source.version, ev.chunk_id, ev.record_id,
                   ev.start, ev.end, ev.projected_start, ev.projected_end)


def locate(original: Session, projected: Session, chunk: Chunk, start: int, end: int
           ) -> tuple[Evidence, ...]:
    """Map [start,end) to zero or more literal spans, excluding synthetic join spaces."""
    root = make_chunk(original, projected)
    if chunk != root and not (
            chunk.source == root.source and chunk.parent_sid == original.id
            and 0 <= chunk.start < chunk.end <= root.end
            and chunk.id == partition_id(root, chunk.start, chunk.end)):
        raise ValueError("stale chunk")
    if type(start) is not int or type(end) is not int or not chunk.start <= start < end <= chunk.end:
        raise ValueError("invalid excerpt bounds")
    direct = original.turns == projected.turns
    snapshot = _snapshot(original)
    spans = []
    pos = 0
    for i, turn in enumerate(projected.turns):
        a, b = max(start, pos), min(end, pos + len(turn.text))
        if a < b:
            match = (i, 0) if direct else _match(original, turn)
            if match is not None:
                index, offset = match
                record = original.turns[index]
                ev = Evidence(chunk.id, chunk.source, _record_id(index, record), record.role,
                              record.parent_id, record.locator, offset + a - pos, offset + b - pos,
                              a, b, "")
                spans.append(replace(ev, checksum=_checksum(snapshot, ev)))
        pos += len(turn.text) + 1
        if pos >= end:
            break
    return tuple(spans)


def resolve(original: Session, evidence: Evidence) -> str:
    """Verify an address against the caller's currently authorized source snapshot."""
    if not original.allowed or evidence.source != source_of(original):
        raise ValueError("wrong or unavailable source version")
    matches = [turn for i, turn in enumerate(original.turns)
               if _record_id(i, turn) == evidence.record_id]
    if len(matches) != 1:
        raise ValueError("missing or ambiguous record")
    turn = matches[0]
    if ((turn.role, turn.parent_id, turn.locator) !=
            (evidence.record_kind, evidence.parent_id, evidence.locator)
            or not 0 <= evidence.start < evidence.end <= len(turn.text)
            or evidence.checksum != _checksum(_snapshot(original), evidence)):
        raise ValueError("stale evidence")
    return turn.text[evidence.start:evidence.end]
