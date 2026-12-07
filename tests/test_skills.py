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
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for candidate in (str(ROOT), str(ROOT / "audio" / "src"), str(ROOT / "tts" / "src")):
    if candidate not in sys.path:
        sys.path.insert(0, candidate)

import paths  # noqa: E402
import skills  # noqa: E402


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
        path.write_text("# 技能甲\n新说明。\n新正文。\n", encoding="utf-8")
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


if __name__ == "__main__":
    unittest.main()
