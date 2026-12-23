"""事件日志与投影（A1）：单文件 SQLite 的 CQRS 写侧与读侧（ADR-0001）。

写侧 `events` 表只追加，不更新、不删除；`type` 是开放的字符串（当前用
`message`，后续票会追加信号/候选/晋升等类型），`payload` 是 JSON 自由
形状，`external_key` 供迁移等可重放写入做幂等。

读侧是可从事件**整表重建**的投影：`timeline`（message 事件的会话/角色/
文本/时间）+ `messages_fts`（全文索引）。`rebuild()` 先清空投影再按
`events.id` 顺序重放，因此投影里不存任何无法从事件推导的信息。非 message
事件（signal/candidate 等）不进投影，由 `list_events()` 按开放 `type` 读
原始追加顺序（A3 分类器 / A4 晋升的入口）。

时间语义（docs/spec/conditioning.md）：`occurred_at` = 事件**发生日**
（message 取消息 `created_at`），不是写入时间；`event_date` 是它在
+08:00 下的日期。跨会话检索、Recall 的「昨天/上周」都按它算。

迁移（`migrate_legacy_store`）把 `store.py` 既有的 JSON 会话历史一次性
全量回填为 `source=migration` 的 message 事件（不过滤），用稳定
external_key 保证重复调用幂等，回填后从事件整表重建投影。
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

import paths

TZ = timezone(timedelta(hours=8))
SOURCE_LIVE = "live"
SOURCE_MIGRATION = "migration"
MESSAGE_TYPE = "message"
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_LIKE_ESCAPE = "\\"
LEGACY_MIGRATION_KEY_PREFIX = "migrate:"


def message_external_key(conversation_id: str, index: int) -> str:
    """message 事件的稳定幂等键（live 写入与历史回填共用）：`msg:<会话>:<下标>`。

    `index` 是消息在会话 JSON `messages` 列表中的 0-based 下标。live 落盘与
    遗留 JSON 回填使用**同一形状**的键，因此进程重启时 `migrate_legacy_store()`
    不会把已经 live 记录过的消息再回填一遍；旧库里的 `migrate:<chat>:<i>`
    键、以及本修复前写入的无键 live 事件，由迁移的「内容去重」兼容。
    """
    return f"msg:{conversation_id}:{int(index)}"

_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS events (
        id INTEGER PRIMARY KEY,
        type TEXT NOT NULL,
        conversation_id TEXT NOT NULL DEFAULT '',
        response_id TEXT,
        occurred_at TEXT NOT NULL,
        event_date TEXT NOT NULL,
        source TEXT NOT NULL,
        payload TEXT NOT NULL DEFAULT '{}',
        external_key TEXT UNIQUE
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_events_conversation ON events(conversation_id, id)",
    "CREATE INDEX IF NOT EXISTS idx_events_type ON events(type, id)",
    "CREATE INDEX IF NOT EXISTS idx_events_date ON events(event_date)",
    """
    CREATE TABLE IF NOT EXISTS timeline (
        id INTEGER PRIMARY KEY,
        conversation_id TEXT NOT NULL,
        response_id TEXT,
        role TEXT NOT NULL,
        text TEXT NOT NULL,
        occurred_at TEXT NOT NULL,
        event_date TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_timeline_conversation ON timeline(conversation_id, id)",
    "CREATE INDEX IF NOT EXISTS idx_timeline_date ON timeline(event_date)",
)


def _now() -> datetime:
    return datetime.now(TZ)


def _parse_datetime(value: object) -> datetime | None:
    """解析时间戳为 +08:00 的 aware datetime；解析失败返回 None。

    接受 store.py 的 `%z` 形状（`+0800`）、标准 ISO8601（`+08:00`/`Z`）、
    带小数秒的时间戳与无时区字符串（按 +08:00 解释）。
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        return None  # epoch 语义不明确，不猜
    else:
        text = str(value).strip()
        if not text:
            return None
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            for fmt in ("%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S%z"):
                try:
                    parsed = datetime.strptime(text, fmt)
                    break
                except ValueError:
                    continue
            else:
                return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=TZ)
    return parsed.astimezone(TZ)


def _format_datetime(value: datetime) -> str:
    """归一化为 `YYYY-MM-DDTHH:MM:SS+08:00`（秒级，便于字符串比较）。"""
    return value.astimezone(TZ).replace(microsecond=0).isoformat(timespec="seconds")


def _occurred(value: object) -> tuple[str, str]:
    """把 occurred_at 入参归一化为 (ISO8601, YYYY-MM-DD)；非法值抛 ValueError。"""
    if value is None:
        parsed = _now()
    else:
        parsed = _parse_datetime(value)
        if parsed is None:
            raise ValueError(f"occurred_at 无效：{value!r}")
    return _format_datetime(parsed), parsed.date().isoformat()


def _time_condition(value: object, *, name: str, operator: str) -> tuple[str | None, list[str]]:
    """时间范围条件：日期按 event_date 比较，datetime 按 occurred_at 比较。"""
    if value is None:
        return None, []
    if isinstance(value, datetime):
        return f"t.occurred_at {operator} ?", [_format_datetime(value)]
    text = str(value).strip()
    if _DATE_RE.match(text):
        return f"t.event_date {operator} ?", [text]
    parsed = _parse_datetime(text)
    if parsed is None:
        raise ValueError(f"{name} 时间无效：{value!r}")
    return f"t.occurred_at {operator} ?", [_format_datetime(parsed)]


def _escape_like(keyword: str) -> str:
    return keyword.replace(_LIKE_ESCAPE, _LIKE_ESCAPE * 2).replace("%", r"\%").replace("_", r"\_")


def _fts_phrase(keyword: str) -> str:
    """FTS5 短语查询：整个关键词作为连续子串匹配（trigram）。"""
    return '"' + keyword.replace('"', '""') + '"'


def _message_payload(
    message: dict, *, default_source: str, occurred_at: str
) -> dict:
    """把一条会话消息整理成事件 payload（至少含契约要求的公共字段）。

    额外字段（asr_ms/auto_turn/first_token_ms/emotion/tts 等）原样保留；
    assistant 消息补齐 sources/tool_rounds/model/llm_ms 键；没有
    response_id 时不带该键（A2 的信号要能区分「有绑定回复」与旧消息）。
    """
    payload = {key: value for key, value in message.items() if key != "playback"}
    role = str(message.get("role") or "")
    payload["role"] = role
    payload["text"] = str(message.get("text") or "")
    if not payload.get("source"):
        payload["source"] = default_source
    payload["created_at"] = message.get("created_at") or occurred_at
    if payload.get("response_id") is None:
        payload.pop("response_id", None)
    if role == "assistant":
        payload.setdefault("sources", [])
        payload.setdefault("tool_rounds", 0)
        payload.setdefault("model", None)
        payload.setdefault("llm_ms", None)
    return payload


def _event_dict(row: sqlite3.Row) -> dict:
    """DB 行 → 事件 dict（payload 解析为 dict；坏 JSON 退化为空 dict）。"""
    event = dict(row)
    try:
        event["payload"] = json.loads(event["payload"] or "{}")
    except (TypeError, json.JSONDecodeError):
        event["payload"] = {}
    return event


class EventStore:
    """事件日志 + 投影。线程安全；构造不建库建表，首次调用才打开。"""

    def __init__(self, db_path: str | Path | None = None) -> None:
        self._db_path = db_path
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None
        self._fts_trigram = True

    # ------------------------------------------------------------------ 生命周期

    def _target(self) -> str:
        return str(self._db_path) if self._db_path is not None else str(paths.EVENTS_DB)

    def _connect(self) -> sqlite3.Connection:
        """懒打开连接并建表；调用方必须已持有 self._lock。"""
        if self._conn is not None:
            return self._conn
        target = self._target()
        if target != ":memory:":
            Path(target).parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(target, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        with conn:
            for statement in _SCHEMA:
                conn.execute(statement)
        try:
            conn.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts "
                "USING fts5(text, tokenize='trigram')"
            )
        except sqlite3.OperationalError:
            # 老 SQLite 没有 trigram：退化为 unicode61 索引，检索时全程 LIKE
            # 兜底（中文子串仍可查，只是全表扫描）。
            self._fts_trigram = False
            conn.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(text)"
            )
        self._conn = conn
        return conn

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.close()
                finally:
                    self._conn = None

    def __enter__(self) -> "EventStore":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    @property
    def db_path(self) -> str:
        """事件库文件路径（默认 `paths.EVENTS_DB`，调用时解析）。

        A4 晋升库（`promote.PromotionStore`）用它开同一 SQLite 文件的连接
        （ADR-0001 单文件 CQRS）；只读路径不建库不写盘。
        """
        return self._target()

    # ------------------------------------------------------------------ 写侧

    @contextmanager
    def transaction(self, *, write=False):
        """给同库投影一个一致快照。写入先取得写锁再检查前序版本。"""
        with self._lock:
            conn = self._connect()
            if conn.in_transaction:
                raise RuntimeError("nested event transaction")
            with conn:
                conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield conn

    def append_event(
        self,
        type: str,
        *,
        conversation_id: str = "",
        response_id: str | None = None,
        occurred_at: str | datetime | None = None,
        source: str = SOURCE_LIVE,
        payload: dict | None = None,
        external_key: str | None = None,
    ) -> int:
        """追加一个事件，返回事件 id（只追加；不更新、不删除）。

        external_key 非空时幂等：同 key 重复调用返回已有事件 id、不新增。
        occurred_at 缺省为当前 +08:00 时间；message 事件会同步写入/更新投影。
        """
        event_id, _ = self._append_event(
            type,
            conversation_id=conversation_id,
            response_id=response_id,
            occurred_at=occurred_at,
            source=source,
            payload=payload,
            external_key=external_key,
        )
        return event_id

    def _append_event(
        self,
        event_type: str,
        *,
        conversation_id: str = "",
        response_id: str | None = None,
        occurred_at: str | datetime | None = None,
        source: str = SOURCE_LIVE,
        payload: dict | None = None,
        external_key: str | None = None,
    ) -> tuple[int, bool]:
        """内部追加；返回 (事件 id, 是否新建)。"""
        kind = str(event_type or "").strip()
        if not kind:
            raise ValueError("事件类型不能为空")
        if source not in (SOURCE_LIVE, SOURCE_MIGRATION):
            raise ValueError(f"未知事件来源：{source!r}")
        if payload is None:
            payload = {}
        if not isinstance(payload, dict):
            raise TypeError("payload 必须是 dict")
        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        occurred_iso, event_date = _occurred(occurred_at)
        conversation_id = str(conversation_id or "")
        response_id = None if response_id is None else str(response_id)
        key = None if external_key is None else str(external_key)
        with self._lock:
            conn = self._connect()
            if key is not None:
                row = conn.execute("SELECT id FROM events WHERE external_key = ?", (key,)).fetchone()
                if row is not None:
                    return int(row["id"]), False
            try:
                with conn:
                    cursor = conn.execute(
                        "INSERT INTO events (type, conversation_id, response_id, occurred_at, "
                        "event_date, source, payload, external_key) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (kind, conversation_id, response_id, occurred_iso, event_date,
                         source, encoded, key),
                    )
                    event_id = int(cursor.lastrowid)
                    if kind == MESSAGE_TYPE:
                        self._project_message(
                            conn, event_id, conversation_id, response_id,
                            occurred_iso, event_date, payload,
                        )
            except sqlite3.IntegrityError:
                if key is None:
                    raise
                row = conn.execute("SELECT id FROM events WHERE external_key = ?", (key,)).fetchone()
                if row is None:
                    raise
                return int(row["id"]), False
        return event_id, True

    def append_message(
        self,
        conversation_id: str,
        message_dict: dict,
        source: str = SOURCE_LIVE,
        external_key: str | None = None,
    ) -> int:
        """把一个会话消息 dict 追加为 message 事件（时间取消息 created_at）。

        `external_key` 供 live 写入使用稳定幂等键（`message_external_key()`）：
        同一条 JSON 消息若因重启/重试被再次写入，不会产生第二个事件。
        """
        message = dict(message_dict or {})
        parsed = _parse_datetime(message.get("created_at"))
        occurred_at = None if parsed is None else _format_datetime(parsed)
        fallback = _format_datetime(parsed) if parsed is not None else _format_datetime(_now())
        payload = _message_payload(message, default_source=source, occurred_at=fallback)
        return self.append_event(
            MESSAGE_TYPE,
            conversation_id=conversation_id,
            response_id=message.get("response_id"),
            occurred_at=occurred_at,
            source=source,
            payload=payload,
            external_key=external_key,
        )

    # ------------------------------------------------------------------ 迁移

    def _legacy_message_state(self, chat_id: str) -> tuple[set[str], list[dict]]:
        """迁移用：读出某会话已有 message 事件的幂等键与内容候选。

        内容候选用于兼容两类历史数据：①旧版迁移写的 `migrate:<chat>:<i>` 键；
        ②本修复前写入的、没有 external_key 的 live 事件。调用方必须已持有
        `self._lock`（`_connect` 的约定）。
        """
        conn = self._connect()
        rows = conn.execute(
            "SELECT id, external_key, occurred_at, payload FROM events "
            "WHERE conversation_id = ? AND type = ? ORDER BY id",
            (chat_id, MESSAGE_TYPE),
        ).fetchall()
        keys = {str(row["external_key"]) for row in rows if row["external_key"]}
        candidates: list[dict] = []
        for row in rows:
            try:
                payload = json.loads(row["payload"] or "{}")
            except (TypeError, ValueError):
                payload = {}
            candidates.append(
                {
                    "id": int(row["id"]),
                    "role": str(payload.get("role") or ""),
                    "text": str(payload.get("text") or ""),
                    "occurred_at": str(row["occurred_at"] or ""),
                    "used": False,
                }
            )
        try:
            g1_rows = conn.execute(
                "SELECT event_id,role,text,at FROM session_message WHERE conversation_id=?",
                (chat_id,),
            ).fetchall()
        except sqlite3.OperationalError:
            g1_rows = ()
        known_ids = {item["id"] for item in candidates}
        for row in g1_rows:
            if int(row["event_id"]) in known_ids:
                continue
            candidates.append({
                "id": int(row["event_id"]),
                "role": str(row["role"] or ""),
                "text": str(row["text"] or ""),
                "occurred_at": str(row["at"] or ""),
                "used": False,
            })
        return keys, candidates

    def migrate_legacy_store(
        self, chats_dir: str | Path | None = None, archive_dir: str | Path | None = None
    ) -> dict:
        """把 store.py 的 JSON 会话历史回填为 message 事件（幂等，不重复 live 消息）。

        活跃 + 归档目录都扫（默认 paths.CHATS_DIR / paths.ARCHIVE_DIR，调用时
        解析，可注入）。每条消息使用稳定 `external_key`（`msg:<chat>:<i>`，
        与 live 写入同一形状），因此重复调用不产生重复事件。**与 live 事件的
        去重**：先按新/旧幂等键跳过；键不存在时再按（role, text, occurred_at）
        内容匹配已有事件——这样旧库里没有 external_key 的 live 事件、以及旧版
        `migrate:` 键都不会被再回填一遍。occurred_at 取消息 created_at，解析
        失败依次退到会话 updated_at / created_at / 文件 mtime。回填后从事件
        整表重建投影，返回计数与逐项错误（不抛：单个坏文件不阻塞其余历史）。
        """
        active = Path(chats_dir) if chats_dir is not None else Path(paths.CHATS_DIR)
        archived = Path(archive_dir) if archive_dir is not None else Path(paths.ARCHIVE_DIR)
        files = messages = appended = existing = 0
        errors: list[str] = []
        for directory in (active, archived):
            for path in sorted(directory.glob("*.json")):
                files += 1
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                    errors.append(f"{path}: 读取失败：{exc}")
                    continue
                if not isinstance(data, dict) or not isinstance(data.get("messages"), list):
                    errors.append(f"{path}: 会话文件格式异常")
                    continue
                chat_id = str(data.get("id") or path.stem)
                session_time = _parse_datetime(data.get("updated_at")) or _parse_datetime(
                    data.get("created_at")
                )
                if session_time is None:
                    try:
                        session_time = datetime.fromtimestamp(path.stat().st_mtime, TZ)
                    except (OSError, OverflowError):
                        session_time = _now()
                fallback = _format_datetime(session_time)
                with self._lock:
                    existing_keys, candidates = self._legacy_message_state(chat_id)
                    for index, message in enumerate(data["messages"]):
                        if not isinstance(message, dict):
                            errors.append(f"{path}[{index}]: 消息格式异常")
                            continue
                        messages += 1
                        occurred = _parse_datetime(message.get("created_at"))
                        occurred_at = (
                            _format_datetime(occurred) if occurred is not None else fallback
                        )
                        stable_key = message_external_key(chat_id, index)
                        legacy_key = f"{LEGACY_MIGRATION_KEY_PREFIX}{chat_id}:{index}"
                        if stable_key in existing_keys or legacy_key in existing_keys:
                            existing += 1
                            continue
                        role = str(message.get("role") or "")
                        text = str(message.get("text") or "")
                        matched = None
                        for candidate in candidates:
                            if candidate["used"]:
                                continue
                            if candidate["role"] != role or candidate["text"] != text:
                                continue
                            if (
                                candidate["occurred_at"]
                                and occurred_at
                                and candidate["occurred_at"] != occurred_at
                            ):
                                continue
                            matched = candidate
                            break
                        if matched is not None:
                            matched["used"] = True
                            existing += 1
                            continue
                        payload = _message_payload(
                            message, default_source=SOURCE_MIGRATION, occurred_at=occurred_at
                        )
                        _, created = self._append_event(
                            MESSAGE_TYPE,
                            conversation_id=chat_id,
                            response_id=message.get("response_id"),
                            occurred_at=occurred_at,
                            source=SOURCE_MIGRATION,
                            payload=payload,
                            external_key=stable_key,
                        )
                        if created:
                            appended += 1
                        else:
                            existing += 1
                        existing_keys.add(stable_key)
                        candidates.append(
                            {
                                "id": -1,
                                "role": role,
                                "text": text,
                                "occurred_at": occurred_at,
                                "used": True,
                            }
                        )
        self.rebuild()
        if errors:
            print(f"[events] 迁移跳过 {len(errors)} 项：{errors[0]}", flush=True)
        return {
            "files": files,
            "messages": messages,
            "appended": appended,
            "existing": existing,
            "errors": errors,
        }

    # ------------------------------------------------------------------ 投影

    def _project_message(
        self,
        conn: sqlite3.Connection,
        event_id: int,
        conversation_id: str,
        response_id: str | None,
        occurred_at: str,
        event_date: str,
        payload: dict,
    ) -> None:
        role = str(payload.get("role") or "")
        text = str(payload.get("text") or "")
        conn.execute(
            "INSERT OR REPLACE INTO timeline "
            "(id, conversation_id, response_id, role, text, occurred_at, event_date) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (event_id, conversation_id, response_id, role, text, occurred_at, event_date),
        )
        conn.execute(
            "INSERT OR REPLACE INTO messages_fts (rowid, text) VALUES (?, ?)", (event_id, text)
        )

    def rebuild(self) -> int:
        """清空投影，按事件整表重放 message 事件；返回投影出的消息数。

        投影只依赖 events（ADR-0001）：同一批事件重复 rebuild 结果一致。
        """
        with self._lock:
            conn = self._connect()
            projected = 0
            with conn:
                conn.execute("DELETE FROM timeline")
                conn.execute("DELETE FROM messages_fts")
                rows = conn.execute(
                    "SELECT id, conversation_id, response_id, occurred_at, event_date, payload "
                    "FROM events WHERE type = ? ORDER BY id",
                    (MESSAGE_TYPE,),
                ).fetchall()
                for row in rows:
                    try:
                        payload = json.loads(row["payload"] or "{}")
                    except (TypeError, json.JSONDecodeError):
                        continue
                    if not isinstance(payload, dict):
                        continue
                    self._project_message(
                        conn,
                        int(row["id"]),
                        str(row["conversation_id"]),
                        row["response_id"],
                        str(row["occurred_at"]),
                        str(row["event_date"]),
                        payload,
                    )
                    projected += 1
            return projected

    # ------------------------------------------------------------------ 读侧

    def timeline(self, conversation_id: str) -> list[dict]:
        """一个会话的 message 时间线（按事件追加顺序 = 会话内 list 顺序）。

        每项含 id（事件 id）/conversation_id/response_id/role/text/
        occurred_at/event_date/seq（会话内 1-based 序号）。
        """
        with self._lock:
            conn = self._connect()
            rows = conn.execute(
                "SELECT id, conversation_id, response_id, role, text, occurred_at, event_date "
                "FROM timeline WHERE conversation_id = ? ORDER BY id",
                (str(conversation_id or ""),),
            ).fetchall()
        result = []
        for seq, row in enumerate(rows, start=1):
            item = dict(row)
            item["seq"] = seq
            result.append(item)
        return result

    def search_messages(
        self,
        keyword: str,
        *,
        since: str | datetime | None = None,
        until: str | datetime | None = None,
        limit: int = 20,
    ) -> list[dict]:
        """按关键词 + 时间范围检索 message（含 source=migration 的旧消息）。

        keyword 是子串语义（空串 = 时间范围内全部）；中文短词走 LIKE 兜底。
        since/until 接受 YYYY-MM-DD（按事件发生日、闭区间）或 ISO8601
        datetime（按 occurred_at、闭区间）。结果取时间范围内**最近**的
        limit 条，按事件发生时间升序返回（list 顺序），每项形状同 timeline。
        """
        keyword = str(keyword or "").strip().replace("\x00", "")
        limit = max(1, min(int(limit), 1000))
        conditions: list[str] = []
        params: list[object] = []
        for value, name, operator in ((since, "since", ">="), (until, "until", "<=")):
            fragment, bound_params = _time_condition(value, name=name, operator=operator)
            if fragment is not None:
                conditions.append(fragment)
                params.extend(bound_params)
        columns = (
            "t.id, t.conversation_id, t.response_id, t.role, t.text, t.occurred_at, "
            "t.event_date, (SELECT COUNT(*) FROM timeline x "
            "WHERE x.conversation_id = t.conversation_id AND x.id <= t.id) AS seq"
        )
        if keyword and self._fts_trigram and len(keyword) >= 3:
            sql = (
                f"SELECT {columns} FROM messages_fts "
                "JOIN timeline t ON t.id = messages_fts.rowid WHERE messages_fts MATCH ?"
            )
            query_params: list[object] = [_fts_phrase(keyword)]
            search_condition = " AND ".join(conditions)
            if search_condition:
                sql += f" AND {search_condition}"
            query_params.extend(params)
        else:
            sql = f"SELECT {columns} FROM timeline t"
            search_condition = " AND ".join(conditions)
            where = []
            if keyword:
                where.append(f"t.text LIKE ? ESCAPE '{_LIKE_ESCAPE}'")
                query_params = ["%" + _escape_like(keyword) + "%"]
            else:
                query_params = []
            if search_condition:
                where.append(search_condition)
            if where:
                sql += " WHERE " + " AND ".join(where)
            query_params.extend(params)
        sql += " ORDER BY t.occurred_at DESC, t.id DESC LIMIT ?"
        query_params.append(limit)
        with self._lock:
            conn = self._connect()
            rows = conn.execute(sql, query_params).fetchall()
        return [dict(row) for row in reversed(rows)]

    def get_event(self, event_id: int) -> dict | None:
        """按事件 id 读一个事件（payload 已解析）；不存在返回 None。"""
        with self._lock:
            conn = self._connect()
            row = conn.execute("SELECT * FROM events WHERE id = ?", (int(event_id),)).fetchone()
        if row is None:
            return None
        return _event_dict(row)

    def list_events(
        self,
        event_type: str | None = None,
        *,
        limit: int | None = None,
    ) -> list[dict]:
        """按事件类型读事件（payload 已解析），**按事件 id 升序**返回。

        A3 分类器/A4 晋升的读侧入口：signal/candidate 这类非 message 事件不进
        timeline 投影（`search_messages` 查不到），要按开放的事件 `type` 取原始
        追加顺序就用这里。`event_type=None` 读全部类型；`limit` 只取**最早**
        的若干条（limit≤0 返回空列表），便于调用方按批消费、防失控。

        形状与 `get_event` 一致（id/type/conversation_id/response_id/
        occurred_at/event_date/source/payload/external_key）。
        """
        params: list[object] = []
        sql = "SELECT * FROM events"
        if event_type is not None:
            kind = str(event_type or "").strip()
            if not kind:
                raise ValueError("事件类型不能为空")
            sql += " WHERE type = ?"
            params.append(kind)
        sql += " ORDER BY id"
        if limit is not None:
            remaining = max(0, int(limit))
            if remaining == 0:
                return []
            sql += " LIMIT ?"
            params.append(remaining)
        with self._lock:
            conn = self._connect()
            rows = conn.execute(sql, params).fetchall()
        return [_event_dict(row) for row in rows]

    def stats(self) -> dict:
        """库与投影的计数（/api/health、启动日志、测试用）。"""
        with self._lock:
            conn = self._connect()
            row = conn.execute(
                "SELECT COUNT(*) AS events, "
                "SUM(CASE WHEN type = 'message' THEN 1 ELSE 0 END) AS messages, "
                "SUM(CASE WHEN source = 'live' THEN 1 ELSE 0 END) AS live, "
                "SUM(CASE WHEN source = 'migration' THEN 1 ELSE 0 END) AS migration "
                "FROM events"
            ).fetchone()
            timeline = conn.execute("SELECT COUNT(*) FROM timeline").fetchone()[0]
            conversations = conn.execute(
                "SELECT COUNT(DISTINCT conversation_id) FROM timeline"
            ).fetchone()[0]
        return {
            "db": self._target(),
            "events": int(row["events"] or 0),
            "messages": int(row["messages"] or 0),
            "timeline": int(timeline or 0),
            "conversations": int(conversations or 0),
            "live": int(row["live"] or 0),
            "migration": int(row["migration"] or 0),
        }
