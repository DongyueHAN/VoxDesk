"""`textutil.py` 的共享格式化 helper 测试（F3 小重复消除）。

`classifier` / `promote` / `skills` / `goldenset` 原先各有一份「压缩空白 + 截断」
与「+08:00 秒级 ISO8601」；收敛到 `textutil` 后在这里钉住两种口径：
- `squeeze(..., ellipsis=False)`：硬截断（日志里的一行文本）；
- `squeeze(..., ellipsis=True)`：超长末尾 `…`（版本摘要 / 技能说明展示）。
"""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from textutil import TZ, now_iso, squeeze  # noqa: E402

ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+08:00$")


class SqueezeTests(unittest.TestCase):
    def test_collapses_whitespace_to_one_line(self) -> None:
        self.assertEqual(squeeze("a\n b\t\tc  d ", 40), "a b c d")

    def test_short_text_is_returned_unchanged(self) -> None:
        self.assertEqual(squeeze("短文本", 80), "短文本")

    def test_hard_truncation_without_ellipsis(self) -> None:
        self.assertEqual(squeeze("x" * 10, 4), "xxxx")
        self.assertEqual(len(squeeze("x" * 10, 4)), 4)

    def test_ellipsis_truncation_keeps_total_length(self) -> None:
        result = squeeze("x" * 10, 4, ellipsis=True)
        self.assertEqual(result, "xxx…")
        self.assertEqual(len(result), 4)

    def test_empty_and_none_are_empty(self) -> None:
        for value in (None, "", "   ", "\n\t"):
            self.assertEqual(squeeze(value, 10), "")


class NowIsoTests(unittest.TestCase):
    def test_format_is_second_precision_plus_08(self) -> None:
        value = now_iso()
        self.assertRegex(value, ISO_RE)
        self.assertEqual(len(value), 25)  # 2026-12-08T02:00:00+08:00

    def test_timezone_constant(self) -> None:
        self.assertEqual(str(TZ), "UTC+08:00")  # Asia/Shanghai 固定偏移


if __name__ == "__main__":
    unittest.main()
