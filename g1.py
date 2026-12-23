"""Host-bound CQRS commands. Only a trusted host constructs Host and owns EventStore."""
from dataclasses import dataclass, field
from datetime import datetime
import json
import os
from pathlib import Path
from types import MappingProxyType
from collections.abc import Mapping

from events import EventStore, TZ, _occurred
import g1_assets
import g1_facts
import g1_tasks


@dataclass(frozen=True)
class Host:
    principal: str
    scope: str
    character_id: str
    executor: bool = False
    roots: Mapping[str, Path] = field(default_factory=dict)
    personas: frozenset[str] = frozenset()

    def __post_init__(self):
        for item in (self.principal, self.scope, self.character_id):
            _identifier(item)
        if type(self.executor) is not bool:
            raise TypeError("executor must be boolean")
        if not isinstance(self.personas, frozenset):
            raise TypeError("expected confirmed Persona versions")
        for version in self.personas:
            _identifier(version)
        roots = {name: Path(path) for name, path in self.roots.items()}
        if any(not path.is_absolute() for path in roots.values()):
            raise ValueError("expected absolute asset roots")
        object.__setattr__(self, "roots", MappingProxyType(roots))


def local_host():
    """Trusted single-instance identity; deployments may override all three parts."""
    return Host(
        os.environ.get("VOXDESK_MEMORY_PRINCIPAL", "local-user"),
        os.environ.get("VOXDESK_MEMORY_SCOPE", "local"),
        os.environ.get("VOXDESK_MEMORY_CHARACTER", "default"),
    )


def _identifier(value):
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise ValueError("invalid identifier")
    return value


def _encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))


_MODULES = (g1_facts, g1_assets, g1_tasks)
_PROJECT = {kind: module.project for module in _MODULES for kind in module.KINDS}
_CHAIN = """principal=? AND scope=? AND character_id=? AND family=? AND object_id=?"""
_SCHEMA = """CREATE TABLE IF NOT EXISTS g1_versions(
    event_id INTEGER PRIMARY KEY REFERENCES events(id),
    principal TEXT NOT NULL, scope TEXT NOT NULL, character_id TEXT NOT NULL,
    family TEXT NOT NULL, object_id TEXT NOT NULL, revision INTEGER NOT NULL,
    at TEXT NOT NULL, UNIQUE(principal,scope,character_id,family,object_id,revision))"""


def _head(conn, identity, kind, object_id):
    family = "task.receipt" if kind == "task.receipt" else kind.split(".")[0]
    if kind.startswith("session."):
        family = kind
    chain = (*identity, family, _identifier(object_id))
    row = conn.execute(f"SELECT event_id,revision,at FROM g1_versions WHERE {_CHAIN} "
                       "ORDER BY revision DESC LIMIT 1", chain).fetchone()
    return chain, row


def _project(conn, event_id, kind, at, p):
    identity = tuple(_identifier(p[k]) for k in ("principal", "scope", "character_id"))
    chain, prev = _head(conn, identity, kind, p["object_id"])
    if (p["schema_version"] != 1 or p["previous_event_id"] != (prev[0] if prev else None)
            or p["revision"] != (prev[1] + 1 if prev else 1) or (prev and at < prev[2])):
        raise ValueError("invalid event chain")
    for source in p["source_event_ids"]:
        if type(source) is not int or not conn.execute(
            "SELECT 1 FROM g1_versions WHERE event_id=? AND principal=? AND scope=? "
            "AND character_id=? AND at<=?", (source, *identity, at)
        ).fetchone():
            raise ValueError("source unavailable")
    conn.execute("INSERT INTO g1_versions VALUES (?,?,?,?,?,?,?,?)",
                 (event_id, *chain, p["revision"], at))
    _PROJECT[kind](conn, event_id, kind, at, p)


class Memory(g1_facts.Facts, g1_assets.Assets, g1_tasks.Tasks):
    def __init__(self, store: EventStore, host: Host, *, clock=None):
        self.store = store
        self.host = host
        self._clock = clock or (lambda: datetime.now(TZ))
        with store.transaction(write=True) as conn:
            conn.execute(_SCHEMA)
            for module in _MODULES:
                for statement in module.SCHEMA:
                    conn.execute(statement)

    @property
    def key(self):
        return self.host.principal, self.host.scope, self.host.character_id

    def _time(self, as_of=None):
        return _occurred(self._clock() if as_of is None else as_of)[0]

    def _read(self):
        return self.store.transaction()

    def _write(self, kind, object_id, request_id, previous_event_id, data, source_event_ids=(),
               *, at=None):
        with self.store.transaction(write=True) as conn:
            return self._append(conn, kind, object_id, request_id, previous_event_id,
                                data, source_event_ids, self._time(at))

    def _request(self, kind, request_id):
        return "g1:" + _encode([*self.key, kind, _identifier(request_id)])

    def _append(self, conn, kind, object_id, request_id, previous, data, sources, at):
        if previous is not None and (type(previous) is not int or previous < 1):
            raise ValueError("invalid previous event")
        external = self._request(kind, request_id)
        _, head = _head(conn, self.key, kind, object_id)
        p = dict(schema_version=1, principal=self.key[0], scope=self.key[1],
                 character_id=self.key[2], object_id=object_id, previous_event_id=previous,
                 source_event_ids=list(sources), data=data)
        old = conn.execute("SELECT id,type,payload FROM events WHERE external_key=?", (external,)).fetchone()
        if old:
            saved = json.loads(old["payload"])
            saved.pop("revision")
            if old["type"] != kind or _encode(saved) != _encode(p):
                raise ValueError("request conflict")
            return old["id"]
        if previous != (head[0] if head else None):
            raise ValueError("revision conflict")
        p["revision"] = head[1] + 1 if head else 1
        event_id = conn.execute(
            "INSERT INTO events(type,occurred_at,event_date,source,payload,external_key) "
            "VALUES(?,?,?,'live',?,?)", (kind, at, at[:10], _encode(p), external)
        ).lastrowid
        _project(conn, event_id, kind, at, p)
        return event_id

    def rebuild(self):
        """SQLite isolates the replacement until commit. No filesystem or extractor calls."""
        with self.store.transaction(write=True) as conn:
            for module in _MODULES:
                for table in module.TABLES:
                    conn.execute(f"DELETE FROM {table}")
            conn.execute("DELETE FROM g1_versions")
            count = 0
            for row in conn.execute("SELECT id,type,occurred_at,payload FROM events "
                                    "WHERE external_key GLOB 'g1:*' ORDER BY id"):
                _project(conn, row[0], row[1], row[2], json.loads(row[3]))
                count += 1
            if conn.execute("SELECT count(*) FROM g1_versions").fetchone()[0] != count:
                raise ValueError("incomplete replay")
            for module in _MODULES:
                for table in module.TABLES:
                    if table != "knowledge_fts" and conn.execute(
                        f"PRAGMA foreign_key_check({table})"
                    ).fetchone():
                        raise ValueError("invalid projection reference")
            g1_facts.check_index(conn)
            return count
