"""facet / kind 词表一致性测试（F4）：四处维护的词表不许漂移。

同一套 facet 词表现在分散在四个地方（**不重构数据，只用测试钉住一致**）：

- `signals.py` 的 `FACETS` / `FACET_KEYS`：facet 稳定 key + 中文 label + target/kind；
- `classifier.py` 的 `SUGGESTED_TEMPLATES`：facet → 建议模板（键集合必须一一对应）；
- `promote.py` 的 kind 映射：`_CANDIDATE_POLICY_KINDS`（Policy 两种 kind 的存储
  映射）、persona 分支的 `persona_revision`、`SKIPPED_CANDIDATE_KINDS`
  （不自动应用的 tts_config / fact_record）；
- `static/app.js` 的 `SIGNAL_FACETS`：尾注弹窗展示词表（key + label，顺序即
  chip 的展示顺序）。

期望值尽量从实现的数据结构互相校验（不另抄一份规格表）：本测试的目的就是
发现「一处改了、另一处没改」。纯本地、零网络、不写仓库 data/、不真调模型。
"""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for candidate in (str(ROOT), str(ROOT / "audio" / "src"), str(ROOT / "tts" / "src")):
    if candidate not in sys.path:
        sys.path.insert(0, candidate)

import classifier  # noqa: E402
import promote  # noqa: E402
import signals  # noqa: E402

APP_JS = ROOT / "static" / "app.js"

# app.js 的 `const SIGNAL_FACETS = [ ... ];` 块，以及块内的 ["key", "label"] 对。
SIGNAL_FACETS_BLOCK = re.compile(r"const\s+SIGNAL_FACETS\s*=\s*\[(.*?)\];", re.S)
SIGNAL_FACETS_PAIR = re.compile(r'\[\s*"([^"]+)"\s*,\s*"([^"]+)"\s*\]')

# promote 的 persona 分支用字面量比较 Candidate.kind（没有导出常量）；
# 若将来提取成模块常量，这里同步改成常量断言即可。
PERSONA_REVISION_KIND = "persona_revision"
PERSONA_BRANCH_PATTERN = re.compile(
    r"candidate\.kind\s*==\s*[\"']persona_revision[\"']"
)


def _app_signal_facets() -> list[tuple[str, str]]:
    """解析 `static/app.js` 里的 SIGNAL_FACETS → `[(key, label), ...]`。"""
    source = APP_JS.read_text(encoding="utf-8")
    block = SIGNAL_FACETS_BLOCK.search(source)
    if block is None:
        raise AssertionError(
            "static/app.js 里找不到 `const SIGNAL_FACETS = [ ... ];` 定义"
        )
    facets = SIGNAL_FACETS_PAIR.findall(block.group(1))
    if not facets:
        raise AssertionError("SIGNAL_FACETS 块里没有解析到任何 [key, label] 对")
    return facets


def _facet_kinds() -> set[str]:
    """`signals.FACETS` 里出现的全部 kind 值（A3 候选可能产出的 kind 全集）。"""
    return {str(item["kind"]) for item in signals.FACETS}


class FrontendFacetVocabularyTests(unittest.TestCase):
    """`static/app.js` 的 SIGNAL_FACETS 与 `signals.FACETS` 双向一致。"""

    def test_app_js_keys_match_signals_in_order(self) -> None:
        """key 列表（含顺序）必须与 signals.FACET_KEYS 完全一致。"""
        app_keys = [key for key, _ in _app_signal_facets()]
        self.assertEqual(
            app_keys,
            list(signals.FACET_KEYS),
            "static/app.js 的 SIGNAL_FACETS key/顺序与 signals.FACET_KEYS 不一致",
        )

    def test_app_js_labels_match_signals(self) -> None:
        """前端展示 label 必须与 signals.FACETS 的中文 label 一致。"""
        expected = {str(item["key"]): str(item["label"]) for item in signals.FACETS}
        actual = dict(_app_signal_facets())
        self.assertEqual(
            actual,
            expected,
            "static/app.js 的 SIGNAL_FACETS label 与 signals.FACETS 不一致",
        )


class SuggestedTemplateVocabularyTests(unittest.TestCase):
    """`classifier.SUGGESTED_TEMPLATES` 的 key 集合与 facet 词表一一对应。"""

    def test_template_keys_equal_facet_keys(self) -> None:
        self.assertEqual(
            set(classifier.SUGGESTED_TEMPLATES),
            set(signals.FACET_KEYS),
            "SUGGESTED_TEMPLATES 与 signals.FACET_KEYS 的 key 集合不一致",
        )


class FacetKeyInvariantsTests(unittest.TestCase):
    """facet 稳定 key 自身的约束（唯一性 + 设计维度数）。"""

    def test_facet_keys_unique_and_ordered(self) -> None:
        keys = list(signals.FACET_KEYS)
        self.assertEqual(len(keys), len(set(keys)), "signals.FACET_KEYS 有重复 key")
        self.assertEqual(
            keys,
            [str(item["key"]) for item in signals.FACETS],
            "FACET_KEYS 必须与 FACETS 的 key 顺序一致",
        )

    def test_facet_count_is_13(self) -> None:
        """design 的 13 个属性维度（docs/design/user-signals.md §属性维度决定路由）。

        以代码现状为准：`signals.FACETS` 目前就是 13 项；词表增删时这里会失败，
        提醒同步前端 / 分类器 / 晋升三处。
        """
        self.assertEqual(len(signals.FACET_KEYS), 13)


class KindCoverageTests(unittest.TestCase):
    """A3 候选 kind 在 A4 晋升侧每一种都有明确归属。"""

    def test_every_facet_kind_is_recognized_by_promote(self) -> None:
        kinds = _facet_kinds()
        # 词表现状的 5 种 kind：三种自动应用（Policy 两种 + Persona 修订），
        # 两种只记 skipped（tts_config / fact_record）。
        self.assertEqual(
            kinds,
            {
                "persona_revision",
                "policy_candidate",
                "policy_constraint",
                "tts_config",
                "fact_record",
            },
            "signals.FACETS 的 kind 集合变了：promote 的 kind 归属需要同步更新",
        )

        # Policy 候选：两种 kind 都有存储映射。
        for kind in ("policy_candidate", "policy_constraint"):
            self.assertIn(
                kind,
                promote._CANDIDATE_POLICY_KINDS,
                f"promote._CANDIDATE_POLICY_KINDS 缺少 {kind}",
            )

        # Persona 修订：promote 的 persona 分支按该 kind 识别（字面量比较）。
        persona_source = Path(promote.__file__).read_text(encoding="utf-8")
        self.assertRegex(
            persona_source,
            PERSONA_BRANCH_PATTERN,
            "promote 的 persona 分支不再识别 kind == persona_revision",
        )

        # 不自动应用的两类：必须显式列为 skipped，而不是静默丢弃。
        for kind in ("tts_config", "fact_record"):
            self.assertIn(
                kind,
                promote.SKIPPED_CANDIDATE_KINDS,
                f"promote.SKIPPED_CANDIDATE_KINDS 缺少 {kind}",
            )

        # 每种 kind 都要有归属：自动应用（Policy/Persona）或显式 skipped。
        covered = (
            set(promote._CANDIDATE_POLICY_KINDS)
            | {PERSONA_REVISION_KIND}
            | set(promote.SKIPPED_CANDIDATE_KINDS)
        )
        self.assertEqual(
            kinds - covered,
            set(),
            f"signals.FACETS 的 kind 在 promote 侧没有归属：{sorted(kinds - covered)}",
        )

    def test_policy_kind_keys_are_classifier_outputs(self) -> None:
        """`promote._CANDIDATE_POLICY_KINDS` 的 key 必须是 classifier 会产出的 kind。"""
        self.assertLessEqual(
            set(promote._CANDIDATE_POLICY_KINDS),
            _facet_kinds(),
            "promote._CANDIDATE_POLICY_KINDS 出现了 signals.FACETS 之外的 kind",
        )


class CandidatePayloadContractTests(unittest.TestCase):
    """candidate 事件 payload 的字段契约（A4 / A5 消费面）与 round-trip。"""

    # promote / A4 直接消费的字段（classifier 模块 docstring 的稳定契约）。
    REQUIRED_PAYLOAD_KEYS = (
        "facet",
        "target",
        "kind",
        "suggested_text",
        "source_signal_event_id",
        "guessed",
    )

    def test_payload_keys_cover_consumed_fields(self) -> None:
        self.assertLessEqual(
            set(self.REQUIRED_PAYLOAD_KEYS),
            set(classifier.CANDIDATE_PAYLOAD_KEYS),
            "CANDIDATE_PAYLOAD_KEYS 缺少 A4/A5 消费的字段",
        )

    def test_candidate_round_trip(self) -> None:
        """Candidate → to_payload → from_payload 必须回到同一个对象。"""
        route = signals.facet_info("length")
        candidate = classifier.Candidate(
            facet=route["key"],
            target=route["target"],
            kind=route["kind"],
            suggested_text="在 Policy 中加入回答长度约束：别太长",
            confidence=0.9,
            source_signal_event_id=7,
            guessed=False,
            signal_type="dislike",
        )
        restored = classifier.Candidate.from_payload(candidate.to_payload())
        self.assertEqual(restored, candidate)
        self.assertEqual(restored.to_payload(), candidate.to_payload())


if __name__ == "__main__":
    unittest.main()
