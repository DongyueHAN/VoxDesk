"""B2 partitions authorized projections before indexing, in character coordinates."""
from dataclasses import dataclass, fields

from .contracts import Session, Turn
from .provenance import Chunk, make_chunk, partition_id


@dataclass(frozen=True, kw_only=True)
class ChunkRow(Session):
    parent: Session
    chunk: Chunk


@dataclass(frozen=True)
class Partitions:
    bounds: dict[str, tuple[tuple[int, int], ...]]


def windows(row, *, size=256, overlap=64):
    if not 0 <= overlap < size:
        raise ValueError("require 0 <= overlap < window size")
    length = len(row.text)
    for start in range(0, length, size - overlap):
        end = min(start + size, length)
        yield start, end
        if end == length:
            break


_HEADINGS = tuple("#" * i + " " for i in range(1, 7))


def records(row, *, structure=False):
    """One turn per unit, or group descendants with their contiguous root.

    Documents without an explicit parent edge split at paragraph records.
    Markdown headings inside a record start new sections.
    """
    offset = 0
    start = None
    roots = {}
    previous = None
    for index, turn in enumerate(row.turns):
        root = roots.get(turn.parent_id, index)
        if turn.record_id:
            roots[turn.record_id] = root
        if turn.text:
            if start is None:
                start = offset
            elif not structure or root != previous:
                yield start, offset - 1
                start = offset
            previous = root
            if structure and row.source == "document":
                line_start = offset
                for line in turn.text.splitlines(keepends=True):
                    if line_start > start and line.startswith(_HEADINGS):
                        yield start, line_start
                        start = line_start
                    line_start += len(line)
        offset += len(turn.text) + 1
    if start is not None:
        yield start, offset - 1


def partition(rows, *, split):
    return Partitions({s.id: tuple(split(s)) for s in rows})


def materialize(original, rows, partitions):
    """Derive metadata and text from the authorized input, never from a plugin."""
    if partitions.bounds.keys() != {s.id for s in rows}:
        raise ValueError("B2 changed visibility")
    units = []
    for parent in rows:
        root = make_chunk(original[parent.id], parent)
        body = parent.text
        bounds = partitions.bounds[parent.id]
        ids = [partition_id(root, start, end) for start, end in bounds]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate B2 chunk")
        metadata = {f.name: getattr(parent, f.name) for f in fields(Session)
                    if f.name not in ("id", "turns")}
        for i, (start, end) in enumerate(bounds):
            if type(start) is not int or type(end) is not int or not 0 <= start < end <= len(body):
                raise ValueError("invalid B2 chunk bounds")
            chunk = Chunk(ids[i], root.source, start, end, parent.id,
                          ids[i - 1] if i else None, ids[i + 1] if i + 1 < len(ids) else None)
            units.append(ChunkRow(chunk.id, turns=(Turn("chunk", body[start:end]),),
                                  parent=parent, chunk=chunk, **metadata))
    return tuple(units)
