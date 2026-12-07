"""晋升与版本（A4）：会话边界把候选变成生效的 Persona / Policy，并产出可回退快照。

**只发生在会话边界**（docs/adr/0002-learning-at-session-boundaries.md）：

- 归档：`server.py` 的 `POST /api/chats/<id>/archive` 成功后调用
  `promote(reason="archive")`；晋升失败不影响归档。
- 上下文 80%：`voice_app.chat` 在落库后若会话历史总字符达到
  `voice_app.CONTEXT_PROMOTE_CHARS`（`CONTEXT_WINDOW_CHARS` 的 80%）就调用
  `promote(reason="context_window")`；失败只告警、不影响回复。
- 回退（`rollback`）**只能由用户显式发起**（`POST /api/versions/rollback`），
  本模块没有任何自动回滚路径。

存储形态（ADR-0001：与 A1 事件日志**同一个 SQLite 文件**，`paths.EVENTS_DB`）：

- `persona_current(mode PK)`：Persona 的当前值；首次建库按
  `prompts.GENERAL_PROMPT` / `prompts.COMPANION_PROMPT` 播种（A5 的行为基线
  不漂：不晋升时编译文本里的 Persona 段就是原来的 system prompt）。
- `policy_current(id PK)`：Policy 当前值；`kind` ∈ `policy` /
  `policy_constraint`；`source` 记来源 candidate 事件 id 或 `default`；
  `enabled` 支持单条停用。
- `versions`：**追加**不更新。每行含原因、会话、快照（JSON）、diff（JSON）、
  父版本、本次晋升的候选事件 id 与备注。**首次产生变更的晋升会自动先追加
  一个 `reason="initial"` 的基线版本**（初始 Persona / 无 Policy），这样首次
  晋升后 `rollback()` 就有「上一版」可回退（票面验收闭环）。
- `meta`：`current_version_id` 等指针。
- `candidate_promotions`：候选事件 → 版本，保证同一候选只晋升一次（幂等）。

线程安全：所有公开方法持同一把 `RLock`；连接懒打开
（`check_same_thread=False` + WAL + busy_timeout），构造不建库、不写仓库
`data/`（可用 `db_path` 注入临时路径）。

## A5 交接（编译注入）

- 组合根 `server.app()` 构造**一个** `PromotionStore(event_store.db_path)` 注入
  `VoiceApp`，与事件库共用同一文件、同一路径；
- `VoiceApp.promotion()` 取该实例；`chat._build_messages` 里用
  `self.promotion().compile_current(mode)` 替换/补充 `prompts.system_prompt(mode)`
  ——编译文本已含 Persona 基线（种子）且 Policy 在前、Persona 在后；
- `compile_current(mode, skill_index=None) -> str`：纯读当前状态、逐字稳定
  （不含日期/随机），可直接作为 system 前缀；A7 通过 `skill_index` 传技能索引
  行（`list[str]`），当前为 None 时省略技能段；
- `compile_snapshot(mode)` → `{"version_id", "text", "persona", "policies"}`，
  A5 调试/UI 可读版本号与全量 Policy。

## A7 交接（技能库）

`compile_current(..., skill_index=[...])` 的技能索引段排在「规约」前（spec
优先级：技能 > 规约 > Persona）；`skill_index` 只接受字符串行列表，正文按需
另取，不进入编译文本。

## 候选应用规则（本票口径）

- **阈值只用于隐式信号**（ADR-0002 / docs/design/user-signals.md）：分类器把
  LLM 猜属性的候选标 `guessed=True`（用户没点属性、只说了「别用列表」这类
  隐式纠正）。隐式候选**同一 facet 累计 ≥ `IMPLICIT_MIN_HITS`（2）条**才应用；
  不足则保留 pending（不写 `candidate_promotions`），等下一次边界再试。
  显式否定（用户已选属性，`guessed=False`）不设阈值、立即应用。
- `promote(..., implicit_only=True)` 只处理隐式候选，显式候选原样留 pending
  （`reason="awaiting_boundary"`）——`voice_app.chat` 每轮开头用它做「隐式阈值
  判断器认定」，这样普通显式候选仍只在归档/上下文边界晋升。
- Policy / Policy 硬约束候选 → 新增 `policy_current` 条目（同文本去重；
  文本 → id 是稳定哈希，重启/回退后相同文本仍是同一条）。
- Persona 修订候选 → 把 `suggested_text` 追加为对应 mode Persona 的新段落
  （已包含则跳过）；mode 取候选 payload 的 `mode`，否则取边界会话 mode，
  默认 `general`。
- `tts_config` / `fact_record` 候选**不自动改运行配置**（音色不是性格；
  事实记录归 Recall 后续票）：在返回结果与版本 diff/note 中记为
  `skipped`，不产生 Policy，也不写 `candidate_promotions`（留待后续票）。
- 没有任何实际变更时不追加版本，返回 `{"changed": False, ...}`。
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import classifier
import paths
import prompts

TZ = timezone(timedelta(hours=8))

MODES = ("general", "companion")
"""Persona 卡的两个 mode（GLOSSARY：Mode 映射到一张 Persona 卡）。"""

DEFAULT_MODE = "general"
"""边界 mode 缺失时的默认值。"""

PERSONA_SECTION = "【Persona】"
POLICY_SECTION = "【规约】"
SKILL_SECTION = "【技能索引】"
"""编译文本的稳定中文分段标题（顺序：技能索引 > 规约 > Persona）。"""

POLICY_KIND = "policy"
POLICY_CONSTRAINT_KIND = "policy_constraint"
POLICY_KINDS = (POLICY_KIND, POLICY_CONSTRAINT_KIND)
"""`policy_current.kind` 的取值；硬约束与普通规约同表、可分别停用。"""

_CANDIDATE_POLICY_KINDS = {
    "policy_candidate": POLICY_KIND,
    "policy_constraint": POLICY_CONSTRAINT_KIND,
}
"""A3 候选 kind → 存储 kind（A3 的 Candidate.kind 契约保持不变）。"""

SKIPPED_CANDIDATE_KINDS = ("tts_config", "fact_record")
"""不自动应用、只记录 skipped 的候选类型（音色不是性格；事实归 Recall）。"""

IMPLICIT_MIN_HITS = 2
"""隐式候选的晋升阈值：同一 facet 累计 ≥2 条 LLM 猜属性的候选才应用。

ADR-0002「阈值只用于隐式信号」：用户没点属性、只在聊天里说了一句「别用列表」，
单次命中的 facet 是模型猜的，要两次独立命中才值得改规矩；显式否定（用户已选
属性）不设阈值、立即应用。docstring 见模块顶部「候选应用规则」。
"""

REASON_ARCHIVE = "archive"
REASON_CONTEXT_WINDOW = "context_window"
REASON_USER_TOGGLE = "user_toggle"
REASON_USER_ROLLBACK = "user_rollback"
REASON_INITIAL = "initial"
"""首次晋升前追加的基线版本原因：没有它，「回退上一版」在首次晋升后无版可回。"""

VERSION_SUMMARY_CHARS = 80
"""`list_versions` 的 summary 截断长度（列表页够用，详情另取）。"""

MAX_VERSION_LIMIT = 200

_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS persona_current (
        mode TEXT PRIMARY KEY,
        text TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        source TEXT NOT NULL DEFAULT 'default'
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS policy_current (
        id TEXT PRIMARY KEY,
        text TEXT NOT NULL,
        enabled INTEGER NOT NULL DEFAULT 1,
        kind TEXT NOT NULL,
        source TEXT NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS versions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        created_at TEXT NOT NULL,
        reason TEXT NOT NULL,
        conversation_id TEXT,
        snapshot TEXT NOT NULL,
        diff TEXT NOT NULL,
        parent_version_id INTEGER,
        applied_candidate_ids TEXT NOT NULL DEFAULT '[]',
        note TEXT
    )
    """,
    "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)",
    """
    CREATE TABLE IF NOT EXISTS candidate_promotions (
        candidate_event_id INTEGER PRIMARY KEY,
        version_id INTEGER NOT NULL
    )
    """,
)

_CURRENT_VERSION_KEY = "current_version_id"


# ------------------------------------------------------------------- 异常契约


class PromotionError(ValueError):
    """晋升/版本操作的用户可见错误基类（server 沿用 400/404 契约）。

    `status` 与 `store.StoreError` 同形，HTTP 层按它映射状态码；子类可覆盖。
    """

    status = 400


class UnknownVersionError(PromotionError):
    """版本不存在（HTTP 404）。"""

    status = 404


class UnknownPolicyError(PromotionError):
    """Policy 不存在（HTTP 404）。"""

    status = 404


class NoVersionError(PromotionError):
    """没有可回退的版本（HTTP 404）。"""

    status = 404


# --------------------------------------------------------------- 小工具（时间）


def _now_iso() -> str:
    """+08:00 的秒级 ISO8601（版本/状态表时间；不进编译文本）。"""
    return datetime.now(TZ).replace(microsecond=0).isoformat(timespec="seconds")


def _mode(value: object) -> str:
    """校验 mode 属于 MODES；非法值抛 ValueError（400）。"""
    text = str(value or "").strip()
    if text not in MODES:
        raise ValueError(f"未知 mode：{value!r}（应为 {'/'.join(MODES)}）")
    return text


def _policy_id(text: str) -> str:
    """Policy 的稳定 id：文本哈希。相同文本重启/回退后仍是同一条。"""
    digest = hashlib.sha1(text.encode("utf-8")).hexdigest()[:12]
    return f"pol-{digest}"


def _short(text: object, limit: int = VERSION_SUMMARY_CHARS) -> str:
    """压缩空白并截断，用于版本列表 summary。"""
    squeezed = " ".join(str(text or "").split())
    return squeezed if len(squeezed) <= limit else squeezed[: limit - 1] + "…"


class PromotionStore:
    """晋升状态 + 版本历史（与 A1 EventStore 同一个 SQLite 文件；线程安全）。

    构造只记路径（`db_path=None` 时用 `paths.EVENTS_DB`，首次使用才解析），
    不打开连接、不建表、不写仓库 `data/`——测试注入临时路径即可。
    """

    def __init__(self, db_path: str | Path | None = None) -> None:
        self._db_path = db_path
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None

    # ------------------------------------------------------------------ 生命周期

    def _target(self) -> str:
        return str(self._db_path) if self._db_path is not None else str(paths.EVENTS_DB)

    def _connect(self) -> sqlite3.Connection:
        """懒打开连接、建表、播种 Persona 基线；调用方必须已持有 self._lock。"""
        if self._conn is not None:
            return self._conn
        target = self._target()
        if target != ":memory:":
            Path(target).parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(target, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=5000")  # A1 事件库同文件并发写时不立刻报锁
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        with conn:
            for statement in _SCHEMA:
                conn.execute(statement)
            self._seed_persona(conn)
        self._conn = conn
        return conn

    @staticmethod
    def _seed_persona(conn: sqlite3.Connection) -> None:
        """首次建库播种两个 mode 的 Persona 基线（已存在则不覆盖）。

        种子 = `prompts.GENERAL_PROMPT` / `COMPANION_PROMPT`：A5 接入编译后，
        没有晋升时注入文本的 Persona 段逐字等于原来的 system prompt。
        """
        stamp = _now_iso()
        conn.execute(
            "INSERT OR IGNORE INTO persona_current (mode, text, updated_at, source) "
            "VALUES ('general', ?, ?, 'default')",
            (prompts.GENERAL_PROMPT, stamp),
        )
        conn.execute(
            "INSERT OR IGNORE INTO persona_current (mode, text, updated_at, source) "
            "VALUES ('companion', ?, ?, 'default')",
            (prompts.COMPANION_PROMPT, stamp),
        )

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.close()
                finally:
                    self._conn = None

    def __enter__(self) -> "PromotionStore":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    # ------------------------------------------------------------------ 读侧状态

    @staticmethod
    def _persona_dict(row: sqlite3.Row | None) -> dict:
        if row is None:
            return {"text": "", "updated_at": "", "source": ""}
        return {
            "text": str(row["text"] or ""),
            "updated_at": str(row["updated_at"] or ""),
            "source": str(row["source"] or ""),
        }

    @staticmethod
    def _policy_dict(row: sqlite3.Row) -> dict:
        return {
            "id": str(row["id"]),
            "text": str(row["text"]),
            "enabled": bool(row["enabled"]),
            "kind": str(row["kind"]),
            "source": str(row["source"]),
            "created_at": str(row["created_at"]),
            "updated_at": str(row["updated_at"]),
        }

    def _persona(self, conn: sqlite3.Connection, mode: str) -> dict:
        row = conn.execute(
            "SELECT text, updated_at, source FROM persona_current WHERE mode = ?", (mode,)
        ).fetchone()
        if row is None:  # 防御：种子行被外部删掉时退回 prompts 基线
            return {"text": prompts.system_prompt(mode), "updated_at": "", "source": "default"}
        return self._persona_dict(row)

    def _policies(self, conn: sqlite3.Connection, *, enabled_only: bool = False) -> list[dict]:
        sql = (
            "SELECT id, text, enabled, kind, source, created_at, updated_at "
            "FROM policy_current"
        )
        if enabled_only:
            sql += " WHERE enabled = 1"
        sql += " ORDER BY created_at, rowid"
        return [self._policy_dict(row) for row in conn.execute(sql).fetchall()]

    def _current_version_id(self, conn: sqlite3.Connection) -> int | None:
        row = conn.execute(
            "SELECT value FROM meta WHERE key = ?", (_CURRENT_VERSION_KEY,)
        ).fetchone()
        if row is None:
            return None
        try:
            return int(row["value"])
        except (TypeError, ValueError):
            return None

    # ------------------------------------------------------------------ 编译（Seam 1）

    @staticmethod
    def _skill_lines(skill_index: object) -> list[str]:
        """技能索引入参 → 稳定行列表；None / 空 表示不输出技能段（A7 传入）。"""
        if skill_index is None:
            return []
        items = skill_index if isinstance(skill_index, (list, tuple)) else [skill_index]
        lines: list[str] = []
        for item in items:
            text = " ".join(str(item or "").split())
            if text:
                lines.append(text)
        return lines

    @staticmethod
    def _compile_state(
        persona: dict,
        policies: list[dict],
        *,
        skill_index: object = None,
    ) -> str:
        """纯函数：Persona/Policy 状态 → 稳定注入文本（无日期/随机）。

        分段顺序按 spec 优先级：技能索引（A7，可选）> 规约 > Persona；
        空段整体省略（不输出空标题）。A7 的索引行自带 `- ` 项目符号，这里
        对已带项目符号的行不再重复加（既有输入无前缀，输出逐字不变）。
        """
        sections: list[str] = []
        skills = PromotionStore._skill_lines(skill_index)
        if skills:
            rendered = "\n".join(
                line if line.startswith("- ") else f"- {line}" for line in skills
            )
            sections.append(SKILL_SECTION + "\n" + rendered)
        if policies:
            sections.append(POLICY_SECTION + "\n" + "\n".join(f"- {p['text']}" for p in policies))
        if persona.get("text"):
            sections.append(PERSONA_SECTION + "\n" + str(persona["text"]))
        return "\n\n".join(sections)

    def compile_current(self, mode: str = DEFAULT_MODE, *, skill_index=None) -> str:
        """当前状态 → 注入文本（纯读、逐字稳定；A5 直接作为 system 前缀）。

        Policy 在前、Persona 在后；空 Policy 不输出空「规约」段；`skill_index`
        为 A7 预留的技能索引行（None 时省略技能段）。文本不含日期/随机量，
        同一状态任意次调用逐字一致（可命中厂商前缀缓存）。
        """
        target_mode = _mode(mode)
        with self._lock:
            conn = self._connect()
            persona = self._persona(conn, target_mode)
            policies = self._policies(conn, enabled_only=True)
        return self._compile_state(persona, policies, skill_index=skill_index)

    def compile_snapshot(self, mode: str = DEFAULT_MODE) -> dict:
        """当前状态快照：`{"version_id", "text", "persona", "policies"}`。

        `policies` 是**全量**当前 Policy（含停用项，各带 enabled），便于 UI/调试；
        编译文本只用启用项。
        """
        target_mode = _mode(mode)
        with self._lock:
            conn = self._connect()
            persona = self._persona(conn, target_mode)
            policies = self._policies(conn)
            version_id = self._current_version_id(conn)
        return {
            "version_id": version_id,
            "text": self._compile_state(
                persona, [policy for policy in policies if policy["enabled"]], skill_index=None
            ),
            "persona": persona["text"],
            "policies": policies,
        }

    def current_state(self) -> dict:
        """Persona / Policy / 当前版本（JSON 可序列化；`GET /api/current` 用）。"""
        with self._lock:
            conn = self._connect()
            persona = {
                mode: self._persona(conn, mode) for mode in MODES
            }
            policies = self._policies(conn)
            version_id = self._current_version_id(conn)
            compiled = {
                mode: self._compile_state(persona[mode], [p for p in policies if p["enabled"]])
                for mode in MODES
            }
        return {
            "current_version_id": version_id,
            "persona": persona,
            "policies": policies,
            "compiled": compiled,
        }

    # ------------------------------------------------------------------ 版本读取

    @staticmethod
    def _version_summary(reason: str, diff: dict, note: str | None) -> str:
        """版本列表的一句话摘要（截断；详情取 get_version）。"""
        added = diff.get("added_policies") or []
        removed = diff.get("removed_policies") or []
        changed = diff.get("changed_policies") or []
        parts: list[str] = []
        if reason == REASON_USER_ROLLBACK and diff.get("restored_from") is not None:
            parts.append(f"回退到版本 {diff['restored_from']}")
        if added:
            parts.append(f"新增 {len(added)} 条规约")
        if removed:
            parts.append(f"移除 {len(removed)} 条规约")
        if changed:
            parts.append(f"变更 {len(changed)} 条规约")
        if diff.get("persona_changes"):
            parts.append(f"Persona 修订 {len(diff['persona_changes'])} 处")
        if diff.get("toggled"):
            toggled = diff["toggled"]
            parts.append(f"规约 {'启用' if toggled.get('after') else '停用'}")
        skipped = diff.get("skipped") or []
        if skipped:
            parts.append(f"跳过 {len(skipped)} 项")
        if not parts:
            parts.append(note or reason)
        return _short("，".join(parts))

    @classmethod
    def _version_dict(cls, row: sqlite3.Row) -> dict:
        try:
            snapshot = json.loads(row["snapshot"] or "{}")
        except (TypeError, json.JSONDecodeError):
            snapshot = {}
        try:
            diff = json.loads(row["diff"] or "{}")
        except (TypeError, json.JSONDecodeError):
            diff = {}
        try:
            applied = json.loads(row["applied_candidate_ids"] or "[]")
        except (TypeError, json.JSONDecodeError):
            applied = []
        reason = str(row["reason"] or "")
        note = row["note"]
        return {
            "id": int(row["id"]),
            "created_at": str(row["created_at"] or ""),
            "reason": reason,
            "conversation_id": row["conversation_id"],
            "snapshot": snapshot,
            "diff": diff,
            "parent_version_id": row["parent_version_id"],
            "applied_candidate_ids": applied if isinstance(applied, list) else [],
            "note": note,
            "summary": cls._version_summary(reason, diff if isinstance(diff, dict) else {},
                                            None if note is None else str(note)),
        }

    def list_versions(self, limit: int = 20) -> list[dict]:
        """版本列表（最新在前；summary 截断，详情用 get_version）。"""
        try:
            effective = max(1, min(int(limit), MAX_VERSION_LIMIT))
        except (TypeError, ValueError):
            raise ValueError("limit 必须是整数") from None
        with self._lock:
            conn = self._connect()
            rows = conn.execute(
                "SELECT * FROM versions ORDER BY id DESC LIMIT ?", (effective,)
            ).fetchall()
        return [self._version_dict(row) for row in rows]

    def get_version(self, version_id: int) -> dict:
        """单个版本详情（snapshot/diff 已解析）；不存在抛 UnknownVersionError。"""
        if isinstance(version_id, bool) or not isinstance(version_id, int):
            raise ValueError("version_id 必须是整数")
        with self._lock:
            conn = self._connect()
            row = conn.execute("SELECT * FROM versions WHERE id = ?", (version_id,)).fetchone()
        if row is None:
            raise UnknownVersionError(f"版本不存在：{version_id}")
        return self._version_dict(row)

    # ------------------------------------------------------------------ 版本写入

    def _state_snapshot(self, conn: sqlite3.Connection) -> dict:
        """当前 Persona/Policy 全量状态（version.snapshot 的形状；可 JSON 序列化）。

        快照是**回退的唯一依据**：persona 两个 mode 的文本 + 全量 Policy 行。
        额外带 compiled 文本便于 UI/调试，不参与恢复逻辑。
        """
        persona = {mode: self._persona(conn, mode) for mode in MODES}
        policies = self._policies(conn)
        return {
            "persona": persona,
            "policies": policies,
            "compiled": {
                mode: self._compile_state(persona[mode], [p for p in policies if p["enabled"]])
                for mode in MODES
            },
        }

    def _append_version(
        self,
        conn: sqlite3.Connection,
        *,
        reason: str,
        conversation_id: str | None,
        diff: dict,
        applied_candidate_ids: list[int],
        note: str | None,
        snapshot: dict,
    ) -> int:
        """追加一个版本并移动 `current_version_id`（调用方负责事务）。"""
        parent = self._current_version_id(conn)
        stamp = _now_iso()
        cursor = conn.execute(
            "INSERT INTO versions (created_at, reason, conversation_id, snapshot, diff, "
            "parent_version_id, applied_candidate_ids, note) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                stamp,
                str(reason),
                None if conversation_id is None else str(conversation_id),
                json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")),
                json.dumps(diff, ensure_ascii=False, separators=(",", ":")),
                parent,
                json.dumps([int(item) for item in applied_candidate_ids]),
                note,
            ),
        )
        version_id = int(cursor.lastrowid)
        conn.execute(
            "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
            (_CURRENT_VERSION_KEY, str(version_id)),
        )
        for candidate_event_id in applied_candidate_ids:
            conn.execute(
                "INSERT OR REPLACE INTO candidate_promotions (candidate_event_id, version_id) "
                "VALUES (?, ?)",
                (int(candidate_event_id), version_id),
            )
        return version_id

    # ------------------------------------------------------------------ 晋升（Seam 3）

    def _pending_candidates(self, conn: sqlite3.Connection, store) -> list[tuple[int, dict, object]]:
        """尚未晋升的 candidate 事件 → `[(event_id, payload, Candidate | None)]`。

        Candidate 解析失败时保留 None（调用方记为 skipped，不阻塞其余候选）。
        按事件 id 升序（分类器写入顺序 = 用户反馈顺序）。
        """
        promoted = {
            int(row["candidate_event_id"])
            for row in conn.execute("SELECT candidate_event_id FROM candidate_promotions")
        }
        pending: list[tuple[int, dict, object]] = []
        for event in store.list_events(classifier.CANDIDATE_TYPE):
            event_id = int(event.get("id") or 0)
            if event_id in promoted:
                continue
            payload = event.get("payload")
            payload = payload if isinstance(payload, dict) else {}
            try:
                candidate = classifier.Candidate.from_payload(payload)
            except (TypeError, ValueError) as exc:
                print(
                    f"[promote] 跳过坏候选事件 #{event_id}：{exc}",
                    flush=True,
                )
                candidate = None
            pending.append((event_id, payload, candidate))
        return pending

    @staticmethod
    def _boundary_mode(mode: object) -> str | None:
        """边界 mode：合法才用，缺省返回 None（persona 修订落到 DEFAULT_MODE）。"""
        if mode is None:
            return None
        text = str(mode).strip()
        return text if text in MODES else None

    @staticmethod
    def _candidate_mode(payload: dict, boundary_mode: str | None) -> str:
        """Persona 修订的目标 mode：候选 payload.mode 优先，否则边界 mode。"""
        payload_mode = payload.get("mode")
        if isinstance(payload_mode, str) and payload_mode.strip() in MODES:
            return payload_mode.strip()
        return boundary_mode or DEFAULT_MODE

    def _ensure_baseline_version(self, conn: sqlite3.Connection, before_state: dict) -> int | None:
        """首次晋升前追加 `initial` 基线版本（当前状态即种子 Persona/无 Policy）。

        票面验收要求「首次晋升后 rollback() 就能去掉新规则」，而 `rollback()`
        回退到当前版本的 parent；没有基线版本时首个晋升版本没有上一版。基线
        版本只在**确实产生变更**的首次晋升时追加，不会因为空晋升制造版本。
        """
        if self._current_version_id(conn) is not None:
            return None
        return self._append_version(
            conn,
            reason=REASON_INITIAL,
            conversation_id=None,
            diff={
                "added_policies": [],
                "removed_policies": [],
                "changed_policies": [],
                "persona_changes": [],
                "skipped": [],
                "initial": True,
            },
            applied_candidate_ids=[],
            note="初始状态（首次晋升前的基线）",
            snapshot=before_state,
        )

    def promote(
        self,
        reason: str,
        *,
        conversation_id: str | None = None,
        store=None,
        llm=None,
        mode: str | None = None,
        implicit_only: bool = False,
    ) -> dict:
        """**会话边界**晋升：分类待处理信号 → 应用未晋升候选 → 追加版本。

        幂等：同一候选只应用一次（`candidate_promotions`）；没有任何实际变更时
        **不追加版本**，返回 `{"changed": False, ...}`。`store` 是 A1
        `EventStore`（读 candidate 事件、供 `classifier.classify_pending` 写候选），
        必须与晋升库是同一个 SQLite 文件。`llm` 只用于无属性有文本信号的分类
        （显式否定不调模型）。`mode` 是边界会话 mode（归档会话 / 当前对话），
        仅影响 Persona 修订；Policy 是全局的。

        **隐式阈值**（ADR-0002）：`guessed=True` 的候选（LLM 从文本猜属性，
        用户没点属性）同一 facet 累计 ≥ `IMPLICIT_MIN_HITS`（2）条才应用，
        不足的保留 pending（`skipped.reason="below_implicit_threshold"`）；
        显式否定（`guessed=False`）不设阈值、立即应用。`implicit_only=True`
        只处理隐式候选，显式候选原样留 pending（`reason="awaiting_boundary"`），
        供 `voice_app.chat` 每轮做「判断器认定」边界调用。

        返回：`{changed, reason, version_id, candidates, applied_candidate_ids,
        skipped, diff}`。`skipped` 记录阈值未到 / 边界未到 / `tts_config` /
        `fact_record` 等**不自动应用**的候选（见模块 docstring）。
        """
        if store is None:
            raise ValueError("promote 需要 A1 EventStore（读 candidate 事件）")
        if not hasattr(store, "list_events"):
            raise ValueError("promote 的 store 必须是 A1 EventStore")
        boundary = self._boundary_mode(mode)
        normalized_reason = " ".join(str(reason or "").split()) or "boundary"

        with self._lock:
            conn = self._connect()
            # ① 边界分类（幂等；分类是旁路，失败只告警、继续处理已有候选）
            snapshot = self._state_snapshot(conn)
            classify_snapshot = {
                "persona": snapshot["persona"][DEFAULT_MODE]["text"],
                "policy": [p["text"] for p in snapshot["policies"] if p["enabled"]],
            }
            try:
                classifier.classify_pending(store, snapshot=classify_snapshot, llm=llm)
            except Exception as exc:  # noqa: BLE001 - 分类旁路不阻塞晋升
                print(
                    f"[promote] 边界分类失败（继续晋升已有候选）：{type(exc).__name__}: {exc}",
                    flush=True,
                )

            # ② 读取尚未晋升的候选
            pending = self._pending_candidates(conn, store)

            # ②b 隐式阈值：同一 facet 的 guessed 候选计数（ADR-0002）
            guessed_counts: dict[str, int] = {}
            for _event_id, _payload, _candidate in pending:
                if _candidate is not None and _candidate.guessed:
                    guessed_counts[_candidate.facet] = guessed_counts.get(_candidate.facet, 0) + 1

            # ③ 应用候选（Policy 新增 / Persona 追加；其他类型记录 skipped）
            stamp = _now_iso()
            added: list[dict] = []
            persona_changes: list[dict] = []
            skipped: list[dict] = []
            applied: list[int] = []
            with conn:
                for event_id, payload, candidate in pending:
                    if candidate is None:
                        skipped.append(
                            {"candidate_event_id": event_id, "facet": "", "kind": "",
                             "reason": "invalid_payload"}
                        )
                        continue
                    if implicit_only and not candidate.guessed:
                        # 「判断器认定」边界只处理隐式候选；显式候选等归档/上下文边界。
                        skipped.append(
                            {"candidate_event_id": event_id, "facet": candidate.facet,
                             "kind": candidate.kind, "target": candidate.target,
                             "reason": "awaiting_boundary"}
                        )
                        continue
                    if candidate.guessed and guessed_counts.get(candidate.facet, 0) < IMPLICIT_MIN_HITS:
                        # 隐式信号阈值未到：不晋升、写回 pending（不写 candidate_promotions），
                        # 等下一次边界累计到 ≥2 条同 facet 候选再应用。
                        skipped.append(
                            {"candidate_event_id": event_id, "facet": candidate.facet,
                             "kind": candidate.kind, "target": candidate.target,
                             "reason": "below_implicit_threshold",
                             "facet_hits": guessed_counts.get(candidate.facet, 0),
                             "required_hits": IMPLICIT_MIN_HITS}
                        )
                        continue
                    text = candidate.suggested_text.strip()
                    if candidate.target == "policy" and candidate.kind in _CANDIDATE_POLICY_KINDS:
                        if not text:
                            skipped.append(
                                {"candidate_event_id": event_id, "facet": candidate.facet,
                                 "kind": candidate.kind, "reason": "empty_text"}
                            )
                            continue
                        kind = _CANDIDATE_POLICY_KINDS[candidate.kind]
                        existing = conn.execute(
                            "SELECT id FROM policy_current WHERE text = ?", (text,)
                        ).fetchone()
                        if existing is not None:
                            skipped.append(
                                {"candidate_event_id": event_id, "facet": candidate.facet,
                                 "kind": candidate.kind, "reason": "duplicate_policy"}
                            )
                            continue
                        policy_id = _policy_id(text)
                        source = f"candidate:{event_id}"
                        conn.execute(
                            "INSERT OR REPLACE INTO policy_current "
                            "(id, text, enabled, kind, source, created_at, updated_at) "
                            "VALUES (?, ?, 1, ?, ?, ?, ?)",
                            (policy_id, text, kind, source, stamp, stamp),
                        )
                        added.append(
                            {"id": policy_id, "text": text, "kind": kind, "source": source}
                        )
                        applied.append(event_id)
                    elif candidate.target == "persona" and candidate.kind == "persona_revision":
                        if not text:
                            skipped.append(
                                {"candidate_event_id": event_id, "facet": candidate.facet,
                                 "kind": candidate.kind, "reason": "empty_text"}
                            )
                            continue
                        target_mode = self._candidate_mode(payload, boundary)
                        before = self._persona(conn, target_mode)["text"]
                        if text in before:
                            skipped.append(
                                {"candidate_event_id": event_id, "facet": candidate.facet,
                                 "kind": candidate.kind, "reason": "duplicate_persona"}
                            )
                            continue
                        after = f"{before}\n\n{text}" if before.strip() else text
                        conn.execute(
                            "UPDATE persona_current SET text = ?, updated_at = ?, source = ? "
                            "WHERE mode = ?",
                            (after, stamp, f"candidate:{event_id}", target_mode),
                        )
                        persona_changes.append(
                            {"mode": target_mode, "added": text, "before_chars": len(before)}
                        )
                        applied.append(event_id)
                    else:
                        skipped.append(
                            {
                                "candidate_event_id": event_id,
                                "facet": candidate.facet,
                                "kind": candidate.kind,
                                "target": candidate.target,
                                "reason": "not_auto_applied",
                            }
                        )

                # ④ 无实际变更：不追加版本（幂等边界）
                if not added and not persona_changes:
                    return {
                        "changed": False,
                        "reason": normalized_reason,
                        "version_id": None,
                        "candidates": len(pending),
                        "applied_candidate_ids": [],
                        "skipped": skipped,
                        "diff": None,
                    }

                # ⑤ 首次晋升先追加基线版本（初始 Persona/无 Policy），
                #    否则首次晋升后 rollback() 没有「上一版」可回退。
                self._ensure_baseline_version(conn, snapshot)

                # ⑥ 追加版本（snapshot = 晋升后的全量状态；diff = 变更 + skipped）
                after_state = self._state_snapshot(conn)
                diff = {
                    "added_policies": added,
                    "removed_policies": [],
                    "changed_policies": [],
                    "persona_changes": persona_changes,
                    "skipped": skipped,
                }
                version_id = self._append_version(
                    conn,
                    reason=normalized_reason,
                    conversation_id=conversation_id,
                    diff=diff,
                    applied_candidate_ids=applied,
                    note=None,
                    snapshot=after_state,
                )
            return {
                "changed": True,
                "reason": normalized_reason,
                "version_id": version_id,
                "candidates": len(pending),
                "applied_candidate_ids": applied,
                "skipped": skipped,
                "diff": diff,
            }

    # ------------------------------------------------------------------ 用户操作

    def set_policy_enabled(self, policy_id: object, enabled: object) -> dict:
        """用户操作：单条 Policy 停用/启用（显式 bool 校验；立即反映到编译）。

        状态真的变化才追加版本（reason=`user_toggle`，diff 记录前后值）；
        相同值重复操作是 no-op（不制造版本噪音）。未知 Policy 抛
        `UnknownPolicyError`（HTTP 404），非布尔 enabled 抛 ValueError（400）。
        """
        if not isinstance(enabled, bool):
            raise ValueError("enabled 必须是布尔值")
        wanted_id = str(policy_id or "").strip()
        if not wanted_id:
            raise ValueError("policy_id 不能为空")
        with self._lock:
            conn = self._connect()
            row = conn.execute(
                "SELECT id, text, enabled, kind, source, created_at, updated_at "
                "FROM policy_current WHERE id = ?",
                (wanted_id,),
            ).fetchone()
            if row is None:
                raise UnknownPolicyError(f"规约不存在：{wanted_id}")
            current = self._policy_dict(row)
            if current["enabled"] == enabled:
                return {"changed": False, "version_id": None, "policy": current}
            with conn:
                stamp = _now_iso()
                conn.execute(
                    "UPDATE policy_current SET enabled = ?, updated_at = ? WHERE id = ?",
                    (1 if enabled else 0, stamp, wanted_id),
                )
                updated = conn.execute(
                    "SELECT id, text, enabled, kind, source, created_at, updated_at "
                    "FROM policy_current WHERE id = ?",
                    (wanted_id,),
                ).fetchone()
                diff = {
                    "added_policies": [],
                    "removed_policies": [],
                    "changed_policies": [
                        {
                            "id": wanted_id,
                            "before": {"enabled": current["enabled"]},
                            "after": {"enabled": enabled},
                        }
                    ],
                    "persona_changes": [],
                    "skipped": [],
                    "toggled": {"id": wanted_id, "before": current["enabled"], "after": enabled},
                }
                version_id = self._append_version(
                    conn,
                    reason=REASON_USER_TOGGLE,
                    conversation_id=None,
                    diff=diff,
                    applied_candidate_ids=[],
                    note=None,
                    snapshot=self._state_snapshot(conn),
                )
            return {
                "changed": True,
                "version_id": version_id,
                "policy": self._policy_dict(updated),
            }

    @staticmethod
    def _diff_states(before: dict, after: dict) -> dict:
        """两个状态快照 → 变更 diff（回退版本用；Policy 按 id 比对）。"""
        before_policies = {policy["id"]: policy for policy in before.get("policies", [])}
        after_policies = {policy["id"]: policy for policy in after.get("policies", [])}
        added = [after_policies[pid] for pid in after_policies if pid not in before_policies]
        removed = [before_policies[pid] for pid in before_policies if pid not in after_policies]
        changed = [
            {
                "id": pid,
                "before": {"enabled": before_policies[pid]["enabled"]},
                "after": {"enabled": after_policies[pid]["enabled"]},
            }
            for pid in after_policies
            if pid in before_policies
            and before_policies[pid]["enabled"] != after_policies[pid]["enabled"]
        ]
        persona_changes = [
            {
                "mode": mode,
                "before_chars": len(before["persona"].get(mode, {}).get("text", "")),
                "after_chars": len(after["persona"].get(mode, {}).get("text", "")),
            }
            for mode in MODES
            if before["persona"].get(mode, {}).get("text")
            != after["persona"].get(mode, {}).get("text")
        ]
        return {
            "added_policies": added,
            "removed_policies": removed,
            "changed_policies": changed,
            "persona_changes": persona_changes,
            "skipped": [],
        }

    def rollback(self, version_id: int | None = None) -> dict:
        """用户显式回退：恢复目标版本的 Persona/Policy，并**追加**一个新版本。

        `version_id=None` 回退到当前版本的 `parent_version_id`（上一版）；显式
        给 id 时回退到任意历史版本。恢复后追加 reason=`user_rollback` 的版本
        （note 指回目标版本），`current_version_id` 指向新版本。**没有任何自动
        回退路径**——只有本方法（经用户 HTTP 路由）能触发回退。

        返回恢复后的快照：`{changed, version_id, restored_from,
        previous_version_id, snapshot}`。无版本/已是最早版本抛 `NoVersionError`，
        目标不存在抛 `UnknownVersionError`（均 HTTP 404）。
        """
        if version_id is not None and (isinstance(version_id, bool)
                                       or not isinstance(version_id, int)):
            raise ValueError("version_id 必须是整数或 null")
        with self._lock:
            conn = self._connect()
            current_id = self._current_version_id(conn)
            if version_id is None:
                if current_id is None:
                    raise NoVersionError("还没有可回退的版本")
                current_row = conn.execute(
                    "SELECT parent_version_id FROM versions WHERE id = ?", (current_id,)
                ).fetchone()
                target_id = current_row["parent_version_id"] if current_row else None
                if target_id is None:
                    raise NoVersionError("已是最早版本，没有可回退的上一版")
            else:
                target_id = int(version_id)
            target_row = conn.execute(
                "SELECT * FROM versions WHERE id = ?", (target_id,)
            ).fetchone()
            if target_row is None:
                raise UnknownVersionError(f"版本不存在：{target_id}")
            target = self._version_dict(target_row)
            target_snapshot = target["snapshot"] if isinstance(target["snapshot"], dict) else {}
            target_persona = target_snapshot.get("persona") or {}
            target_policies = target_snapshot.get("policies") or []
            if not isinstance(target_policies, list):
                target_policies = []
            before = self._state_snapshot(conn)
            stamp = _now_iso()
            with conn:
                for mode in MODES:
                    source_persona = target_persona.get(mode) if isinstance(target_persona, dict) else None
                    text = str((source_persona or {}).get("text") or "") or prompts.system_prompt(mode)
                    source = str((source_persona or {}).get("source") or "default")
                    conn.execute(
                        "UPDATE persona_current SET text = ?, source = ?, updated_at = ? "
                        "WHERE mode = ?",
                        (text, source, stamp, mode),
                    )
                conn.execute("DELETE FROM policy_current")
                for policy in target_policies:
                    if not isinstance(policy, dict) or not policy.get("id") or not policy.get("text"):
                        continue
                    conn.execute(
                        "INSERT OR REPLACE INTO policy_current "
                        "(id, text, enabled, kind, source, created_at, updated_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (
                            str(policy["id"]),
                            str(policy["text"]),
                            1 if policy.get("enabled", True) else 0,
                            str(policy.get("kind") or POLICY_KIND),
                            str(policy.get("source") or "rollback"),
                            str(policy.get("created_at") or stamp),
                            str(policy.get("updated_at") or stamp),
                        ),
                    )
                after = self._state_snapshot(conn)
                diff = self._diff_states(before, after)
                diff["restored_from"] = target_id
                version_id_new = self._append_version(
                    conn,
                    reason=REASON_USER_ROLLBACK,
                    conversation_id=target["conversation_id"],
                    diff=diff,
                    applied_candidate_ids=[],
                    note=f"回退到版本 {target_id}",
                    snapshot=after,
                )
            return {
                "changed": True,
                "version_id": version_id_new,
                "restored_from": target_id,
                "previous_version_id": current_id,
                "snapshot": {
                    "version_id": version_id_new,
                    "text": self._compile_state(
                        after["persona"][DEFAULT_MODE],
                        [policy for policy in after["policies"] if policy["enabled"]],
                    ),
                    "persona": after["persona"][DEFAULT_MODE]["text"],
                    "policies": after["policies"],
                },
            }
