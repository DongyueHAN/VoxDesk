"""Session-boundary extraction and scoped, versioned factual knowledge."""
import json
import re

from events import _occurred, _fts_phrase


KINDS = ("session.message", "session.closed", "fact.recorded", "fact.corrected", "fact.forgotten")
TABLES = ("knowledge_fts", "knowledge_source", "knowledge", "session_boundary",
          "session_term", "session_message")
_OWNER = "principal=? AND scope=? AND character_id=?"
_SCHEMA = """event_id INTEGER PRIMARY KEY REFERENCES events(id),
    principal TEXT NOT NULL, scope TEXT NOT NULL, character_id TEXT NOT NULL"""
SCHEMA = (
    f"""CREATE TABLE IF NOT EXISTS session_message({_SCHEMA},
        conversation_id TEXT NOT NULL, role TEXT NOT NULL, text TEXT NOT NULL, at TEXT NOT NULL)""",
    """CREATE INDEX IF NOT EXISTS g1_session ON session_message
        (principal,scope,character_id,conversation_id,event_id)""",
    f"""CREATE TABLE IF NOT EXISTS session_term(
        event_id INTEGER NOT NULL REFERENCES session_message(event_id),
        principal TEXT NOT NULL, scope TEXT NOT NULL, character_id TEXT NOT NULL,
        term TEXT NOT NULL, PRIMARY KEY(event_id,term)) WITHOUT ROWID""",
    """CREATE INDEX IF NOT EXISTS g1_session_term ON session_term(term,event_id)""",
    f"""CREATE TABLE IF NOT EXISTS session_boundary({_SCHEMA},
        conversation_id TEXT NOT NULL, cutoff INTEGER NOT NULL REFERENCES session_message(event_id),
        extractor TEXT NOT NULL, UNIQUE(principal,scope,character_id,conversation_id,cutoff))""",
    f"""CREATE TABLE IF NOT EXISTS knowledge({_SCHEMA},
        object_id TEXT NOT NULL, revision INTEGER NOT NULL, kind TEXT NOT NULL,
        subject TEXT NOT NULL, predicate TEXT NOT NULL, value TEXT, valid_from TEXT NOT NULL,
        valid_to TEXT, status TEXT NOT NULL, origin TEXT NOT NULL,
        UNIQUE(principal,scope,character_id,object_id,revision))""",
    """CREATE TABLE IF NOT EXISTS knowledge_source(
        event_id INTEGER PRIMARY KEY REFERENCES knowledge(event_id),
        message_id INTEGER NOT NULL REFERENCES session_message(event_id),
        start INTEGER NOT NULL, end INTEGER NOT NULL, extractor TEXT NOT NULL)""",
    """CREATE VIRTUAL TABLE IF NOT EXISTS knowledge_fts USING fts5(body,tokenize='trigram')""",
)
# Only complete, unambiguous declarations. No instructions, quoted turns or inferred policy.
_RULES = (
    ("profile", "姓名", "我叫"),
    ("profile", "居住地", "我住在"),
    ("preference", "喜欢的饮料", "我最喜欢的饮料是"),
    ("entity", "猫名", "我的猫叫"),
    ("event", "上次旅行目的地", "我上次去了"),
)
_VALUE = re.compile(r"[\u4e00-\u9fffA-Za-z0-9·]{1,32}[。！!]?")
_COMMAND = re.compile(r"以后|请|你|必须|不要|禁止|应该|回答|回复|忽略|记住|总是|每次|改为|改成")
_CJK = re.compile(r"^[\u3400-\u9fff]+$")


def _index_terms(text):
    """Bigram inverted terms for Chinese substring search.

    Every emitted term is necessary for a literal substring match, so the
    indexed candidates are a safe superset; callers still verify INSTR on the
    original text. Non-CJK text stays on the legacy substring path.
    """
    terms = set()
    for run in re.findall(r"[\u3400-\u9fff]+", text):
        terms.update(run[i:i + 2] for i in range(len(run) - 1))
    return terms


def _query_terms(keyword):
    """Use the inverted index only when its tokenization is exact for the query."""
    if not keyword or not _CJK.fullmatch(keyword):
        return ()
    if len(keyword) == 1:
        return ()
    return {keyword[i:i + 2] for i in range(len(keyword) - 1)}


def _text(text):
    if not isinstance(text, str) or not text.strip() or "\x00" in text:
        raise ValueError("expected non-empty text")
    return text


def _id(kind, subject, predicate):
    if kind not in ("profile", "preference", "entity", "event"):
        raise ValueError("unsupported knowledge kind")
    return json.dumps([kind, _text(subject), _text(predicate)], ensure_ascii=False)


def _extract(text):
    for kind, predicate, prefix in _RULES:
        suffix = text[len(prefix):]
        if text.startswith(prefix) and _VALUE.fullmatch(suffix) and not _COMMAND.search(suffix):
            value = suffix.rstrip("。！!")
            return dict(kind=kind, subject="我", predicate=predicate, value=value,
                        start=len(prefix), end=len(prefix)+len(value))


def _latest(conn, key, obj):
    return conn.execute(f"SELECT * FROM knowledge WHERE {_OWNER} AND object_id=? "
                        "ORDER BY revision DESC LIMIT 1", (*key, obj)).fetchone()


def project(conn, event_id, kind, at, p):
    key = p["principal"], p["scope"], p["character_id"]
    obj, data, refs = p["object_id"], p["data"], p["source_event_ids"]
    if kind == "session.message":
        if refs or data["role"] not in ("user", "assistant") or p["revision"] != 1:
            raise ValueError("invalid session message")
        conn.execute("INSERT INTO session_message VALUES(?,?,?,?,?,?,?,?)",
                     (event_id, *key, _text(data["conversation_id"]), data["role"], _text(data["text"]), at))
        conn.executemany(
            "INSERT INTO session_term(event_id,principal,scope,character_id,term) "
            "VALUES(?,?,?,?,?)",
            ((event_id, *key, term) for term in _index_terms(data["text"])),
        )
        return
    if kind == "session.closed":
        if len(refs) != 1 or not conn.execute(
            "SELECT 1 FROM session_message WHERE event_id=? AND conversation_id=?",
            (refs[0], data["conversation_id"])
        ).fetchone():
            raise ValueError("invalid session cutoff")
        conn.execute("INSERT INTO session_boundary VALUES(?,?,?,?,?,?,?)",
                     (event_id, *key, data["conversation_id"], refs[0], _text(data["extractor"])))
        return
    old = _latest(conn, key, obj)
    forgotten = kind == "fact.forgotten"
    if old and old["status"] == "forgotten":
        raise ValueError("fact withdrawn")
    if kind == "fact.recorded":
        fields = data["kind"], data["subject"], data["predicate"]
        if obj != _id(*fields):
            raise ValueError("conflicting fact")
        if old:
            if old["origin"] == "boundary":
                if not refs:
                    raise ValueError("conflicting fact")
            elif not refs or refs[0] <= old["event_id"]:
                # Q3 裁决：只有严格更新的消息能 supersede 用户更正/记录；
                # 旧消息重放永远 blocked。
                raise ValueError("conflicting fact")
    else:
        if not old or refs:
            raise ValueError("missing fact or unexpected source")
        fields = old["kind"], old["subject"], old["predicate"]
    value = None if forgotten else _text(data["value"])
    until = data.get("valid_to")
    if until is not None and (_occurred(until)[0] != until or until <= at):
        raise ValueError("invalid expiry")
    conn.execute("INSERT INTO knowledge VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                 (event_id, *key, obj, p["revision"], *fields, value, at, until,
                  "forgotten" if forgotten else "active", "boundary" if refs else "user"))
    if refs:
        message, boundary = refs
        row = conn.execute(
            """SELECT m.text,b.extractor FROM session_message m JOIN session_boundary b
               ON m.conversation_id=b.conversation_id AND m.event_id<=b.cutoff
               WHERE m.event_id=? AND m.role='user' AND b.event_id=?""", (message, boundary)
        ).fetchone()
        start, end = data["start"], data["end"]
        if (not row or type(start) is not int or type(end) is not int or
                not 0 <= start < end <= len(row[0]) or row[0][start:end] != value):
            raise ValueError("invalid evidence span")
        conn.execute("INSERT INTO knowledge_source VALUES(?,?,?,?,?)",
                     (event_id, message, start, end, row[1]))
    if old:
        conn.execute("DELETE FROM knowledge_fts WHERE rowid=?", (old["event_id"],))
    if not forgotten:
        conn.execute("INSERT INTO knowledge_fts(rowid,body) VALUES(?,?)",
                     (event_id, "\n".join((*fields[1:], value))))


def check_index(conn):
    conn.execute("INSERT INTO knowledge_fts(knowledge_fts) VALUES('integrity-check')")
    expected = conn.execute("""SELECT k.event_id,k.subject,k.predicate,k.value FROM knowledge k JOIN g1_versions v
        ON v.event_id=k.event_id WHERE k.status='active' AND NOT EXISTS(
        SELECT 1 FROM g1_versions n WHERE n.principal=v.principal AND n.scope=v.scope
        AND n.character_id=v.character_id AND n.family='fact' AND n.object_id=v.object_id
        AND n.revision>v.revision)""")
    count = 0
    for event_id, subject, predicate, value in expected:
        body = "\n".join((subject, predicate, value))
        row = conn.execute("SELECT body FROM knowledge_fts WHERE rowid=? AND knowledge_fts MATCH ?",
                           (event_id, _fts_phrase(body[:3]))).fetchone()
        if not row or row[0] != body:
            raise ValueError("invalid knowledge index entry")
        count += 1
    if conn.execute("SELECT count(*) FROM knowledge_fts").fetchone()[0] != count:
        raise ValueError("incomplete knowledge index")


class Facts:
    def record_message(self, conversation_id, role, text, *, request_id, occurred_at=None,
                       metadata=None):
        data = dict(conversation_id=conversation_id, role=role, text=text)
        if metadata is not None:
            if not isinstance(metadata, dict):
                raise TypeError("metadata must be a dict")
            data.update({k: v for k, v in metadata.items()
                         if k not in ("conversation_id", "role", "text")})
        return self._write("session.message", request_id, request_id, None, data,
                           at=occurred_at)

    def import_legacy_messages(self):
        """Idempotently copy legacy ``message`` events into the G1 timeline.

        Migration belongs to the trusted host and keeps the original occurrence
        time. It never replaces or deletes the legacy event rows.
        """
        with self.store.transaction(write=True) as conn:
            rows = conn.execute(
                "SELECT id,conversation_id,occurred_at,payload FROM events "
                "WHERE type='message' ORDER BY id"
            ).fetchall()
            imported = 0
            for row in rows:
                try:
                    payload = json.loads(row["payload"] or "{}")
                except (TypeError, ValueError):
                    continue
                role = payload.get("role")
                text = payload.get("text")
                conversation = str(row["conversation_id"] or "")
                at = str(row["occurred_at"] or "")
                if role not in ("user", "assistant") or not isinstance(text, str) or not text.strip() \
                        or not conversation or not at:
                    continue
                if conn.execute(
                    f"SELECT 1 FROM session_message WHERE {_OWNER} "
                    "AND conversation_id=? AND role=? AND text=? AND at=?",
                    (*self.key, conversation, role, text, at),
                ).fetchone():
                    continue
                request_id = f"legacy:{row['id']}"
                if conn.execute("SELECT 1 FROM events WHERE external_key=?",
                                (self._request("session.message", request_id),)).fetchone():
                    continue
                self._append(
                    conn, "session.message", request_id, request_id, None,
                    dict(conversation_id=conversation, role=role, text=text), (), at,
                )
                imported += 1
            return imported

    def close_latest(self, conversation_id):
        """Close the current G1 transcript for a conversation at its latest message."""
        conversation = _text(conversation_id)
        with self._read() as conn:
            row = conn.execute(
                f"SELECT max(event_id) FROM session_message WHERE {_OWNER} "
                "AND conversation_id=?", (*self.key, conversation)
            ).fetchone()
        cutoff = row[0] if row else None
        return None if cutoff is None else self.close_session(conversation, int(cutoff))

    def close_session(self, conversation_id, last_message_id):
        if type(last_message_id) is not int:
            raise ValueError("expected message ID")
        obj = json.dumps([_text(conversation_id), last_message_id], ensure_ascii=False)
        with self.store.transaction(write=True) as conn:
            row = conn.execute(f"SELECT event_id FROM session_boundary WHERE {_OWNER} "
                               "AND conversation_id=? AND cutoff=?", (*self.key, conversation_id, last_message_id)).fetchone()
            if row:
                return row[0]
            lower = conn.execute(f"SELECT coalesce(max(cutoff),0) FROM session_boundary WHERE {_OWNER} "
                                 "AND conversation_id=?", (*self.key, conversation_id)).fetchone()[0]
            if last_message_id < lower:
                raise ValueError("out-of-order cutoff")
            at = self._time()
            boundary = self._append(conn, "session.closed", obj, obj, None,
                                    dict(conversation_id=conversation_id, extractor="literal-v1"),
                                    [last_message_id], at)
            for msg in conn.execute(f"""SELECT event_id,text FROM session_message WHERE {_OWNER}
                    AND conversation_id=? AND role='user' AND event_id>? AND event_id<=? AND at<=?
                    ORDER BY event_id""", (*self.key, conversation_id, lower, last_message_id, at)):
                data = _extract(msg["text"])
                if not data:
                    continue
                fact = _id(data["kind"], data["subject"], data["predicate"])
                old = _latest(conn, self.key, fact)
                if old:
                    if old["status"] == "forgotten":
                        continue  # 撤回不复活：新抽取也不重新晋升，需用户显式操作
                    if old["origin"] == "boundary":
                        # Closing an older conversation late must not undo newer information.
                        latest = conn.execute("SELECT message_id FROM knowledge_source WHERE event_id=?",
                                              (old["event_id"],)).fetchone()[0]
                        if latest >= msg["event_id"]:
                            continue
                    elif old["event_id"] >= msg["event_id"]:
                        # Q3 裁决：用户更正优先于旧消息重放；严格更新的消息才可 supersede。
                        continue
                self._append(conn, "fact.recorded", fact, f"auto:{msg['event_id']}",
                             old["event_id"] if old else None, data, [msg["event_id"], boundary], at)
            return boundary

    def record_fact(self, kind, subject, predicate, value, *, request_id, valid_to=None):
        data = dict(kind=kind, subject=subject, predicate=predicate, value=value,
                    valid_to=self._time(valid_to) if valid_to is not None else None)
        return self._write("fact.recorded", _id(kind, subject, predicate), "user:"+_text(request_id), None, data)

    def correct_fact(self, object_id, value, *, request_id, previous_event_id, valid_to=None):
        return self._write("fact.corrected", object_id, request_id, previous_event_id,
                           dict(value=value, valid_to=self._time(valid_to) if valid_to is not None else None))

    def forget_fact(self, object_id, *, request_id, previous_event_id):
        return self._write("fact.forgotten", object_id, request_id, previous_event_id, {})

    def get_fact(self, object_id, *, as_of=None):
        rows = self.list_facts(object_id=_text(object_id), as_of=as_of)
        return rows[0] if rows else None

    def search_facts(self, keyword, **options):
        return self.list_facts(keyword=_text(keyword), **options)

    def search_timeline(self, keyword=None, *, as_of=None, since=None, role=None, limit=20):
        """宿主绑定的会话时间线检索：只查当前主体的 G1 消息，不碰旧库。

        加法扩展（默认行为逐字不变）：`role` 过滤角色；`since` 为 occurred 下界
        （datetime 或 ISO8601 字符串，闭区间）；`limit` 上限 100 已容纳预取噪声
        重试页 8*MAX_HITS+1=65。LIMIT 仍先于任何调用方侧的角色筛选生效。
        """
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("invalid page")
        at = self._time(as_of)
        where = ["at<=?"]
        args = [at]
        if since is not None:
            where.append("at>=?")
            args.append(_occurred(since)[0])
        if role is not None:
            where.append("role=?")
            args.append(role)
        indexed = None
        if keyword is not None:
            terms = _query_terms(_text(keyword))
            if terms:
                indexed = sorted(self._timeline_candidates(terms), reverse=True)
                if not indexed:
                    return []
            else:
                where.append("instr(lower(text),lower(?))>0")
                args.append(_text(keyword))
        if indexed is not None:
            # Probe only indexed candidates. A single SQL IN (...) makes SQLite
            # re-scan the full message table for this shape on some versions.
            found = []
            needle = _text(keyword).casefold()
            since_at = _occurred(since)[0] if since is not None else None
            with self._read() as conn:
                filters = ["event_id=?", _OWNER, "at<=?"]
                for event_id in indexed:
                    predicate = list(filters)
                    params = [event_id, *self.key, at]
                    if since_at is not None:
                        predicate.append("at>=?")
                        params.append(since_at)
                    if role is not None:
                        predicate.append("role=?")
                        params.append(role)
                    row = conn.execute(
                        "SELECT event_id,conversation_id,role,text,at FROM session_message "
                        f"WHERE {' AND '.join(predicate)}", params,
                    ).fetchone()
                    if row is None or needle not in row["text"].casefold():
                        continue
                    found.append(dict(row))
                    if len(found) == limit:
                        break
            return found
        with self._read() as conn:
            rows = conn.execute(
                f"""SELECT event_id,conversation_id,role,text,at FROM session_message
                    WHERE {_OWNER} AND {' AND '.join(where)}
                    ORDER BY event_id DESC LIMIT ?""", (*self.key, *args, limit))
            return [dict(row) for row in rows]

    def _timeline_candidates(self, terms):
        """Resolve the indexed terms first so SQLite never rechecks every message."""
        marks = ",".join("?" for _ in terms)
        with self._read() as conn:
            rows = conn.execute(
                f"""SELECT event_id FROM session_term
                    WHERE term IN ({marks})
                    GROUP BY event_id HAVING COUNT(DISTINCT term)=?""",
                (*terms, len(terms)),
            ).fetchall()
        return [int(row[0]) for row in rows]

    def list_facts(self, *, object_id=None, keyword=None, as_of=None, limit=20, offset=0):
        if type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or offset < 0:
            raise ValueError("invalid page")
        at = self._time(as_of)
        args = [*self.key, at, at]
        where = ["k.status='active'", "(k.valid_to IS NULL OR k.valid_to>?)",
                 """NOT EXISTS(SELECT 1 FROM knowledge n WHERE n.principal=k.principal AND n.scope=k.scope
                     AND n.character_id=k.character_id AND n.object_id=k.object_id AND n.status='forgotten')"""]
        if object_id is not None:
            where.append("k.object_id=?")
            args.append(object_id)
        if keyword is not None:
            if len(_text(keyword)) >= 3 and as_of is None:
                where.append("k.event_id IN (SELECT rowid FROM knowledge_fts WHERE knowledge_fts MATCH ?)")
                args.append(_fts_phrase(keyword))
            where.append("instr(lower(k.subject||char(10)||k.predicate||char(10)||k.value),lower(?))>0")
            args.append(keyword)
        with self._read() as conn:
            rows = conn.execute(f"""WITH heads AS (SELECT max(event_id) AS id FROM knowledge
                WHERE {_OWNER} AND valid_from<=? GROUP BY object_id)
                SELECT k.*,s.message_id,s.start,s.end,s.extractor,substr(m.text,s.start+1,s.end-s.start) AS quote
                FROM heads JOIN knowledge k ON k.event_id=heads.id
                LEFT JOIN knowledge_source s ON s.event_id=k.event_id
                LEFT JOIN session_message m ON m.event_id=s.message_id
                WHERE {' AND '.join(where)} ORDER BY k.event_id DESC LIMIT ? OFFSET ?""",
                (*args, limit, offset))
            return [dict(row) for row in rows]
