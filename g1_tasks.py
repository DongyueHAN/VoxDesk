"""Host-only task receipts. A snapshot seals exactly one attempt for reading."""
import json


KINDS = ("task.receipt", "task.snapshot")
TABLES = ("task_attempt", "task_receipt")
_PHASES = ("execution", "verification")
_KEY = "principal=? AND scope=? AND character_id=? AND task_id=?"

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS task_receipt(
        event_id INTEGER PRIMARY KEY REFERENCES events(id),
        principal TEXT NOT NULL, scope TEXT NOT NULL, character_id TEXT NOT NULL,
        task_id TEXT NOT NULL, revision INTEGER NOT NULL,
        phase TEXT NOT NULL CHECK(phase IN ('execution','verification')),
        outcome TEXT NOT NULL CHECK(outcome IN ('not_run','success','failure')),
        call_id TEXT, command TEXT, output TEXT NOT NULL, occurred_at TEXT NOT NULL,
        UNIQUE(principal,scope,character_id,task_id,revision,phase),
        UNIQUE(principal,scope,character_id,task_id,call_id))""",
    """CREATE TABLE IF NOT EXISTS task_attempt(
        event_id INTEGER PRIMARY KEY REFERENCES events(id),
        principal TEXT NOT NULL, scope TEXT NOT NULL, character_id TEXT NOT NULL,
        task_id TEXT NOT NULL, revision INTEGER NOT NULL, occurred_at TEXT NOT NULL,
        execution TEXT NOT NULL, verification TEXT NOT NULL,
        call_event_id INTEGER REFERENCES task_receipt(event_id),
        check_event_id INTEGER REFERENCES task_receipt(event_id),
        UNIQUE(principal,scope,character_id,task_id,revision))""",
)


def _text(value):
    return isinstance(value, str) and bool(value.strip()) and "\x00" not in value


def _attempt(task_id, revision):
    if not _text(task_id) or type(revision) is not int or revision < 1:
        raise ValueError("expected task ID and positive integer revision")


def _receipt_id(data):
    task, revision, phase = data["task_id"], data["revision"], data["phase"]
    _attempt(task, revision)
    if phase not in _PHASES or not _text(data["output"]):
        raise ValueError("receipt needs phase and literal output or skip reason")
    if data["outcome"] == "not_run":
        if data["call_id"] is not None or data["command"] is not None:
            raise ValueError("skipped step cannot claim a call")
    elif (data["outcome"] not in ("success", "failure")
          or not _text(data["call_id"]) or not _text(data["command"])):
        raise ValueError("expected tool call, command and explicit outcome")
    return json.dumps([task, revision, phase], ensure_ascii=False, separators=(",", ":"))


def _sources(receipts):
    if not isinstance(receipts, dict) or not receipts.keys() <= set(_PHASES):
        raise ValueError("expected a mapping of phase to receipt event ID")
    ids = tuple(receipts[k] for k in _PHASES if k in receipts)
    if any(type(i) is not int or i < 1 for i in ids) or len(set(ids)) != len(ids):
        raise ValueError("expected distinct receipt event IDs")
    return ids


def project(conn, event_id, kind, at, p):
    data = p["data"]
    is_receipt = kind == "task.receipt"
    task = data["task_id"] if is_receipt else p["object_id"]
    revision = data["revision"]
    _attempt(task, revision)
    key = p["principal"], p["scope"], p["character_id"], task
    latest = conn.execute(
        f"SELECT revision,occurred_at FROM task_attempt WHERE {_KEY} ORDER BY revision DESC LIMIT 1",
        key).fetchone()
    if revision != (latest[0] + 1 if latest else 1) or (latest and at < latest[1]):
        raise ValueError("attempt already sealed or out of sequence")
    rows = {r["phase"]: r for r in conn.execute(
        f"SELECT * FROM task_receipt WHERE {_KEY} AND revision=?", (*key, revision))}
    if is_receipt:
        if p["object_id"] != _receipt_id(data) or p["revision"] != 1 or p["source_event_ids"]:
            raise ValueError("invalid receipt identity")
        if data["phase"] == "verification" and data["outcome"] != "not_run":
            if ("execution" not in rows or rows["execution"]["outcome"] != "success"
                    or rows["execution"]["occurred_at"] > at):
                raise ValueError("verification requires successful execution in this attempt")
        if data["call_id"] is not None and conn.execute(
                f"SELECT 1 FROM task_receipt WHERE {_KEY} AND call_id=?",
                (*key, data["call_id"])).fetchone():
            raise ValueError("tool call already used")
        conn.execute("INSERT INTO task_receipt VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                     (event_id, *key, revision, data["phase"], data["outcome"],
                      data["call_id"], data["command"], data["output"], at))
        return

    receipts = data["receipts"]
    if (kind != "task.snapshot" or revision != p["revision"]
            or _sources(receipts) != tuple(p["source_event_ids"])
            or receipts != {phase: row["event_id"] for phase, row in rows.items()}):
        raise ValueError("snapshot must reference all and only this attempt's receipts")
    outcomes = [rows[k]["outcome"] if k in rows else "unknown" for k in _PHASES]
    conn.execute("INSERT INTO task_attempt VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                 (event_id, *key, revision, at, *outcomes,
                  receipts.get("execution"), receipts.get("verification")))


class Tasks:
    def record_receipt(self, task_id, revision, phase, *, outcome, output, request_id,
                       call_id=None, command=None):
        if self.host.executor is not True:
            raise PermissionError("trusted executor required")
        data = dict(task_id=task_id, revision=revision, phase=phase, outcome=outcome,
                    output=output, call_id=call_id, command=command)
        return self._write("task.receipt", _receipt_id(data), request_id, None, data)

    def record_attempt(self, task_id, revision, receipts, *, request_id, previous_event_id=None):
        if self.host.executor is not True:
            raise PermissionError("trusted executor required")
        _attempt(task_id, revision)
        ids = _sources(receipts)
        return self._write("task.snapshot", task_id, request_id, previous_event_id,
                           dict(revision=revision, receipts=dict(receipts)), ids)

    def get_attempt(self, task_id, as_of=None):
        if not _text(task_id):
            raise ValueError("expected task ID")
        key = (*self.key, task_id)
        cutoff = self._time(as_of)
        with self._read() as conn:
            row = conn.execute(
                f"""SELECT event_id, task_id, revision, occurred_at, execution, verification,
                           call_event_id, check_event_id FROM task_attempt
                    WHERE {_KEY} AND occurred_at<=? ORDER BY revision DESC LIMIT 1""",
                (*key, cutoff)).fetchone()
            # Once a retry starts, the previous attempt can no longer establish
            # current success, even if the host crashes before sealing the retry.
            if row is None or conn.execute(
                f"SELECT 1 FROM task_receipt WHERE {_KEY} AND revision>? AND occurred_at<=?",
                (*key, row["revision"], cutoff)
            ).fetchone():
                return dict(event_id=None, task_id=task_id, revision=None, occurred_at=None,
                            execution="unknown", verification="unknown",
                            call_event_id=None, check_event_id=None, receipts={})
            receipts = conn.execute(
                f"""SELECT event_id, phase, outcome, call_id, command, output
                    FROM task_receipt WHERE {_KEY} AND revision=?""", (*key, row["revision"]))
            return dict(row, receipts={r["phase"]: dict(r) for r in receipts})
