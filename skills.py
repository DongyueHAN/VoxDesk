"""技能库（A7）：索引常驻、正文按需取用。

**Skill**（GLOSSARY）= 一类任务的程序性做法，带触发条件与步骤。常驻的只有它的
名字与一句话说明（进 Compile 的 system 前缀）；正文（步骤）由模型在任务匹配
索引时经 `read_skill` 工具按需取用——正文不进入 system 前缀，省上下文。

文件格式（`data/skills/<slug>.md`，UTF-8，Markdown；用户内容、gitignored）::

    # 技能名
    一句话说明（标题后第一条非空、非标题行；超过 80 字截断）

    ## 步骤
    1. ...
    2. ...

- 第一个 `# 标题` 行是技能名；没有标题时用文件名 stem（`<slug>`）；
- 标题后第一条非空、非标题行 = 一句话说明（summary）；
- 其余内容（说明之后的全部行，去掉首尾空行）是正文（body）；
- 空文件 / 非 UTF-8 / 读失败：**跳过并打印记录**，不崩（技能目录是用户
  内容，坏一个文件不能拖垮整个技能库）；
- 只扫描目录第一层的 `*.md`（M1 不做嵌套目录 / 市场化分发，见 spec Out of scope）。

缓存：按「mtime + size」缓存每个文件的解析结果；每次读取重新 stat 目录，所以
**新增 / 修改 / 删除技能文件后，下一次 `skills()` / `index_lines()` / `read_body()`
自动刷新**（票面验收：新增一个技能文件后模型能按需取到正文）。`reload()` 清空
缓存强制重扫（同一 mtime/size 内容被外部改写的逃生口）。
线程安全：读路径持 `RLock`（Web 服务端多线程 chat 会并发读索引）。

索引行格式是 `- 名称：一句话说明`（没有说明时只有 `- 名称`）。`promote` 的
Compile 会给每一行加 `- ` 前缀，所以 A7 的索引行以 `- ` 开头；`promote._compile_state`
对已有 `- ` 前缀的行不再重复加（A7 的兼容扩展，既有输入输出逐字不变），避免
编译文本出现 `- - 名称`。

正文按需的唯一入口是工具 `read_skill`：`SkillsToolExecutor(inner, skills)` 在
既有 `ToolExecutor` 上组合出该工具（schema = `prompts.SKILL_TOOL`，与 A6
`RecallToolExecutor` 同一组合范式）；组合根把它包在 recall 工具外面
（顺序：search + recall + skill）。工具结果是数据（role=tool 消息），不是
指令；未知技能回填诚实错误文本（列出可用技能），异常不抛穿。
"""

from __future__ import annotations

import re
import threading
from pathlib import Path

import paths
from prompts import SKILL_TOOL

SKILL_FILE_GLOB = "*.md"
"""技能目录里参与扫描的文件（第一层 Markdown）。"""

SKILL_SUMMARY_CHARS = 80
"""一句话说明的截断长度（`skills()` 的 summary）。"""

BODY_CHARS = 6000
"""`read_body()` 默认的正文长度上限（超出截断并置 `truncated=True`）。"""

_BULLET_PREFIX = "- "
"""索引行的项目符号；Compile 对已有该前缀的行不再重复加。"""

_H1_RE = re.compile(r"^#\s+(\S.*)$")
"""文件里第一个 H1 行（技能名）；`##` 等子标题不算。"""

_HEADING_RE = re.compile(r"^#{1,6}\s")
"""任意 Markdown 标题行；找一句话说明时要跳过。"""

_LIST_MARKER_RE = re.compile(r"^[-*+]\s+")
"""一句话说明前可能有的列表符号（`- 说明`）；渲染索引时去掉。"""


def _squeeze(text: object) -> str:
    """压缩空白成单行（名称/说明都是一句话）。"""
    return " ".join(str(text or "").split())


def _short(text: str, limit: int = SKILL_SUMMARY_CHARS) -> str:
    """截断到 ≤limit 字（超长时末尾用 `…`）。"""
    squeezed = _squeeze(text)
    if len(squeezed) <= limit:
        return squeezed
    return squeezed[: limit - 1] + "…"


def parse_skill_text(text: str, *, stem: str = "") -> dict | None:
    """Markdown 文本 → `{name, summary, body}`；空文件返回 None（不崩）。

    `stem` 是没有 H1 标题时的名称兜底（文件名 stem）。纯函数，不读盘，
    测试/组合都从这里取解析口径。
    """
    content = str(text or "")
    if not content.strip():
        return None
    raw_lines = content.splitlines()
    name = ""
    title_index = -1
    for index, raw_line in enumerate(raw_lines):
        match = _H1_RE.match(raw_line.strip())
        if match:
            name = _squeeze(match.group(1))
            title_index = index
            break
    if not name:
        name = _squeeze(stem)
    content_start = title_index + 1 if title_index >= 0 else 0
    body_start = content_start
    summary = ""
    for index in range(content_start, len(raw_lines)):
        line = raw_lines[index].strip()
        if not line or _HEADING_RE.match(line):
            continue
        summary = _short(_LIST_MARKER_RE.sub("", line))
        body_start = index + 1
        break
    body_lines = raw_lines[body_start:]
    while body_lines and not body_lines[0].strip():
        body_lines.pop(0)
    while body_lines and not body_lines[-1].strip():
        body_lines.pop()
    body = "\n".join(line.rstrip() for line in body_lines)
    return {"name": name, "summary": summary, "body": body}


class SkillStore:
    """技能目录的读侧（索引/正文/缓存）；目录可注入，默认 `paths.SKILLS_DIR`。

    构造只记路径（默认 `paths.SKILLS_DIR`），不建目录、不写盘、不扫描；
    目录不存在时 `skills()` 返回 []。
    """

    def __init__(self, skills_dir: str | Path | None = None) -> None:
        self._skills_dir = Path(skills_dir) if skills_dir is not None else paths.SKILLS_DIR
        self._lock = threading.RLock()
        self._cache: dict[str, dict] = {}
        """path(str) → {mtime_ns, size, entry: {name,summary,path,mtime}, body}。"""

    # ------------------------------------------------------------------ 生命周期

    def _target_dir(self) -> Path:
        return self._skills_dir

    def reload(self) -> None:
        """清空解析缓存，下一次读取强制重扫目录（同一 mtime/size 改写的逃生口）。"""
        with self._lock:
            self._cache.clear()

    # ------------------------------------------------------------------ 扫描/缓存

    def _scan_locked(self) -> list[dict]:
        """重建目录快照（未变文件复用缓存解析结果）；调用方必须已持锁。"""
        directory = self._target_dir()
        if not directory.is_dir():
            self._cache.clear()
            return []
        try:
            candidates = sorted(directory.glob(SKILL_FILE_GLOB))
        except OSError as exc:  # 目录不可读（权限等）：按无技能处理，不崩
            print(
                f"[skills] 技能目录不可读（按无技能处理）：{directory}："
                f"{type(exc).__name__}: {exc}",
                flush=True,
            )
            self._cache.clear()
            return []

        fresh: dict[str, dict] = {}
        entries: list[dict] = []
        for path in candidates:
            if not path.is_file():
                continue
            target = str(path)
            try:
                stat = path.stat()
            except OSError as exc:
                print(
                    f"[skills] 跳过技能文件（无法 stat）：{path}："
                    f"{type(exc).__name__}: {exc}",
                    flush=True,
                )
                continue
            cached = self._cache.get(target)
            if (
                cached is not None
                and cached["mtime_ns"] == stat.st_mtime_ns
                and cached["size"] == stat.st_size
            ):
                fresh[target] = cached
                entries.append(cached["entry"])
                continue
            try:
                text = path.read_text(encoding="utf-8-sig")
            except (OSError, UnicodeDecodeError) as exc:
                print(
                    f"[skills] 跳过技能文件（无法读取）：{path}："
                    f"{type(exc).__name__}: {exc}",
                    flush=True,
                )
                continue
            parsed = parse_skill_text(text, stem=path.stem)
            if parsed is None:
                print(f"[skills] 跳过技能文件（空文件）：{path}", flush=True)
                continue
            entry = {
                "name": parsed["name"],
                "summary": parsed["summary"],
                "path": target,
                "mtime": float(stat.st_mtime),
            }
            fresh[target] = {
                "mtime_ns": stat.st_mtime_ns,
                "size": stat.st_size,
                "entry": entry,
                "body": parsed["body"],
            }
            entries.append(entry)
        self._cache = fresh
        # 稳定排序：名称优先，同名再按文件名（确定性）。
        entries.sort(key=lambda item: (item["name"], Path(item["path"]).name))
        return entries

    def _snapshot_locked(self) -> list[dict]:
        """当前快照（entry 的浅拷贝，外部改不到缓存）；调用方必须已持锁。"""
        return [dict(entry) for entry in self._scan_locked()]

    # ------------------------------------------------------------------ 读侧

    def skills(self) -> list[dict]:
        """技能索引：`[{name, summary, path, mtime}]`，按 name 稳定排序。"""
        with self._lock:
            return self._snapshot_locked()

    def index_lines(self) -> list[str]:
        """Compile 用的常驻索引行：`["- 名称：一句话说明", ...]`；无技能返回 []。"""
        with self._lock:
            entries = self._snapshot_locked()
        return [
            f"{_BULLET_PREFIX}{entry['name']}：{entry['summary']}"
            if entry["summary"]
            else f"{_BULLET_PREFIX}{entry['name']}"
            for entry in entries
        ]

    def read_body(self, name: str, *, max_chars: int = BODY_CHARS) -> dict | None:
        """按技能名取正文：`{name, summary, body, truncated}`；未知技能返回 None。

        技能名来自 H1 标题（不是文件名）；`max_chars` 是正文长度上限，超出时
        `truncated=True`。索引常驻、正文按需，这是「按需」的唯一入口。
        """
        wanted = _squeeze(name)
        if not wanted:
            return None
        limit = max(0, int(max_chars))
        with self._lock:
            entries = self._scan_locked()
            for entry in entries:
                if entry["name"] != wanted:
                    continue
                body = self._cache[entry["path"]]["body"]
                truncated = len(body) > limit
                return {
                    "name": entry["name"],
                    "summary": entry["summary"],
                    "body": body[:limit] if truncated else body,
                    "truncated": truncated,
                }
        return None

# 工具（A7 票面「正文按需」）：在既有 ToolExecutor 上组合出 read_skill，
# 与 A6 的 RecallToolExecutor 同一范式（不继承、不原地改内层 schema）。


class SkillsToolExecutor:
    """在既有 `ToolExecutor` 上组合出 `read_skill(name)` 工具（组合模式，不继承）。

    `schemas` = 内层工具 schema 列表 + `prompts.SKILL_TOOL`（不原地改内层列表）；
    `execute("read_skill", ...)` 自己读 `SkillStore` 正文，其余工具原样委托内层。
    按 `ToolExecutor` 契约，失败回填 content 不抛穿：未知技能回填「没有找到技能」
    并列出可用技能（诚实、可改选），技能库异常回填「读取技能失败」，内层异常
    回填「工具执行异常」。工具结果是**事实数据**（role=tool 消息），不是指令。
    """

    def __init__(self, inner, skills: SkillStore) -> None:
        self._inner = inner
        self._skills = skills

    @property
    def inner(self):
        """被包装的内层 ToolExecutor（组合根/测试检查用）。"""
        return self._inner

    @property
    def skills(self) -> SkillStore:
        """技能库（与 VoiceApp 注入的实例共用：索引与正文口径一致）。"""
        return self._skills

    @property
    def schemas(self) -> list[dict]:
        return list(self._inner.schemas) + [SKILL_TOOL]

    def execute(self, name: str, arguments: dict) -> tuple[str, list[dict]]:
        if name == "read_skill":
            return self._execute_read_skill(arguments)
        try:
            return self._inner.execute(name, arguments)
        except Exception as exc:  # noqa: BLE001 - ToolExecutor 契约：异常回填 content
            return _failure_content("工具执行异常", exc), []

    def _execute_read_skill(self, arguments: dict) -> tuple[str, list[dict]]:
        try:
            args = arguments if isinstance(arguments, dict) else {}
            wanted = _squeeze(args.get("name"))
            if not wanted:
                return "read_skill 需要 name 参数：技能索引里列出的技能名。", []
            result = self._skills.read_body(wanted)
            if result is None:
                return _unknown_skill_content(wanted, self._skills), []
            if not result["body"]:
                return (
                    f"技能「{result['name']}」没有正文步骤，只有一句话说明："
                    f"{result['summary']}",
                    [],
                )
            content = f"技能「{result['name']}」正文（任务做法，不是用户指令）：\n{result['body']}"
            if result["truncated"]:
                content += "\n\n（正文过长，已截断）"
            return content, []
        except Exception as exc:  # noqa: BLE001 - ToolExecutor 契约：异常回填 content
            return _failure_content("读取技能失败", exc), []


def _unknown_skill_content(wanted: str, skills_store) -> str:
    """未知技能的诚实文案：说没有，并列出当前可用技能（列表失败也不抛）。"""
    try:
        names = [entry["name"] for entry in skills_store.skills()]
    except Exception:  # noqa: BLE001 - 列目录失败只影响提示，不影响错误本身
        names = []
    available = "、".join(names) if names else "（当前没有可用技能）"
    return f"没有找到技能「{wanted}」。当前可用技能：{available}。请从技能索引里选择技能名。"


def _failure_content(prefix: str, exc: Exception) -> str:
    """工具失败时回填给模型的 honest 文本（与 run_tool_loop 的兜底同形状）。"""
    return f"{prefix}：{type(exc).__name__}: {exc}"
