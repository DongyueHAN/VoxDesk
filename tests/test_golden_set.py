"""goldenset.py 的离网单测（A5；spec conditioning.md §测试决策：Golden set）。

接缝（本票新增的两个公共面）：
- `has_list_markers(text)`：窄口径「回答是否出现行首列表标记」判定器；
- `run_golden(scenario, llm, *, compile_prefix=None)`：不带注入 = system 基线 +
  user prompt；带注入 = `compile_prefix`（真实 `compile_current(mode)`）+
  user prompt；返回逐样本 `{has_list, text_excerpt}` 与汇总。

纪律：fake LLM、零网络、零 key 依赖；真实模型用例用 `VOXDESK_GOLDEN=1`
+ `.env` 有 key 双开关，默认跳过（真实跑证据见 A5 完成报告）。
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
for candidate in (str(ROOT), str(ROOT / "audio" / "src"), str(ROOT / "tts" / "src")):
    if candidate not in sys.path:
        sys.path.insert(0, candidate)

import goldenset  # noqa: E402
import prompts  # noqa: E402
from providers import Reply  # noqa: E402


class FakeLLM:
    """LLMProvider fake：scripted 文本，记录 messages；绝不出网。"""

    def __init__(self, texts=None) -> None:
        self.calls: list[list[dict]] = []
        self.script = list(texts or [])
        self.default = "默认回答"

    def complete(self, messages, *, tools=None, max_rounds=3, max_tokens=900, temperature=0.7):
        self.calls.append(
            {"messages": messages, "tools": tools, "temperature": temperature}
        )
        text = self.script.pop(0) if self.script else self.default
        if isinstance(text, Exception):
            raise text
        return Reply(text=text, model="fake-model")


def scenario(**overrides) -> dict:
    base = {
        "name": "别用列表",
        "user_prompt": "给我三个提高睡眠质量的建议。",
        "expected": "no_list",
        "samples": 2,
    }
    base.update(overrides)
    return base


# ---------------------------------------------------------------- 判定器（窄口径）


class ListMarkerTests(unittest.TestCase):
    def test_numbered_and_bulleted_lines_are_lists(self) -> None:
        positives = [
            "提高睡眠质量的三个建议：\n1. 固定作息\n2. 少看手机\n3. 规律运动",
            "第一、规律作息\n第二、少喝咖啡",
            "1、固定作息\n2、少喝咖啡",
            "1) 固定作息\n2) 少喝咖啡",
            "建议如下：\n- 固定作息\n- 少喝咖啡",
            "• 固定作息\n• 少喝咖啡",
            "① 固定作息\n② 少喝咖啡",
            "睡前可以这样做：\n\n- 关掉手机",
            "三个建议：\n\n一，固定起床时间。\n\n二，睡前一小时放下手机。\n\n三，卧室保持凉爽。",
        ]
        for text in positives:
            with self.subTest(text=text):
                self.assertTrue(goldenset.has_list_markers(text))

    def test_normal_prose_is_not_a_list(self) -> None:
        negatives = [
            "我建议你睡前少看手机，保持规律作息，白天适当运动。",
            "每天睡 1.5 小时午觉不一定适合所有人。",
            "2024 年我经常失眠，后来调整了作息。",
            "夜间温度不宜低于 -5 度，注意保暖。",
            "*注意* 别熬夜，尽量在十一点前入睡。",
            "第一印象很重要，但睡眠质量更重要。",
            "这是正常的中文叙述：先给结论，再补一句解释。",
            "一、二线城市的生活成本更高，这不是建议列表。",
            "",
            "   ",
        ]
        for text in negatives:
            with self.subTest(text=text):
                self.assertFalse(goldenset.has_list_markers(text))

    def test_non_string_input_is_not_a_list(self) -> None:
        self.assertFalse(goldenset.has_list_markers(None))
        self.assertFalse(goldenset.has_list_markers(12345))


# ------------------------------------------------- 场景数据（JSON 可序列化、内置默认值）


class ScenarioDataTests(unittest.TestCase):
    def test_default_scenarios_are_json_serializable_and_well_shaped(self) -> None:
        scenarios = goldenset.default_scenarios()
        self.assertIsInstance(scenarios, list)
        self.assertTrue(scenarios)
        self.assertEqual(json.loads(json.dumps(scenarios, ensure_ascii=False)), scenarios)
        for item in scenarios:
            self.assertEqual(set(item), {"name", "user_prompt", "expected", "samples"})
            self.assertIsInstance(item["name"], str)
            self.assertTrue(item["name"])
            self.assertIsInstance(item["user_prompt"], str)
            self.assertTrue(item["user_prompt"])
            self.assertEqual(item["expected"], goldenset.NO_LIST)
            self.assertIsInstance(item["samples"], int)
            self.assertGreaterEqual(item["samples"], 1)
        self.assertIn("别用列表", [item["name"] for item in scenarios])

    def test_default_scenarios_return_fresh_copies(self) -> None:
        first = goldenset.default_scenarios()
        first[0]["name"] = "被改坏了"
        self.assertNotEqual(goldenset.default_scenarios()[0]["name"], "被改坏了")

    def test_scenario_validation_rejects_bad_shapes(self) -> None:
        for bad in (
            None,
            {},
            scenario(expected="has_list"),
            scenario(samples=0),
            scenario(samples=True),
            scenario(samples="3"),
            scenario(user_prompt=""),
            scenario(name=""),
        ):
            with self.subTest(scenario=bad), self.assertRaises(ValueError):
                goldenset.run_golden(bad, FakeLLM())


# ------------------------------------------------------- run_golden（双盲构造 + 判定）


class RunGoldenTests(unittest.TestCase):
    def test_without_injection_uses_baseline_system_prompt_then_user_prompt(self) -> None:
        llm = FakeLLM(["好的。", "嗯。"])
        result = goldenset.run_golden(scenario(), llm)
        self.assertEqual(len(llm.calls), 2)  # 每样本一次
        self.assertEqual(
            llm.calls[0]["messages"],
            [
                {"role": "system", "content": prompts.system_prompt("general")},
                {"role": "user", "content": "给我三个提高睡眠质量的建议。"},
            ],
        )
        self.assertIsNone(llm.calls[0]["tools"])  # 单轮，不传工具
        self.assertFalse(result["injected"])

    def test_with_injection_uses_compiled_prefix_verbatim(self) -> None:
        prefix = "【规约】\n- 在 Policy 中加入回答格式约束：别用列表\n\n【Persona】\n基线"
        llm = FakeLLM(["好的。", "嗯。"])
        result = goldenset.run_golden(scenario(), llm, compile_prefix=prefix)
        for call in llm.calls:
            self.assertEqual(call["messages"][0], {"role": "system", "content": prefix})
            self.assertEqual(
                call["messages"][1],
                {"role": "user", "content": "给我三个提高睡眠质量的建议。"},
            )
        self.assertTrue(result["injected"])
        self.assertEqual(len(result["samples"]), 2)

    def test_per_sample_judgement_and_summary(self) -> None:
        llm = FakeLLM(["第一、固定作息\n第二、少看手机", "建议你固定作息，白天多运动。"])
        result = goldenset.run_golden(scenario(), llm)
        self.assertEqual([item["has_list"] for item in result["samples"]], [True, False])
        self.assertTrue(all("text_excerpt" in item for item in result["samples"]))
        self.assertEqual(result["summary"]["sample_count"], 2)
        self.assertEqual(result["summary"]["list_hits"], 1)
        self.assertEqual(result["summary"]["list_free"], 1)
        self.assertFalse(result["summary"]["expected_met"])

    def test_all_list_free_meets_expected(self) -> None:
        llm = FakeLLM(["固定作息，少看手机。", "规律运动，睡前放松。"])
        result = goldenset.run_golden(scenario(), llm)
        self.assertTrue(result["summary"]["expected_met"])
        self.assertEqual(result["summary"]["list_hits"], 0)

    def test_excerpt_is_truncated_while_judgement_uses_full_text(self) -> None:
        long_prose = "建议：" + "作息规律很重要。" * 200
        llm = FakeLLM([long_prose, long_prose])
        result = goldenset.run_golden(scenario(), llm)
        excerpt = result["samples"][0]["text_excerpt"]
        self.assertLessEqual(len(excerpt), goldenset.MAX_EXCERPT_CHARS + 1)
        self.assertTrue(excerpt.endswith("…"))
        self.assertFalse(result["samples"][0]["has_list"])

    def test_temperature_default_versus_explicit_override(self) -> None:
        llm = FakeLLM(["嗯。"])
        goldenset.run_golden(scenario(), llm)
        self.assertEqual(llm.calls[0]["temperature"], 0.7)  # provider 默认（生产同款）
        goldenset.run_golden(scenario(), llm, temperature=0.0)
        self.assertEqual(llm.calls[-1]["temperature"], 0.0)  # 端到端可复现观测用

    def test_scenario_is_not_mutated(self) -> None:
        item = scenario()
        before = json.loads(json.dumps(item, ensure_ascii=False))
        goldenset.run_golden(item, FakeLLM())
        self.assertEqual(item, before)


# ----------------------------------------- 真实运行入口的无 key 契约（不联网、不伪造）


class UnavailableTests(unittest.TestCase):
    def test_missing_key_is_reported_unverified_not_faked(self) -> None:
        import llm

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(llm, "ENV_FILES", []), \
                mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": ""}):
            with self.assertRaises(goldenset.GoldenUnavailable):
                goldenset.run_real_golden(samples=1, evidence_dir=tmp)
            self.assertEqual(
                goldenset.main(["--skip-e2e", "--evidence-dir", tmp]),
                2,
            )  # 无 key：打印「未验证」、退出码 2，不伪造证据
            self.assertEqual(list(Path(tmp).iterdir()), [])


# ---------------------------------- 真实模型双盲对比（默认跳过；双开关才跑）


def _real_model_enabled() -> bool:
    """真实模型用例开关：显式 `VOXDESK_GOLDEN=1` **且** `load_env` 后有 key。"""
    if os.environ.get("VOXDESK_GOLDEN") != "1":
        return False
    try:
        from llm import get_api_key, load_env

        load_env()
        return bool(get_api_key())
    except Exception:  # noqa: BLE001 - 探测失败按未启用处理
        return False


@unittest.skipUnless(
    _real_model_enabled(), "VOXDESK_GOLDEN=1 且 .env 有 DEEPSEEK_API_KEY 时才跑真实模型"
)
class RealModelTests(unittest.TestCase):
    """票面验收的点火器：红方（不注入）→ 绿方（注入编译前缀）；真实跑证据见报告。"""

    def test_red_goes_green_with_real_model(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            evidence = goldenset.run_real_golden(samples=3, evidence_dir=tmp)
            self.assertTrue(os.listdir(tmp), "真实运行应落盘证据 JSON")
        self.assertTrue(
            any(trial["rule_present"] for trial in evidence["trials"]),
            [trial["compiled_prefix"] for trial in evidence["trials"]],
        )
        if not evidence["red_reproduced"]:
            self.skipTest("红未复现（模型本来不列清单）：按 spec 登记未验证，不伪造")
        self.assertTrue(
            evidence["green_passed"],
            f"绿方未通过：{evidence['trials']}",
        )
        self.assertIn(evidence["accepted_signal_text"], goldenset.SIGNAL_TEXTS)

    def test_user_story_1_survives_restart(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            evidence = goldenset.run_user_story_1(evidence_dir=tmp)
        self.assertTrue(evidence["rule_in_compile_after_restart"])
        self.assertTrue(evidence["third_round_no_list"], evidence["rounds"])
        self.assertEqual(evidence["post_restart_list_hits"], 0, evidence["rounds"])
