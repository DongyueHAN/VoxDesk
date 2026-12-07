"""skills.py / 技能索引编译注入 / read_skill 工具的测试（A7，stdlib unittest）。

覆盖三件事：

1. **SkillStore 读侧**：`data/skills/<slug>.md`（Markdown）→ 名称 / 一句话说明 /
   正文；索引常驻、正文按需；mtime/size 缓存让「新增/修改/删除技能文件后下一次
   读取自动刷新」，`reload()` 可强制刷新；坏文件跳过并记录、不崩。
2. **Compile**：技能索引进入 `compile_current(mode, skill_index=...)` 的 system
   前缀（排最前、无技能无空段、只有名称+说明、正文不进入前缀）。
3. **工具**：`SkillsToolExecutor` 在既有 ToolExecutor 上组合出 `read_skill(name)`，
   模型按需取正文；未知技能诚实回填、异常不抛穿；端到端 `run_tool_loop`。

跑法（仓库根）：
    & 'D:\\VoxDesk\\.agents\\impl-venv\\Scripts\\python.exe' -m pytest tests/test_skills.py -q

纪律：全部用临时目录 / 假 LLM / 脚本 transport —— 不接真模型、不发网络、
不写仓库 `data/`（技能目录与晋升库都注入临时路径）。
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from contextlib import ExitStack, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
for candidate in (str(ROOT), str(ROOT / "audio" / "src"), str(ROOT / "tts" / "src")):
    if candidate not in sys.path:
        sys.path.insert(0, candidate)

import events  # noqa: E402
import paths  # noqa: E402
import promote  # noqa: E402
import prompts  # noqa: E402
import providers  # noqa: E402
import skills  # noqa: E402
import store  # noqa: E402
import voice_app  # noqa: E402
from llm import ChatReply  # noqa: E402
from providers import Reply  # noqa: E402


def write_skill(directory: Path, slug: str, content: str) -> Path:
    """写一个技能文件（UTF-8）；返回路径。"""
    path = directory / f"{slug}.md"
    path.write_text(content, encoding="utf-8")
    return path


class SkillCase(unittest.TestCase):
    """每个用例一个临时技能目录；只经构造器注入，不碰仓库 data/。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.skills_dir = self.base / "skills"
        self.skills_dir.mkdir()
        self.store = skills.SkillStore(self.skills_dir)

    def stdout(self, func):
        """执行 func，返回 (结果, 捕获的 stdout)。"""
        buffer = StringIO()
        with redirect_stdout(buffer):
            result = func()
        return result, buffer.getvalue()


class SkillParseTests(SkillCase):
    """文件格式 → {name, summary, path, mtime} / 正文；坏文件跳过并记录。"""

    def test_file_parses_name_summary_and_body(self) -> None:
        path = write_skill(
            self.skills_dir,
            "expense",
            "# 报销流程\n用于出差后提交报销，共三步。\n\n"
            "## 步骤\n1. 收集发票\n2. 填写报销单\n3. 提交审批\n",
        )
        entries = self.store.skills()
        self.assertEqual(len(entries), 1)
        entry = entries[0]
        self.assertEqual(set(entry), {"name", "summary", "path", "mtime"})
        self.assertEqual(entry["name"], "报销流程")
        self.assertEqual(entry["summary"], "用于出差后提交报销，共三步。")
        self.assertEqual(entry["path"], str(path))
        self.assertIsInstance(entry["mtime"], float)
        self.assertGreater(entry["mtime"], 0)

        result = self.store.read_body("报销流程")
        self.assertIsNotNone(result)
        assert result is not None
        self.assertEqual(set(result), {"name", "summary", "body", "truncated"})
        self.assertEqual(result["name"], "报销流程")
        self.assertEqual(result["summary"], "用于出差后提交报销，共三步。")
        self.assertIn("1. 收集发票", result["body"])
        self.assertIn("3. 提交审批", result["body"])
        self.assertFalse(result["truncated"])
        # 标题与一句话说明不重复进入正文。
        self.assertNotIn("用于出差后提交报销，共三步。", result["body"])
        self.assertNotIn("# 报销流程", result["body"])

    def test_missing_title_uses_file_stem(self) -> None:
        write_skill(self.skills_dir, "travel", "出行前先看天气。\n记得带伞。\n")
        entry = self.store.skills()[0]
        self.assertEqual(entry["name"], "travel")
        self.assertEqual(entry["summary"], "出行前先看天气。")
        self.assertEqual(self.store.read_body("travel")["body"], "记得带伞。")

    def test_summary_skips_headings_after_title(self) -> None:
        write_skill(
            self.skills_dir,
            "meeting",
            "# 会议纪要\n## 适用场景\n把一段口述整理成纪要。\n## 步骤\n先列结论。\n",
        )
        result = self.store.read_body("会议纪要")
        self.assertEqual(result["summary"], "把一段口述整理成纪要。")
        self.assertIn("先列结论。", result["body"])

    def test_summary_is_truncated_to_80_chars(self) -> None:
        long_summary = "说明" * 60  # 120 字
        write_skill(self.skills_dir, "long", f"# 长说明\n{long_summary}\n正文。\n")
        summary = self.store.skills()[0]["summary"]
        self.assertLessEqual(len(summary), 80)
        self.assertTrue(summary.startswith("说明说明"))
        self.assertTrue(summary.endswith("…"))

    def test_empty_and_broken_files_are_skipped_with_log(self) -> None:
        write_skill(self.skills_dir, "empty", "   \n\n  \n")
        (self.skills_dir / "broken.md").write_bytes(b"\xff\xfe\x00\x01bad-utf8")
        write_skill(self.skills_dir, "good", "# 好技能\n说明。\n正文。\n")
        entries, output = self.stdout(self.store.skills)
        self.assertEqual([entry["name"] for entry in entries], ["好技能"])
        self.assertIn("跳过技能文件", output)
        self.assertIn("empty.md", output)
        self.assertIn("broken.md", output)

    def test_non_markdown_files_are_ignored(self) -> None:
        write_skill(self.skills_dir, "ok", "# 正常\n说明。\n")
        (self.skills_dir / "notes.txt").write_text("# 不是技能\n说明。\n", encoding="utf-8")
        (self.skills_dir / "nested").mkdir()
        self.assertEqual([entry["name"] for entry in self.store.skills()], ["正常"])

    def test_missing_directory_returns_empty_index(self) -> None:
        missing = skills.SkillStore(self.base / "no-such-skills")
        self.assertEqual(missing.skills(), [])
        self.assertEqual(missing.index_lines(), [])
        self.assertIsNone(missing.read_body("任意"))

    def test_multiple_skills_sorted_by_name(self) -> None:
        write_skill(self.skills_dir, "zeta", "# Beta\n乙说明。\n")
        write_skill(self.skills_dir, "alpha", "# 中文技能\n丙说明。\n")
        write_skill(self.skills_dir, "first", "# Alpha\n甲说明。\n")
        names = [entry["name"] for entry in self.store.skills()]
        # Unicode 码点序：ASCII 在前，中文在后。
        self.assertEqual(names, ["Alpha", "Beta", "中文技能"])
        # 稳定排序：重复读取顺序一致。
        self.assertEqual(names, [entry["name"] for entry in self.store.skills()])


class SkillIndexLinesTests(SkillCase):
    """常驻索引行：`- 名称：一句话说明`；无技能返回 []。"""

    def test_index_lines_format(self) -> None:
        write_skill(self.skills_dir, "expense", "# 报销流程\n出差后提交报销。\n正文。\n")
        write_skill(self.skills_dir, "travel", "# 出行准备\n先看天气。\n正文。\n")
        self.assertEqual(
            self.store.index_lines(),
            # Unicode 码点序：出（U+51FA）在 报（U+62A5）前。
            ["- 出行准备：先看天气。", "- 报销流程：出差后提交报销。"],
        )

    def test_index_lines_without_summary_has_no_colon(self) -> None:
        write_skill(self.skills_dir, "bare", "# 只有标题\n")
        self.assertEqual(self.store.index_lines(), ["- 只有标题"])

    def test_index_lines_empty_without_skills(self) -> None:
        self.assertEqual(self.store.index_lines(), [])


class SkillReadBodyTests(SkillCase):
    """正文按需：read_body 返回正文/截断/未知 None；按技能名而不是文件名匹配。"""

    def test_read_body_by_title_not_filename(self) -> None:
        write_skill(self.skills_dir, "x1", "# 中文技能名\n说明。\n正文内容。\n")
        self.assertIsNotNone(self.store.read_body("中文技能名"))
        self.assertIsNone(self.store.read_body("x1"))
        self.assertIsNone(self.store.read_body("不存在的技能"))

    def test_read_body_truncates_to_max_chars(self) -> None:
        body = "正" * 100
        write_skill(self.skills_dir, "long", f"# 长正文\n说明。\n{body}\n")
        result = self.store.read_body("长正文", max_chars=30)
        self.assertLessEqual(len(result["body"]), 30)
        self.assertTrue(result["truncated"])
        full = self.store.read_body("长正文")
        self.assertFalse(full["truncated"])
        self.assertEqual(full["body"], body)

    def test_default_max_chars_is_6000(self) -> None:
        self.assertEqual(skills.BODY_CHARS, 6000)
        self.assertEqual(skills.SKILL_SUMMARY_CHARS, 80)


class SkillCacheTests(SkillCase):
    """mtime/size 缓存：新增/修改/删除下一次读取自动刷新；reload() 强制刷新。"""

    def test_new_skill_file_appears_on_next_read(self) -> None:
        write_skill(self.skills_dir, "a", "# 技能甲\n甲说明。\n正文甲。\n")
        self.assertEqual(self.store.index_lines(), ["- 技能甲：甲说明。"])
        write_skill(self.skills_dir, "b", "# 技能乙\n乙说明。\n正文乙。\n")
        # 核心验收：不重建 store，也不需要手动 reload，下一次读取即包含新技能。
        self.assertEqual(
            self.store.index_lines(),
            # 码点序：乙（U+4E59）在 甲（U+7532）前。
            ["- 技能乙：乙说明。", "- 技能甲：甲说明。"],
        )
        self.assertIn("正文乙。", self.store.read_body("技能乙")["body"])

    def test_modified_file_is_reparsed(self) -> None:
        path = write_skill(self.skills_dir, "a", "# 技能甲\n旧说明。\n旧正文。\n")
        self.assertEqual(self.store.skills()[0]["summary"], "旧说明。")
        # 长度变化 → 缓存按 size 失效（mtime 精度不够的机器上也确定刷新）。
        path.write_text("# 技能甲\n新说明更长一些。\n新正文也长一些。\n", encoding="utf-8")
        self.assertEqual(self.store.skills()[0]["summary"], "新说明更长一些。")
        self.assertEqual(self.store.read_body("技能甲")["body"], "新正文也长一些。")

    def test_mtime_change_refreshes_same_size_content(self) -> None:
        path = write_skill(self.skills_dir, "a", "# 技能甲\n旧说明。\n旧正文。\n")
        self.assertEqual(self.store.skills()[0]["summary"], "旧说明。")
        stat = path.stat()
        # 同长度内容 + 显式不同的 mtime → 缓存按 mtime 失效。
        path.write_text("# 技能甲\n新说明。\n新正文。\n", encoding="utf-8")
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
        self.assertEqual(self.store.skills()[0]["summary"], "新说明。")
        self.assertEqual(self.store.read_body("技能甲")["body"], "新正文。")

    def test_deleted_file_disappears(self) -> None:
        path = write_skill(self.skills_dir, "a", "# 技能甲\n甲说明。\n")
        write_skill(self.skills_dir, "b", "# 技能乙\n乙说明。\n")
        self.assertEqual(len(self.store.skills()), 2)
        path.unlink()
        self.assertEqual([entry["name"] for entry in self.store.skills()], ["技能乙"])
        self.assertIsNone(self.store.read_body("技能甲"))

    def test_unchanged_file_is_served_from_cache_until_reload(self) -> None:
        path = write_skill(self.skills_dir, "a", "# 技能甲\n旧说明。\n旧正文。\n")
        self.assertEqual(self.store.skills()[0]["summary"], "旧说明。")
        stat = path.stat()
        # 同长度内容 + 还原 mtime：mtime/size 缓存命中（不重新解析）。
        path.write_text("# 技能甲\n新说明。\n新正文。\n", encoding="utf-8")
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        self.assertEqual(self.store.skills()[0]["summary"], "旧说明。")
        self.store.reload()
        self.assertEqual(self.store.skills()[0]["summary"], "新说明。")
        self.assertEqual(self.store.read_body("技能甲")["body"], "新正文。")


class FakeLLM:
    """LLMProvider fake：canned Reply，记录 complete 调用；绝不出网。"""

    def __init__(self, script=None) -> None:
        self.calls: list[dict] = []
        self.script = list(script or [])
        self.default = Reply(text="默认回答", model="fake-model")

    def complete(self, messages, *, tools=None, max_rounds=3, max_tokens=900, temperature=0.7):
        self.calls.append({"messages": messages, "tools": tools})
        item = self.script.pop(0) if self.script else self.default
        if isinstance(item, Exception):
            raise item
        return item


class IndexInjectionCase(unittest.TestCase):
    """临时事件/晋升库 + 临时技能目录 + 临时会话存储 + fake LLM。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.db = self.base / "events.db"
        self.event_store = events.EventStore(self.db)
        self.addCleanup(self.event_store.close)
        self.promotion = promote.PromotionStore(self.db)
        self.addCleanup(self.promotion.close)
        self.skills_dir = self.base / "skills"
        self.skills_dir.mkdir()
        self.skill_store = skills.SkillStore(self.skills_dir)
        self.chats = store.ConversationStore(self.base / "chats", self.base / "archive")
        self.llm = FakeLLM()

    def make_app(self, **overrides) -> voice_app.VoiceApp:
        kwargs = {
            "llm_provider": self.llm,
            "event_store": self.event_store,
            "promotion": self.promotion,
            "skills": self.skill_store,
        }
        kwargs.update(overrides)
        app = voice_app.VoiceApp(**kwargs)
        app.store = self.chats
        return app

    def chat(self, app, **kwargs) -> dict:
        kwargs.setdefault("web", False)
        kwargs.setdefault("speak", False)
        kwargs.setdefault("text", "你好")
        return app.chat(**kwargs)

    def first_system(self, call_index: int = 0) -> str:
        return self.llm.calls[call_index]["messages"][0]["content"]


class CompileSkillIndexTests(IndexInjectionCase):
    """Seam 1：技能索引段进入编译文本（排最前、无技能无空段、正文不进前缀）。"""

    def test_skill_section_is_first_and_rendered_with_single_bullets(self) -> None:
        write_skill(self.skills_dir, "expense", "# 报销流程\n出差后提交报销。\n## 步骤\n1. 收发票\n")
        text = self.promotion.compile_current(
            "general", skill_index=self.skill_store.index_lines()
        )
        self.assertTrue(text.startswith("【技能索引】\n"))
        self.assertIn("- 报销流程：出差后提交报销。", text)
        self.assertNotIn("- - ", text)  # 索引行自带项目符号，Compile 不重复加
        self.assertLess(text.index("【技能索引】"), text.index("【Persona】"))

    def test_no_skills_means_no_empty_skill_section(self) -> None:
        text = self.promotion.compile_current(
            "general", skill_index=self.skill_store.index_lines()
        )
        self.assertEqual(text, "【Persona】\n" + prompts.GENERAL_PROMPT)
        self.assertNotIn("【技能索引】", text)

    def test_skill_body_is_not_part_of_resident_prefix(self) -> None:
        write_skill(
            self.skills_dir,
            "expense",
            "# 报销流程\n出差后提交报销。\n## 步骤\n收集发票并提交审批。\n",
        )
        text = self.promotion.compile_current(
            "general", skill_index=self.skill_store.index_lines()
        )
        self.assertNotIn("收集发票并提交审批。", text)

    def test_voice_app_first_system_contains_skill_index(self) -> None:
        write_skill(self.skills_dir, "expense", "# 报销流程\n出差后提交报销。\n正文步骤。\n")
        app = self.make_app()
        self.chat(app)
        first = self.first_system()
        self.assertIn("【技能索引】", first)
        self.assertIn("报销流程", first)
        self.assertIn("出差后提交报销。", first)
        self.assertNotIn("正文步骤。", first)  # 正文按需，不在常驻前缀

    def test_new_skill_file_is_resident_in_next_turn(self) -> None:
        app = self.make_app()
        first = self.chat(app)
        self.assertNotIn("【技能索引】", self.first_system())
        # 运行期新增技能文件（验收核心）：下一轮 system 前缀即包含其索引。
        write_skill(self.skills_dir, "travel", "# 出行准备\n出发前先看天气。\n正文。\n")
        self.chat(app, conversation_id=first["conversation_id"])
        self.assertIn("【技能索引】", self.first_system(1))
        self.assertIn("出行准备：出发前先看天气。", self.first_system(1))

    def test_default_skill_store_uses_paths_skills_dir_lazily(self) -> None:
        write_skill(self.skills_dir, "draft", "# 草稿技能\n说明。\n")
        with mock.patch.object(paths, "SKILLS_DIR", self.skills_dir):
            app = self.make_app(skills=None)
            self.assertIsInstance(app.skills(), skills.SkillStore)
            self.assertEqual(app.skills().index_lines(), ["- 草稿技能：说明。"])
            self.chat(app)
            self.assertIn("草稿技能", self.first_system())

    def test_skill_index_read_failure_keeps_chat_alive(self) -> None:
        class BrokenSkills:
            def index_lines(self):
                raise RuntimeError("skills dir down")

        app = self.make_app(skills=BrokenSkills())
        output = StringIO()
        with redirect_stdout(output):
            result = self.chat(app)
        self.assertEqual(result["reply"], "默认回答")
        self.assertEqual(self.first_system(), "【Persona】\n" + prompts.GENERAL_PROMPT)
        self.assertIn("技能索引读取失败", output.getvalue())


class FakeTools:
    """内层 ToolExecutor fake：canned (content, sources)，记录调用。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.content = "工具结果"
        self.sources = [{"title": "t", "url": "https://example.com", "snippet": "s", "date": ""}]
        self.error: Exception | None = None
        self._schemas = [
            {"type": "function", "function": {"name": "web_search"}},
            {"type": "function", "function": {"name": "web_fetch"}},
        ]

    @property
    def schemas(self) -> list[dict]:
        return self._schemas

    def execute(self, name: str, arguments: dict):
        self.calls.append((name, arguments))
        if self.error is not None:
            raise self.error
        return self.content, list(self.sources)


class BrokenSkills:
    """read_body/skills 必炸的技能库：验证工具层把异常回填成 content。"""

    def read_body(self, name: str, *, max_chars: int = 6000):
        raise RuntimeError("skills dir down")

    def skills(self):
        raise RuntimeError("skills dir down")


class SkillToolSchemaTests(unittest.TestCase):
    """prompts.SKILL_TOOL：OpenAI function tool；TOOLS/RECALL_TOOL 不改。"""

    def test_read_skill_tool_is_openai_function_tool(self) -> None:
        tool = prompts.SKILL_TOOL
        self.assertEqual(tool["type"], "function")
        function = tool["function"]
        self.assertEqual(function["name"], "read_skill")
        self.assertEqual(function["parameters"]["required"], ["name"])
        self.assertEqual(set(function["parameters"]["properties"]), {"name"})
        self.assertIn("技能", function["description"])
        self.assertIn("正文", function["description"])
        self.assertIs(skills.SKILL_TOOL, prompts.SKILL_TOOL)

    def test_existing_tools_are_unchanged(self) -> None:
        self.assertEqual(
            [tool["function"]["name"] for tool in prompts.TOOLS], ["web_search", "web_fetch"]
        )
        self.assertEqual(prompts.RECALL_TOOL["function"]["name"], "recall")


class SkillsToolExecutorTests(SkillCase):
    """SkillsToolExecutor：组合 schemas、read_skill 自处理、其余原样委托。"""

    def setUp(self) -> None:
        super().setUp()
        write_skill(
            self.skills_dir,
            "expense",
            "# 报销流程\n出差后提交报销，共三步。\n## 步骤\n1. 收集发票\n"
            "2. 填写报销单\n3. 提交审批\n",
        )
        self.inner = FakeTools()
        self.executor = skills.SkillsToolExecutor(self.inner, self.store)

    def test_schemas_combine_inner_tools_and_read_skill(self) -> None:
        names = [tool["function"]["name"] for tool in self.executor.schemas]
        self.assertEqual(names, ["web_search", "web_fetch", "read_skill"])
        self.assertIn(prompts.SKILL_TOOL, self.executor.schemas)
        self.assertEqual(len(self.inner.schemas), 2)  # 不原地改内层 schema 列表

    def test_execute_read_skill_returns_body_steps(self) -> None:
        content, sources = self.executor.execute("read_skill", {"name": "报销流程"})
        self.assertEqual(sources, [])
        self.assertIn("报销流程", content)
        self.assertIn("1. 收集发票", content)
        self.assertIn("3. 提交审批", content)
        self.assertEqual(self.inner.calls, [])  # read_skill 不委托内层

    def test_execute_read_skill_honest_when_unknown(self) -> None:
        content, sources = self.executor.execute("read_skill", {"name": "不存在的技能"})
        self.assertEqual(sources, [])
        self.assertIn("没有找到技能", content)
        self.assertIn("不存在的技能", content)
        self.assertIn("报销流程", content)  # 列出可用技能，便于模型改选

    def test_missing_name_returns_guidance_not_crash(self) -> None:
        content, sources = self.executor.execute("read_skill", {})
        self.assertIn("name", content)
        self.assertEqual(sources, [])

    def test_unknown_tool_delegates_to_inner(self) -> None:
        result = self.executor.execute("web_search", {"query": "now"})
        self.assertEqual(self.inner.calls, [("web_search", {"query": "now"})])
        self.assertEqual(result, (self.inner.content, self.inner.sources))

    def test_inner_exception_becomes_content_not_raise(self) -> None:
        self.inner.error = RuntimeError("search down")
        content, sources = self.executor.execute("web_search", {"query": "now"})
        self.assertIn("工具执行异常", content)
        self.assertIn("search down", content)
        self.assertEqual(sources, [])

    def test_skill_read_exception_becomes_content_not_raise(self) -> None:
        executor = skills.SkillsToolExecutor(self.inner, BrokenSkills())
        content, sources = executor.execute("read_skill", {"name": "报销流程"})
        self.assertIn("读取技能失败", content)
        self.assertIn("skills dir down", content)
        self.assertEqual(sources, [])


class ScriptedTransport:
    """内部 seam fake：ChatTransport 脚本（read_skill 工具轮 → 最终回答）。"""

    model = "scripted-model"

    def __init__(self, script=None) -> None:
        self.calls: list[dict] = []
        self.script = list(script or [])
        self.default = ChatReply(text="最终回答", model=self.model)

    def chat(self, messages, *, tools=None, max_tokens=900, temperature=0.7):
        self.calls.append({"messages": messages, "tools": tools})
        item = self.script.pop(0) if self.script else self.default
        if isinstance(item, Exception):
            raise item
        return item


def read_skill_tool_call(call_id: str = "c-skill", name: str = "报销流程") -> ChatReply:
    return ChatReply(
        text="",
        tool_calls=[
            {
                "id": call_id,
                "type": "function",
                "function": {
                    "name": "read_skill",
                    "arguments": json.dumps({"name": name}, ensure_ascii=False),
                },
            }
        ],
        model="scripted-model",
    )


class ToolLoopEndToEndTests(SkillCase):
    """端到端：run_tool_loop 下模型先调 read_skill，工具结果回填，再给最终回答。"""

    def setUp(self) -> None:
        super().setUp()
        write_skill(
            self.skills_dir,
            "expense",
            "# 报销流程\n出差后提交报销，共三步。\n## 步骤\n1. 收集发票\n"
            "2. 填写报销单\n3. 提交审批\n",
        )
        self.inner = FakeTools()
        self.executor = skills.SkillsToolExecutor(self.inner, self.store)

    def test_run_tool_loop_executes_read_skill_and_feeds_body_back(self) -> None:
        transport = ScriptedTransport(
            script=[
                read_skill_tool_call(),
                ChatReply(text="先收集发票，再填写报销单，最后提交审批。", model="scripted-model"),
            ]
        )
        reply = providers.run_tool_loop(
            transport, [{"role": "user", "content": "我要报销，流程是什么"}], tools=self.executor
        )
        self.assertEqual(reply.text, "先收集发票，再填写报销单，最后提交审批。")
        self.assertEqual(reply.tool_rounds, 1)
        # 第一次请求带 read_skill schema；read_skill 未委托内层。
        names = [tool["function"]["name"] for tool in transport.calls[0]["tools"]]
        self.assertIn("read_skill", names)
        self.assertEqual(self.inner.calls, [])
        # 工具结果作为 role=tool 数据回填给模型，内容含技能正文步骤。
        tool_messages = [m for m in transport.calls[1]["messages"] if m["role"] == "tool"]
        self.assertEqual(len(tool_messages), 1)
        self.assertEqual(tool_messages[0]["tool_call_id"], "c-skill")
        self.assertIn("收集发票", tool_messages[0]["content"])
        self.assertIn("提交审批", tool_messages[0]["content"])


class CompositionRootTests(unittest.TestCase):
    """组合根：SearchTools → RecallToolExecutor（tool 模式）→ SkillsToolExecutor → VoiceApp。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.skills_dir = self.base / "skills"
        self.skills_dir.mkdir()
        write_skill(
            self.skills_dir,
            "expense",
            "# 报销流程\n出差后提交报销。\n## 步骤\n1. 收集发票\n2. 提交审批\n",
        )

    def composed_app(self, *, env_mode: str | None = None):
        """构造组合根（不加载模型）；patch 保持到用例结束（与既有组合根测试一致）。"""
        import llm as llm_module
        import recall
        import server

        inner = FakeTools()
        stack = ExitStack()
        self.addCleanup(stack.close)
        patches = [
            mock.patch.object(server, "APP", None),
            mock.patch.object(server, "make_engine", return_value=object()),
            mock.patch.object(server, "SherpaASR", return_value=object()),
            mock.patch.object(server, "DeepSeekLLM", return_value=object()),
            mock.patch.object(server, "SearchTools", return_value=inner),
            mock.patch.object(server, "TurnManager", return_value=object()),
            mock.patch.object(server.paths, "EVENTS_DB", self.base / "events.db"),
            mock.patch.object(server.paths, "CHATS_DIR", self.base / "chats"),
            mock.patch.object(server.paths, "ARCHIVE_DIR", self.base / "archive"),
            mock.patch.object(server.paths, "SKILLS_DIR", self.skills_dir),
            mock.patch.object(llm_module, "ENV_FILES", [self.base / "no-such.env"]),
        ]
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(recall.RECALL_MODE_ENV, None)
            if env_mode is not None:
                os.environ[recall.RECALL_MODE_ENV] = env_mode
            for patch in patches:
                stack.enter_context(patch)
            app = server.app()
        self.addCleanup(app.events().close)
        return app, inner

    def test_skill_tool_wraps_recall_and_shares_skill_store(self) -> None:
        import recall

        app, inner = self.composed_app()
        tools = app.tools()
        self.assertIsInstance(tools, skills.SkillsToolExecutor)
        self.assertIsInstance(tools.inner, recall.RecallToolExecutor)
        self.assertIs(tools.inner.inner, inner)
        self.assertIs(tools.skills, app.skills())  # 索引与正文共用同一实例
        names = [tool["function"]["name"] for tool in tools.schemas]
        self.assertEqual(names, ["web_search", "web_fetch", "recall", "read_skill"])
        self.assertEqual(app.skills().index_lines(), ["- 报销流程：出差后提交报销。"])
        self.assertIn("1. 收集发票", app.skills().read_body("报销流程")["body"])

    def test_off_mode_keeps_skill_tool_but_not_recall(self) -> None:
        app, inner = self.composed_app(env_mode="off")
        tools = app.tools()
        self.assertIsInstance(tools, skills.SkillsToolExecutor)
        self.assertIs(tools.inner, inner)
        names = [tool["function"]["name"] for tool in tools.schemas]
        self.assertEqual(names, ["web_search", "web_fetch", "read_skill"])

    def test_inject_mode_keeps_skill_tool_but_not_recall(self) -> None:
        app, inner = self.composed_app(env_mode="inject")
        tools = app.tools()
        self.assertIsInstance(tools, skills.SkillsToolExecutor)
        self.assertIs(tools.inner, inner)
        names = [tool["function"]["name"] for tool in tools.schemas]
        self.assertEqual(names, ["web_search", "web_fetch", "read_skill"])


class VoiceAppToolEndToEndTests(IndexInjectionCase):
    """端到端（VoiceApp.chat → 共享工具循环）：模型 read_skill → 正文回填 → 回答。"""

    def make_tool_app(self, transport) -> voice_app.VoiceApp:
        executor = skills.SkillsToolExecutor(FakeTools(), self.skill_store)
        app = voice_app.VoiceApp(
            llm_provider=providers.DeepSeekLLM(transport_factory=lambda: transport),
            tools=executor,
            event_store=self.event_store,
            promotion=self.promotion,
            skills=self.skill_store,
        )
        app.store = self.chats
        return app

    def test_web_true_runs_read_skill_through_shared_loop(self) -> None:
        write_skill(
            self.skills_dir,
            "expense",
            "# 报销流程\n出差后提交报销。\n## 步骤\n1. 收集发票\n2. 填写报销单\n"
            "3. 提交审批\n",
        )
        transport = ScriptedTransport(
            script=[
                read_skill_tool_call(),
                ChatReply(text="先收集发票，再填写报销单，最后提交审批。", model="scripted-model"),
            ]
        )
        app = self.make_tool_app(transport)
        result = app.chat(text="我要报销，流程是什么", web=True, speak=False)
        self.assertEqual(result["reply"], "先收集发票，再填写报销单，最后提交审批。")
        self.assertEqual(result["tool_rounds"], 1)
        self.assertEqual(len(transport.calls), 2)
        # 首条 system 常驻技能索引（名称 + 说明），正文不在前缀里。
        system = transport.calls[0]["messages"][0]["content"]
        self.assertIn("【技能索引】", system)
        self.assertIn("报销流程", system)
        self.assertNotIn("1. 收集发票", system)
        # 工具清单含 read_skill；工具结果（正文）作为 role=tool 回填给模型。
        self.assertIn(
            "read_skill",
            [tool["function"]["name"] for tool in transport.calls[0]["tools"]],
        )
        tool_messages = [m for m in transport.calls[1]["messages"] if m["role"] == "tool"]
        self.assertEqual(len(tool_messages), 1)
        self.assertIn("1. 收集发票", tool_messages[0]["content"])
        # 会话历史照常落库，assistant 记录工具轮数。
        assistant = self.chats.get(result["conversation_id"])["messages"][1]
        self.assertEqual(assistant["tool_rounds"], 1)

    def test_web_false_keeps_skill_tool_and_hides_web_tools(self) -> None:
        # code-review 修复：web=False 只过滤联网工具，read_skill 是本地工具、
        # 关掉联网后仍可用（A7 正文按需取用不依赖 web 开关）。
        transport = ScriptedTransport()
        app = self.make_tool_app(transport)
        app.chat(text="我要报销", web=False, speak=False)
        names = [tool["function"]["name"] for tool in transport.calls[0]["tools"]]
        self.assertEqual(names, ["read_skill"])


if __name__ == "__main__":
    unittest.main()
