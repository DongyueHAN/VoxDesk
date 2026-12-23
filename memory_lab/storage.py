"""Corpus stores for experiments. Give each experiment its own namespace/file."""
from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from .contracts import Session, Turn


class MemoryStore:
    def __init__(self):
        self.rows: dict[str, Session] = {}

    def put(self, session: Session):
        if session.id in self.rows:
            raise ValueError("duplicate session")
        self.rows[session.id] = session

    def all(self):
        return tuple(self.rows.values())

    def delete(self, sid):
        self.rows.pop(sid, None)

    def close(self):
        self.rows.clear()


def decode(body):
    data = json.loads(body)
    data["at"] = datetime.fromisoformat(data["at"])
    if data["expires"]:
        data["expires"] = datetime.fromisoformat(data["expires"])
    if data.get("origin") is not None:
        from .provenance import Source
        data["origin"] = Source(**data["origin"])
    data["turns"] = tuple(Turn(**t) for t in data["turns"])
    return Session(**data)


class SQLiteStore:
    """Only the source rows are persisted. Recompute projections after deletion."""

    def __init__(self, path: Path | str = ":memory:"):
        self.db = sqlite3.connect(path)
        with self.db:
            self.db.execute("CREATE TABLE IF NOT EXISTS lab_sessions("
                            "seq INTEGER PRIMARY KEY, sid TEXT UNIQUE NOT NULL, body TEXT NOT NULL)")

    def put(self, session: Session):
        body = json.dumps(asdict(session), ensure_ascii=False, default=datetime.isoformat)
        try:
            with self.db:
                self.db.execute("INSERT INTO lab_sessions(sid,body) VALUES (?,?)", (session.id, body))
        except sqlite3.IntegrityError as exc:
            raise ValueError("duplicate session") from exc

    def all(self):
        return tuple(decode(body) for body, in self.db.execute(
            "SELECT body FROM lab_sessions ORDER BY seq"))

    def delete(self, sid):
        with self.db:
            self.db.execute("DELETE FROM lab_sessions WHERE sid=?", (sid,))

    def close(self):
        self.db.close()
