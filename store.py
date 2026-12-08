"""本地会话存储：JSON 文件、活跃/归档、上限与自动清理。

目录：
    data/chats/<id>.json      活跃（最多 30）
    data/archive/<id>.json    归档（最多 100；新归档时自动删最旧）

规则（按用户确认）：
- 单会话文件 ≤ 1MB；到上限禁止追加，提示归档并新开。
- 活跃到 30 条：不自动删除，新建返回 409，由前端提示归档/删除。
- 归档到 100 条：新归档发生时自动删除最旧归档。
- 活跃会话永不被自动删除。

消息字段：本模块只追加/读写 `dict`，不解释业务字段；assistant 消息可带
可选 `usage`（归一化 tokens：`{prompt_tokens, completion_tokens,
total_tokens, cache_hit_tokens?}`，字段缺失不产出该键；见
docs/spec/llm-providers.md 与 docs/design/user-signals.md「额度显示」），
无 usage 时消息里没有该字段。JSON 透传，不改结构。
"""

from __future__ import annotations

import json
import math
import os
import re
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from paths import ARCHIVE_DIR, CHATS_DIR, ensure_dirs

MAX_ACTIVE = 30
MAX_ARCHIVE = 100
MAX_CHAT_BYTES = 1024 * 1024
ID_RE = re.compile(r"^[0-9a-f]{32}$")
TZ = timezone(timedelta(hours=8))


class StoreError(RuntimeError):
    status = 500


class ChatNotFound(StoreError):
    status = 404


class ChatLimit(StoreError):
    status = 409


class ChatFull(StoreError):
    status = 413


def now_iso() -> str:
    return datetime.now(TZ).isoformat(timespec="seconds")


def _title_from(text: str) -> str:
    line = " ".join(str(text or "").split()).strip()
    if not line:
        return "新对话"
    return line[:24]


class ConversationStore:
    def __init__(self, active_dir: Path = CHATS_DIR, archive_dir: Path = ARCHIVE_DIR) -> None:
        ensure_dirs()
        self.active_dir = Path(active_dir)
        self.archive_dir = Path(archive_dir)
        self.active_dir.mkdir(parents=True, exist_ok=True)
        self.archive_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ 基础

    def _dir(self, archived: bool) -> Path:
        return self.archive_dir if archived else self.active_dir

    def _path(self, chat_id: str, archived: bool) -> Path:
        if not ID_RE.match(chat_id or ""):
            raise ChatNotFound("会话 id 不合法")
        return self._dir(archived) / f"{chat_id}.json"

    def _load(self, chat_id: str, archived: bool) -> dict:
        path = self._path(chat_id, archived)
        if not path.exists():
            raise ChatNotFound("会话不存在")
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise StoreError(f"读取会话失败：{exc}") from exc
        if not isinstance(data, dict) or not isinstance(data.get("messages"), list):
            raise StoreError("会话文件格式异常")
        return data

    def _write(self, data: dict, archived: bool) -> int:
        chat_id = str(data.get("id") or "")
        path = self._path(chat_id, archived)
        payload = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
        if len(payload) > MAX_CHAT_BYTES:
            raise ChatFull(f"单会话已达 {MAX_CHAT_BYTES // 1024}KB 上限，请归档并新开")
        tmp = self._dir(archived) / f".{chat_id}.{uuid.uuid4().hex[:6]}.tmp"
        try:
            tmp.write_bytes(payload)
            os.replace(tmp, path)
        finally:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
        return len(payload)

    def _meta(self, path: Path) -> dict:
        data = json.loads(path.read_text(encoding="utf-8"))
        messages = data.get("messages") or []
        return {
            "id": data.get("id"),
            "title": data.get("title") or "新对话",
            "mode": data.get("mode") or "general",
            "created_at": data.get("created_at"),
            "updated_at": data.get("updated_at"),
            "message_count": len(messages),
            "bytes": path.stat().st_size,
        }

    # ------------------------------------------------------------------ 查询

    def list(self, archived: bool = False) -> dict:
        with self._lock:
            items = []
            for path in self._dir(archived).glob("*.json"):
                try:
                    items.append(self._meta(path))
                except (OSError, json.JSONDecodeError):
                    continue
            items.sort(key=lambda x: str(x.get("updated_at") or ""), reverse=True)
            return {
                "items": items,
                "stats": self.stats(),
                "limits": {
                    "active": MAX_ACTIVE,
                    "archive": MAX_ARCHIVE,
                    "bytes": MAX_CHAT_BYTES,
                },
            }

    def stats(self) -> dict:
        active = list(self.active_dir.glob("*.json"))
        archive = list(self.archive_dir.glob("*.json"))
        return {
            "active": len(active),
            "archive": len(archive),
            "active_bytes": sum(p.stat().st_size for p in active),
            "archive_bytes": sum(p.stat().st_size for p in archive),
            "limits": {
                "active": MAX_ACTIVE,
                "archive": MAX_ARCHIVE,
                "bytes": MAX_CHAT_BYTES,
            },
        }

    def get(self, chat_id: str, archived: bool = False) -> dict:
        with self._lock:
            return self._load(chat_id, archived)

    # ------------------------------------------------------------------ 写入

    def create(self, mode: str = "general", title: str = "新对话") -> dict:
        with self._lock:
            active = list(self.active_dir.glob("*.json"))
            if len(active) >= MAX_ACTIVE:
                raise ChatLimit(f"活跃对话已达 {MAX_ACTIVE} 条，请先归档或删除")
            chat_id = uuid.uuid4().hex
            stamp = now_iso()
            data = {
                "id": chat_id,
                "title": title or "新对话",
                "mode": mode if mode in ("general", "companion") else "general",
                "created_at": stamp,
                "updated_at": stamp,
                "messages": [],
            }
            self._write(data, archived=False)
            return data

    def append_turns(self, chat_id: str, user: dict, assistant: dict) -> dict:
        with self._lock:
            data = self._load(chat_id, archived=False)
            messages = data.setdefault("messages", [])
            messages.append(user)
            messages.append(assistant)
            if data.get("title") in (None, "", "新对话"):
                data["title"] = _title_from(user.get("text", ""))
            data["updated_at"] = now_iso()
            self._write(data, archived=False)
            return data

    def replace_turns(self, chat_id: str, index: int, assistant: dict) -> dict:
        """就地替换一条 assistant 消息（重新生成），**不追加** user、不改消息条数。

        design §事件与候选：重新生成按就地替换处理，新回答顶掉旧回答，负信号
        绑定在被顶掉的那条上（事件侧只追加、保留 `replaces` 指向旧回答）。

        - `index` 是 `messages` 的 0-based 下标，必须指向 assistant；越界 / 不是
          assistant → `ChatNotFound`（HTTP 404）；非整数（含 bool）或 assistant
          不是 dict → `ValueError`（HTTP 400）。
        - `created_at` 默认**保留**被替换回答的时间：重新生成不改变「这一轮发生
          在何时」；调用方显式给 `created_at` 时用调用方的值。
        - 单次 JSON 重写（临时文件 + `os.replace`）保证原子性；只改这一条消息，
          标题与其它消息不动，`updated_at` 刷新为当前时间。
        """
        if isinstance(index, bool) or not isinstance(index, int):
            raise ValueError("index 必须是整数")
        if not isinstance(assistant, dict):
            raise ValueError("assistant 必须是 dict")
        message = dict(assistant)
        message["role"] = "assistant"
        with self._lock:
            data = self._load(chat_id, archived=False)
            messages = data.get("messages") or []
            if not 0 <= index < len(messages):
                raise ChatNotFound("回答不存在")
            previous = messages[index]
            if not isinstance(previous, dict) or previous.get("role") != "assistant":
                raise ChatNotFound("回答不存在")
            if not message.get("created_at"):
                message["created_at"] = previous.get("created_at") or now_iso()
            messages[index] = message
            data["updated_at"] = now_iso()
            self._write(data, archived=False)
            return data

    def get_response(self, chat_id: str, response_id: str) -> dict:
        with self._lock:
            data = self._load(chat_id, archived=False)
            for message in data["messages"]:
                if message.get("role") == "assistant" and message.get("response_id") == response_id:
                    return message
            raise ChatNotFound("回复不存在或不属于此会话")

    def mark_playback_interrupted(self, chat_id: str, response_id: str, turn_id: str, details: dict) -> dict:
        """Idempotently mark exactly one stored assistant; never trim its text."""
        try:
            position = float(details.get("position_s", 0))
            duration = details.get("duration_s")
            duration = None if duration is None else float(duration)
        except (TypeError, ValueError):
            raise ValueError("播放进度无效") from None
        if not math.isfinite(position) or position < 0 or (duration is not None and (not math.isfinite(duration) or duration < 0 or position > duration+1)):
            raise ValueError("播放进度无效")
        reason = details.get("reason")
        if reason not in ("user_speech", "speech_before_playback"):
            raise ValueError("未知插话原因")
        timing = {}
        for name in ("client_received_ms", "pause_issued_ms", "audio_onset_ms", "confirmed_audio_ms"):
            value = details.get(name)
            if value is not None:
                try:
                    value = float(value)
                except (TypeError, ValueError):
                    raise ValueError("插话时钟无效") from None
                if not math.isfinite(value) or value < 0:
                    raise ValueError("插话时钟无效")
            timing[name] = value
        with self._lock:
            data = self._load(chat_id, archived=False)
            message = next((m for m in data["messages"] if m.get("role") == "assistant" and m.get("response_id") == response_id), None)
            if message is None:
                raise ChatNotFound("回复不存在或不属于此会话")
            previous = message.get("playback")
            if previous and previous.get("status") == "interrupted":
                if previous.get("interrupting_turn_id") != turn_id:
                    raise ChatLimit("回复已被另一个话轮标记")
                return previous
            message["playback"] = dict(status="interrupted", response_id=response_id,
                interrupting_turn_id=turn_id, position_s=position, duration_s=duration,
                reason=reason, run_id=str(details.get("run_id") or "")[:80],
                recorded_at=now_iso(), **timing)
            data["updated_at"] = now_iso()
            self._write(data, archived=False)
            return message["playback"]

    def capacity_guard(self, chat_id: str, incoming_bytes: int = 24000) -> None:
        """在调用模型前做一次粗略容量检查，避免生成完才发现无法保存。"""
        with self._lock:
            path = self._path(chat_id, archived=False)
            if not path.exists():
                raise ChatNotFound("会话不存在")
            if path.stat().st_size + max(0, incoming_bytes) > MAX_CHAT_BYTES:
                raise ChatFull(f"单会话已达 {MAX_CHAT_BYTES // 1024}KB 上限，请归档并新开")

    def rename(self, chat_id: str, title: str) -> dict:
        with self._lock:
            data = self._load(chat_id, archived=False)
            data["title"] = _title_from(title)
            data["updated_at"] = now_iso()
            self._write(data, archived=False)
            return data

    def delete(self, chat_id: str) -> dict:
        with self._lock:
            removed = []
            for archived in (False, True):
                path = self._path(chat_id, archived)
                if path.exists():
                    path.unlink()
                    removed.append("archive" if archived else "active")
            if not removed:
                raise ChatNotFound("会话不存在")
            return {"id": chat_id, "removed": removed, "stats": self.stats()}

    # ------------------------------------------------------------------ 归档

    def archive(self, chat_id: str) -> dict:
        with self._lock:
            data = self._load(chat_id, archived=False)
            self._dir(True).mkdir(parents=True, exist_ok=True)

            archived = sorted(
                self.archive_dir.glob("*.json"),
                key=lambda p: p.stat().st_mtime,
            )
            purged: list[str] = []
            while len(archived) >= MAX_ARCHIVE:
                oldest = archived.pop(0)
                try:
                    purged.append(oldest.stem)
                    oldest.unlink()
                except OSError:
                    break

            data["archived_at"] = now_iso()
            data["updated_at"] = data.get("updated_at") or now_iso()
            # 先写归档，再删活跃，避免中途丢失
            target = self.archive_dir / f"{chat_id}.json"
            payload = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
            tmp = self.archive_dir / f".{chat_id}.{uuid.uuid4().hex[:6]}.tmp"
            try:
                tmp.write_bytes(payload)
                os.replace(tmp, target)
            finally:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
            self._path(chat_id, archived=False).unlink(missing_ok=True)
            return {
                "id": chat_id,
                "purged": purged,
                "stats": self.stats(),
                "limits": {"active": MAX_ACTIVE, "archive": MAX_ARCHIVE},
            }

    def restore(self, chat_id: str) -> dict:
        with self._lock:
            data = self._load(chat_id, archived=True)
            if len(list(self.active_dir.glob("*.json"))) >= MAX_ACTIVE:
                raise ChatLimit(f"活跃对话已达 {MAX_ACTIVE} 条，请先归档或删除")
            data.pop("archived_at", None)
            data["updated_at"] = now_iso()
            self._write(data, archived=False)
            self._path(chat_id, archived=True).unlink(missing_ok=True)
            return {"id": chat_id, "stats": self.stats()}
