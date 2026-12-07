"""promote.py 的测试（A4 晋升与版本）。

接缝（票面 A4；docs/spec/conditioning.md §测试决策 Seam 3 = 晋升）：
- `PromotionStore` 的公共 API：编译（compile_current / compile_snapshot）、
  会话边界晋升（promote）、单条 Policy 启停（set_policy_enabled）、用户回退
  （rollback）、版本读取（list_versions / get_version / current_state）。
- `voice_app.chat` 的上下文 80% 边界钩子与 `server.py` 的归档边界钩子。

验收闭环（票面）：临时事件库写入「不喜欢 + facets=["format"]」显式信号 →
promote → Policy 出现 → 编译文本含新规则 → 回退 → 编译文本不含新规则。

纪律：不真调模型（fake LLM / 显式 facets 不触发模型）、不发网络请求、
不写仓库 data/（临时目录注入）；期望值来自 docs/design/user-signals.md 与
票面验收，不复算实现内部路由。
"""

from __future__ import annotations

import json
import re
import sys
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
for candidate in (str(ROOT), str(ROOT / "audio" / "src"), str(ROOT / "tts" / "src")):
    if candidate not in sys.path:
        sys.path.insert(0, candidate)

import classifier  # noqa: E402
import promote  # noqa: E402
import prompts  # noqa: E402
import signals  # noqa: E402
import store  # noqa: E402
import voice_app  # noqa: E402
from events import EventStore  # noqa: E402
from providers import Reply  # noqa: E402

STAMP = "2026-12-01T10:00:00+0800"


class FakeLLM:
    """LLMProvider fake：脚本化文本并记录调用；绝不出网。"""

    def __init__(self, text: str = "[]", *, error: Exception | None = None) -> None:
        self.text = text
        self.error = error
        self.calls: list[list[dict]] = []

    @property
    def call_count(self) -> int:
        return len(self.calls)

    def complete(self, messages, *, tools=None, max_rounds=3, max_tokens=900, temperature=0.7):
        self.calls.append(messages)
        if self.error is not None:
            raise self.error
        return Reply(text=self.text, model="fake-model")


class ForbiddenLLM:
    """显式信号链路不该调模型：被调用即失败。"""

    def complete(self, *args, **kwargs):  # pragma: no cover - 被调用就是要它炸
        raise AssertionError("显式否定候选不应调用 LLM")


def persona_section(text: str) -> str:
    """编译文本里 Persona 段（从 Persona 标题到结尾），用于独立断言。"""
    match = re.search(r"【Persona】\n(.*)\Z", text, re.DOTALL)
    return match.group(1) if match else ""


def policy_lines(text: str) -> list[str]:
    """编译文本里「规约」段的条目（`- ` 开头行）。"""
    match = re.search(r"【规约】\n(.*?)(?:\n\n【|\Z)", text, re.DOTALL)
    if not match:
        return []
    return [line[2:] for line in match.group(1).splitlines() if line.startswith("- ")]


class PromotionCase(unittest.TestCase):
    """每个用例：临时事件库 + 临时 PromotionStore + 临时会话存储。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.db = self.base / "events.db"
        self.events = EventStore(self.db)
        self.addCleanup(self.events.close)
        self.chats = store.ConversationStore(self.base / "chats", self.base / "archive")
        self.promotion = promote.PromotionStore(self.db)
        self.addCleanup(self.promotion.close)

    # -- 会话/信号帮助：全部经 A2 真实写侧，不手搓事件 -----------------------

    def make_conversation(self, *, mode: str = "general", user: str = "给我一个列表",
                          assistant: str = "1. 第一点\n2. 第二点") -> str:
        conversation = self.chats.create(mode=mode)
        conversation_id = conversation["id"]
        self.chats.append_turns(
            conversation_id,
            {"role": "user", "text": user, "source": "text", "created_at": STAMP},
            {"role": "assistant", "text": assistant, "sources": [], "tool_rounds": 0,
             "model": "fake-model", "llm_ms": 10, "created_at": STAMP},
        )
        return conversation_id

    def signal(self, conversation_id: str, **kwargs) -> dict:
        kwargs.setdefault("signal_type", "dislike")
        kwargs.setdefault("conversation_id", conversation_id)
        kwargs.setdefault("response_index", 1)
        return signals.record_signal(self.events, self.chats, **kwargs)

    def promote(self, reason: str = "archive", *, conversation_id: str | None = None,
                llm=None, mode: str | None = None, implicit_only: bool = False) -> dict:
        return self.promotion.promote(
            reason,
            conversation_id=conversation_id,
            store=self.events,
            llm=llm if llm is not None else ForbiddenLLM(),
            mode=mode,
            implicit_only=implicit_only,
        )

    def candidate_events(self) -> list[dict]:
        return self.events.list_events(classifier.CANDIDATE_TYPE)


# --------------------------------------------------------------------- 编译


class LazyOpenTests(unittest.TestCase):
    def test_constructor_does_not_create_database_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "events.db"
            promotion = promote.PromotionStore(db)
            self.assertFalse(db.exists(), "构造 PromotionStore 不得立刻建库")
            self.assertTrue(promotion.compile_current("general").strip())
            self.assertTrue(db.exists())
            promotion.close()

    def test_default_path_is_events_db_and_lazy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "events.db"
            with mock.patch.object(promote.paths, "EVENTS_DB", db):
                promotion = promote.PromotionStore()
                self.assertFalse(db.exists())
                promotion.compile_current("general")
                self.assertTrue(db.exists())
                promotion.close()


class SeedTests(PromotionCase):
    """初始化种子 = 现有 prompts 基线（A5 好接、行为基线不漂）。"""

    def test_both_modes_seed_with_the_prompt_baselines(self) -> None:
        snapshot = self.promotion.compile_snapshot("general")
        self.assertEqual(snapshot["persona"], prompts.GENERAL_PROMPT)
        self.assertEqual(snapshot["policies"], [])
        self.assertIsNone(snapshot["version_id"])

        companion = self.promotion.compile_snapshot("companion")
        self.assertEqual(companion["persona"], prompts.COMPANION_PROMPT)
        state = self.promotion.current_state()
        self.assertEqual(state["persona"]["general"]["source"], "default")
        self.assertEqual(state["persona"]["companion"]["source"], "default")
        self.assertIsNone(state["current_version_id"])

    def test_existing_persona_row_is_not_overwritten_by_seed(self) -> None:
        import sqlite3
        from contextlib import closing

        self.promotion.compile_current("general")  # 触发建库与种子
        self.promotion.close()
        with closing(sqlite3.connect(self.db)) as raw, raw:
            raw.execute(
                "UPDATE persona_current SET text = ? WHERE mode = 'general'",
                ("自定义 Persona",),
            )
        reopened = promote.PromotionStore(self.db)
        self.addCleanup(reopened.close)
        self.assertEqual(reopened.compile_snapshot("general")["persona"], "自定义 Persona")


class CompileTests(PromotionCase):
    """Seam 1（最高）：给定 current 状态，断言注入文本（纯读、稳定、无日期）。"""

    def test_default_compile_is_just_the_persona_section(self) -> None:
        text = self.promotion.compile_current("general")
        self.assertEqual(text, "【Persona】\n" + prompts.GENERAL_PROMPT)
        self.assertNotIn("【规约】", text)
        self.assertNotIn("【技能索引】", text)
        self.assertEqual(self.promotion.compile_current("companion"),
                         "【Persona】\n" + prompts.COMPANION_PROMPT)

    def test_compile_is_verbatim_stable_across_calls_and_reopens(self) -> None:
        first = self.promotion.compile_current("general")
        second = self.promotion.compile_current("general")
        self.assertEqual(first, second)
        with tempfile.TemporaryDirectory() as tmp:
            other = promote.PromotionStore(self.db)
            self.addCleanup(other.close)
            self.assertEqual(other.compile_current("general"), first)
        # 不含日期/随机：前缀逐字稳定（updated_at 不进编译文本）。
        self.assertNotRegex(first, r"\d{4}-\d{2}-\d{2}")
        self.assertNotRegex(first, r"\d{2}:\d{2}:\d{2}")

    def test_unknown_mode_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            self.promotion.compile_current("weird")

    def test_policy_section_precedes_persona_and_skill_index_is_optional(self) -> None:
        conversation_id = self.make_conversation()
        self.signal(conversation_id, facets=["format"], text="别用列表")
        self.promote(conversation_id=conversation_id)
        text = self.promotion.compile_current("general")
        self.assertIn("【规约】", text)
        self.assertLess(text.index("【规约】"), text.index("【Persona】"))

        with_skills = self.promotion.compile_current(
            "general", skill_index=["练习：随身口语陪练", "总结：长文摘要"]
        )
        self.assertIn("【技能索引】", with_skills)
        self.assertLess(with_skills.index("【技能索引】"), with_skills.index("【规约】"))
        self.assertLess(with_skills.index("【规约】"), with_skills.index("【Persona】"))
        self.assertIn("练习：随身口语陪练", with_skills)
        # 默认（None）省略技能段，不出现空标题。
        self.assertNotIn("【技能索引】", text)

    def test_compile_snapshot_shape_and_consistency(self) -> None:
        snapshot = self.promotion.compile_snapshot("general")
        self.assertEqual(set(snapshot), {"version_id", "text", "persona", "policies"})
        self.assertEqual(snapshot["text"], self.promotion.compile_current("general"))
        self.assertEqual(snapshot["persona"], prompts.GENERAL_PROMPT)
        self.assertEqual(json.loads(json.dumps(snapshot, ensure_ascii=False)), snapshot)

    def test_current_state_is_json_serializable(self) -> None:
        state = self.promotion.current_state()
        self.assertEqual(set(state), {"current_version_id", "persona", "policies", "compiled"})
        self.assertEqual(state["compiled"]["general"],
                         self.promotion.compile_current("general"))
        self.assertEqual(state["compiled"]["companion"],
                         self.promotion.compile_current("companion"))
        self.assertEqual(json.loads(json.dumps(state, ensure_ascii=False)), state)

    def test_empty_versions_list_and_unknown_version(self) -> None:
        self.assertEqual(self.promotion.list_versions(), [])
        with self.assertRaises(promote.UnknownVersionError):
            self.promotion.get_version(999)


# ------------------------------------------------------- 晋升 / 版本 / 回退

class PromoteAcceptanceTests(PromotionCase):
    """票面验收：晋升后注入文本含新规则，回退后不含。"""

    def test_archive_promotion_makes_the_rule_effective(self) -> None:
        conversation_id = self.make_conversation()
        self.signal(conversation_id, facets=["format"], text="别用列表")
        events_before = self.events.stats()["events"]

        result = self.promote(conversation_id=conversation_id)  # ForbiddenLLM：显式信号不调模型
        self.assertTrue(result["changed"])
        self.assertIsInstance(result["version_id"], int)
        self.assertEqual(result["reason"], "archive")
        self.assertNotIn("restored_from", result["diff"])
        # 晋升本身只追加 candidate 事件（分类），不写 message/其他事件。
        self.assertEqual(self.events.stats()["events"], events_before + 1)
        candidates = self.candidate_events()
        self.assertEqual(len(candidates), 1)

        text = self.promotion.compile_current("general")
        self.assertIn("【规约】", text)
        self.assertIn("别用列表", text)
        self.assertLess(text.index("【规约】"), text.index("【Persona】"))

        snapshot = self.promotion.compile_snapshot("general")
        self.assertEqual(snapshot["version_id"], result["version_id"])
        self.assertEqual(len(snapshot["policies"]), 1)
        policy = snapshot["policies"][0]
        self.assertTrue(policy["enabled"])
        self.assertEqual(policy["kind"], "policy")
        self.assertEqual(policy["source"], f"candidate:{candidates[0]['id']}")
        self.assertEqual(self.promotion.current_state()["current_version_id"], result["version_id"])

        version = self.promotion.get_version(result["version_id"])
        self.assertEqual(version["reason"], "archive")
        self.assertIsNotNone(version["parent_version_id"])
        baseline = self.promotion.get_version(version["parent_version_id"])
        self.assertEqual(baseline["reason"], promote.REASON_INITIAL)
        self.assertEqual(baseline["snapshot"]["policies"], [])
        self.assertEqual(len(self.promotion.list_versions()), 2)
        self.assertEqual(version["applied_candidate_ids"], [candidates[0]["id"]])
        self.assertEqual([item["id"] for item in version["diff"]["added_policies"]], [policy["id"]])
        self.assertEqual(version["snapshot"]["policies"][0]["id"], policy["id"])
        self.assertEqual(version["snapshot"]["persona"]["general"]["text"],
                         prompts.GENERAL_PROMPT)

    def test_rollback_removes_the_rule_from_compile(self) -> None:
        conversation_id = self.make_conversation()
        self.signal(conversation_id, facets=["format"], text="别用列表")
        promoted = self.promote(conversation_id=conversation_id)
        self.assertIn("别用列表", self.promotion.compile_current("general"))

        result = self.promotion.rollback()
        promoted_version = self.promotion.get_version(promoted["version_id"])
        baseline_id = promoted_version["parent_version_id"]
        self.assertTrue(result["changed"])
        self.assertEqual(result["restored_from"], baseline_id)
        self.assertIsInstance(result["version_id"], int)
        self.assertEqual(result["snapshot"]["version_id"], result["version_id"])
        self.assertNotIn("别用列表", result["snapshot"]["text"])
        self.assertNotIn("【规约】", result["snapshot"]["text"])

        text = self.promotion.compile_current("general")
        self.assertNotIn("别用列表", text)
        self.assertEqual(text, "【Persona】\n" + prompts.GENERAL_PROMPT)
        self.assertEqual(self.promotion.compile_snapshot("general")["policies"], [])

        rollback_version = self.promotion.get_version(result["version_id"])
        self.assertEqual(rollback_version["reason"], "user_rollback")
        self.assertEqual(rollback_version["parent_version_id"], promoted["version_id"])
        self.assertEqual(rollback_version["diff"]["restored_from"], baseline_id)
        self.assertIn(str(baseline_id), rollback_version["note"])
        self.assertEqual(self.promotion.current_state()["current_version_id"],
                         result["version_id"])

    def test_rollback_to_a_named_earlier_version(self) -> None:
        conversation_id = self.make_conversation()
        self.signal(conversation_id, facets=["format"], text="别用列表")
        first = self.promote(conversation_id=conversation_id)
        self.signal(conversation_id, facets=["length"], text="再短一点")
        second = self.promote(conversation_id=conversation_id)
        self.assertIn("再短一点", self.promotion.compile_current("general"))
        self.assertEqual(len(self.promotion.list_versions()), 3)  # 初始基线 + 两次晋升

        result = self.promotion.rollback(first["version_id"])
        self.assertEqual(result["restored_from"], first["version_id"])
        text = self.promotion.compile_current("general")
        self.assertIn("别用列表", text)
        self.assertNotIn("再短一点", text)  # 恢复到第一版的状态
        self.assertEqual(len(self.promotion.compile_snapshot("general")["policies"]), 1)
        self.assertEqual(self.promotion.get_version(second["version_id"])["id"], second["version_id"])

    def test_rollback_errors(self) -> None:
        with self.assertRaises(promote.NoVersionError) as fresh:
            self.promotion.rollback()
        self.assertEqual(fresh.exception.status, 404)

        conversation_id = self.make_conversation()
        self.signal(conversation_id, facets=["format"], text="别用列表")
        promoted = self.promote(conversation_id=conversation_id)
        self.assertEqual(self.promotion.current_state()["current_version_id"],
                         promoted["version_id"])
        with self.assertRaises(promote.UnknownVersionError) as unknown:
            self.promotion.rollback(999)
        self.assertEqual(unknown.exception.status, 404)
        with self.assertRaises(ValueError):
            self.promotion.rollback("1")
        self.assertEqual(self.promotion.current_state()["current_version_id"],
                         promoted["version_id"])


class PromoteIdempotencyTests(PromotionCase):
    def test_repeat_promote_without_new_candidates_is_a_noop(self) -> None:
        conversation_id = self.make_conversation()
        self.signal(conversation_id, facets=["format"], text="别用列表")
        first = self.promote(conversation_id=conversation_id)
        second = self.promote(conversation_id=conversation_id, llm=ForbiddenLLM())
        self.assertTrue(first["changed"])
        self.assertFalse(second["changed"])
        self.assertIsNone(second["version_id"])
        self.assertEqual(len(self.promotion.list_versions()), 2)  # 初始基线 + 一次晋升
        self.assertEqual(len(self.promotion.compile_snapshot("general")["policies"]), 1)

    def test_same_text_from_two_candidates_is_deduped(self) -> None:
        conversation_id = self.make_conversation()
        self.signal(conversation_id, facets=["format"], text="别用列表")
        self.signal(conversation_id, facets=["format"], text="别用列表")
        result = self.promote(conversation_id=conversation_id)
        self.assertTrue(result["changed"])
        self.assertEqual(len(self.candidate_events()), 2)
        policies = self.promotion.compile_snapshot("general")["policies"]
        self.assertEqual(len(policies), 1)
        self.assertEqual(len(self.promotion.get_version(result["version_id"])["diff"]["added_policies"]), 1)
        again = self.promote(conversation_id=conversation_id, llm=ForbiddenLLM())
        self.assertFalse(again["changed"])
        self.assertEqual(len(self.promotion.compile_snapshot("general")["policies"]), 1)

    def test_multiple_facets_produce_multiple_policies_in_one_version(self) -> None:
        conversation_id = self.make_conversation()
        self.signal(conversation_id, facets=["length", "format"], text="短一点，别用列表")
        result = self.promote(conversation_id=conversation_id)
        self.assertTrue(result["changed"])
        policies = self.promotion.compile_snapshot("general")["policies"]
        self.assertEqual(len(policies), 2)
        self.assertEqual([policy["kind"] for policy in policies],
                         ["policy", "policy"])
        version = self.promotion.get_version(result["version_id"])
        self.assertEqual(len(version["diff"]["added_policies"]), 2)
        self.assertEqual(len(self.promotion.list_versions()), 2)  # 初始基线 + 一次晋升

    def test_hard_constraint_candidates_keep_their_kind(self) -> None:
        conversation_id = self.make_conversation()
        self.signal(conversation_id, facets=["out_of_scope"], text="别聊政治")
        self.promote(conversation_id=conversation_id)
        policy = self.promotion.compile_snapshot("general")["policies"][0]
        self.assertEqual(policy["kind"], "policy_constraint")
        self.assertIn("硬约束", policy["text"])
        self.assertIn("别聊政治", self.promotion.compile_current("general"))


class ImplicitThresholdTests(PromotionCase):
    """ADR-0002：阈值只用于隐式信号——同一 facet 的猜测候选 ≥2 才晋升。

    显式否定（用户已选属性）不设阈值、立即应用；隐式/LLM 猜属性的候选（
    `guessed=True`）第一次只留 pending，第二次（同 facet）才一起晋升。
    """

    @staticmethod
    def format_llm() -> FakeLLM:
        return FakeLLM(json.dumps(
            [{"facet": "format", "suggested_text": "回答不要使用列表，改用自然段落。",
              "confidence": 0.86}],
            ensure_ascii=False,
        ))

    @staticmethod
    def length_llm() -> FakeLLM:
        return FakeLLM(json.dumps(
            [{"facet": "length", "suggested_text": "回答保持简短，先给结论。",
              "confidence": 0.8}],
            ensure_ascii=False,
        ))

    def test_single_guessed_candidate_stays_pending_below_threshold(self):
        conversation_id = self.make_conversation()
        self.signal(conversation_id, facets=[], text="别用列表")
        result = self.promote(conversation_id=conversation_id, llm=self.format_llm())
        self.assertFalse(result["changed"])
        self.assertIsNone(result["version_id"])
        self.assertEqual(self.promotion.list_versions(), [])
        self.assertEqual(self.promotion.compile_snapshot("general")["policies"], [])
        self.assertEqual(len(self.candidate_events()), 1)  # 候选已分类、但不晋升
        self.assertIn(
            "below_implicit_threshold",
            {item["reason"] for item in result["skipped"]},
        )

    def test_two_guessed_candidates_same_facet_reach_the_threshold(self):
        conversation_id = self.make_conversation()
        self.signal(conversation_id, facets=[], text="别用列表")
        first = self.promote(conversation_id=conversation_id, llm=self.format_llm())
        self.assertFalse(first["changed"])  # 只有一条：保留 pending
        self.signal(conversation_id, facets=[], text="以后不要用列表")
        result = self.promote(conversation_id=conversation_id, llm=self.format_llm())
        self.assertTrue(result["changed"])
        text = self.promotion.compile_current("general")
        self.assertIn("【规约】", text)
        self.assertIn("回答不要使用列表，改用自然段落。", text)
        self.assertEqual(len(self.candidate_events()), 2)
        self.assertEqual(len(self.promotion.compile_snapshot("general")["policies"]), 1)

    def test_guessed_candidates_of_different_facets_do_not_combine(self):
        conversation_id = self.make_conversation()
        self.signal(conversation_id, facets=[], text="别用列表")
        self.promote(conversation_id=conversation_id, llm=self.format_llm())
        self.signal(conversation_id, facets=[], text="太长了")
        second = self.promote(conversation_id=conversation_id, llm=self.length_llm())
        self.assertFalse(second["changed"])
        self.assertEqual(self.promotion.compile_snapshot("general")["policies"], [])
        reasons = {item["reason"] for item in second["skipped"]}
        self.assertEqual(reasons, {"below_implicit_threshold"})
        self.assertEqual(len(self.candidate_events()), 2)

    def test_implicit_only_mode_leaves_explicit_candidates_for_the_boundary(self):
        conversation_id = self.make_conversation()
        self.signal(conversation_id, facets=["length"], text="太长了")
        result = self.promote(conversation_id=conversation_id, llm=ForbiddenLLM(),
                              implicit_only=True)
        self.assertFalse(result["changed"])
        self.assertEqual(self.promotion.list_versions(), [])
        self.assertIn("awaiting_boundary", {item["reason"] for item in result["skipped"]})
        # 显式候选仍在 pending：正常会话边界晋升时立即应用（无阈值）。
        applied = self.promote(conversation_id=conversation_id, llm=ForbiddenLLM())
        self.assertTrue(applied["changed"])
        self.assertIn("太长了", self.promotion.compile_current("general"))

    def test_explicit_candidate_is_not_subject_to_the_threshold(self):
        conversation_id = self.make_conversation()
        self.signal(conversation_id, facets=["format"], text="别用列表")
        result = self.promote(conversation_id=conversation_id, llm=ForbiddenLLM())
        self.assertTrue(result["changed"])
        self.assertEqual(result["skipped"], [])


class CandidateTypeRoutingTests(PromotionCase):
    def test_persona_revision_applies_to_the_boundary_mode(self) -> None:
        conversation_id = self.make_conversation(mode="companion")
        self.signal(conversation_id, facets=["tone"], text="语气太冲了")
        result = self.promote(conversation_id=conversation_id, mode="companion")
        self.assertTrue(result["changed"])
        general = self.promotion.compile_snapshot("general")
        companion = self.promotion.compile_snapshot("companion")
        self.assertEqual(general["persona"], prompts.GENERAL_PROMPT)
        self.assertIn("语气太冲了", companion["persona"])
        self.assertTrue(companion["persona"].startswith(prompts.COMPANION_PROMPT))
        self.assertEqual(companion["policies"], [])
        self.assertEqual([item["mode"] for item in
                          self.promotion.get_version(result["version_id"])["diff"]["persona_changes"]],
                         ["companion"])
        self.assertNotIn("语气太冲了", self.promotion.compile_current("general"))

    def test_persona_payload_mode_overrides_the_boundary_mode(self) -> None:
        payload = classifier.Candidate(
            facet="tone", target="persona", kind="persona_revision",
            suggested_text="以后别用感叹号", confidence=0.9,
            # 显式否定（guessed=False）不设隐式阈值，立即应用；本用例只测
            # payload.mode 覆盖边界 mode 的路由行为。
            source_signal_event_id=0, guessed=False, signal_type="dislike",
        ).to_payload()
        payload["mode"] = "companion"  # 生产方（未来/手工）可指定目标 Persona 卡
        candidate_event = self.events.append_event(classifier.CANDIDATE_TYPE, payload=payload)
        result = self.promote(mode="general")
        self.assertTrue(result["changed"])
        self.assertIn("以后别用感叹号",
                      self.promotion.compile_snapshot("companion")["persona"])
        self.assertNotIn("以后别用感叹号",
                         self.promotion.compile_snapshot("general")["persona"])
        self.assertEqual(self.promotion.get_version(result["version_id"])["applied_candidate_ids"],
                         [candidate_event])

    def test_tts_and_fact_candidates_are_skipped_not_applied(self) -> None:
        conversation_id = self.make_conversation()
        self.signal(conversation_id, facets=["timbre"], text="声音太尖")
        self.signal(conversation_id, facets=["content_error"], text="日期说错了")
        result = self.promote(conversation_id=conversation_id)
        self.assertFalse(result["changed"])
        self.assertIsNone(result["version_id"])
        self.assertEqual(self.promotion.list_versions(), [])
        self.assertEqual(self.promotion.compile_snapshot("general")["policies"], [])
        skipped_kinds = {item["kind"] for item in result["skipped"]}
        self.assertEqual(skipped_kinds, {"tts_config", "fact_record"})
        self.assertTrue(all(item["reason"] == "not_auto_applied" for item in result["skipped"]))
        self.assertNotIn("声音太尖", self.promotion.compile_current("general"))

    def test_skipped_candidates_are_recorded_in_the_version_diff(self) -> None:
        conversation_id = self.make_conversation()
        self.signal(conversation_id, facets=["timbre"], text="声音太尖")
        self.signal(conversation_id, facets=["length"], text="短一点")
        result = self.promote(conversation_id=conversation_id)
        self.assertTrue(result["changed"])
        version = self.promotion.get_version(result["version_id"])
        self.assertEqual(len(version["diff"]["skipped"]), 1)
        self.assertEqual(version["diff"]["skipped"][0]["kind"], "tts_config")
        self.assertEqual(len(version["diff"]["added_policies"]), 1)
        self.assertIn("跳过 1 项", version["summary"])

    def test_invalid_candidate_payload_is_skipped_not_fatal(self) -> None:
        conversation_id = self.make_conversation()
        self.signal(conversation_id, facets=["format"], text="别用列表")
        self.events.append_event(classifier.CANDIDATE_TYPE, payload={"bogus": True})
        result = self.promote(conversation_id=conversation_id)
        self.assertTrue(result["changed"])
        self.assertEqual(len(self.promotion.compile_snapshot("general")["policies"]), 1)

    def test_text_only_signal_is_classified_at_the_boundary_via_llm(self) -> None:
        """隐式（文本猜属性）候选：第一次只分类留 pending，第二次才晋升（阈值 2）。"""
        conversation_id = self.make_conversation()
        self.signal(conversation_id, facets=[], text="别用列表")
        llm = FakeLLM(json.dumps(
            [{"facet": "format", "suggested_text": "不要使用列表", "confidence": 0.86}],
            ensure_ascii=False,
        ))
        first = self.promote(conversation_id=conversation_id, llm=llm)
        self.assertFalse(first["changed"])  # 阈值未到：候选已产生、未晋升
        self.assertEqual(llm.call_count, 1)
        self.assertNotIn("不要使用列表", self.promotion.compile_current("general"))

        self.signal(conversation_id, facets=[], text="以后不要用列表")
        second = self.promote(conversation_id=conversation_id, llm=llm)
        self.assertTrue(second["changed"])
        self.assertEqual(llm.call_count, 2)
        self.assertIn("不要使用列表", self.promotion.compile_current("general"))

    def test_promote_without_candidates_does_not_call_the_model(self) -> None:
        result = self.promote(llm=ForbiddenLLM())
        self.assertFalse(result["changed"])
        self.assertIsNone(result["version_id"])
        self.assertEqual(result["candidates"], 0)
        self.assertEqual(self.promotion.list_versions(), [])

    def test_promote_requires_an_event_store(self) -> None:
        with self.assertRaises(ValueError):
            self.promotion.promote("archive", store=None)


class PolicyToggleTests(PromotionCase):
    def setUp(self) -> None:
        super().setUp()
        conversation_id = self.make_conversation()
        self.signal(conversation_id, facets=["format"], text="别用列表")
        self.promoted = self.promote(conversation_id=conversation_id)
        self.policy_id = self.promotion.compile_snapshot("general")["policies"][0]["id"]

    def test_disable_and_enable_change_compile_immediately_and_append_versions(self) -> None:
        disabled = self.promotion.set_policy_enabled(self.policy_id, False)
        self.assertTrue(disabled["changed"])
        self.assertFalse(disabled["policy"]["enabled"])
        self.assertIsInstance(disabled["version_id"], int)
        self.assertNotIn("别用列表", self.promotion.compile_current("general"))
        snapshot = self.promotion.compile_snapshot("general")
        self.assertNotIn("别用列表", snapshot["text"])  # 快照文本与编译一致（停用项不进文本）
        self.assertEqual(snapshot["text"], self.promotion.compile_current("general"))
        self.assertEqual(self.promotion.current_state()["current_version_id"],
                         disabled["version_id"])
        toggle_version = self.promotion.get_version(disabled["version_id"])
        self.assertEqual(toggle_version["reason"], "user_toggle")
        self.assertEqual(toggle_version["diff"]["toggled"],
                         {"id": self.policy_id, "before": True, "after": False})

        enabled = self.promotion.set_policy_enabled(self.policy_id, True)
        self.assertTrue(enabled["changed"])
        self.assertIn("别用列表", self.promotion.compile_current("general"))
        versions = self.promotion.list_versions()
        self.assertEqual([version["reason"] for version in versions],
                         ["user_toggle", "user_toggle", "archive", "initial"])
        self.assertEqual(versions[0]["parent_version_id"], disabled["version_id"])

    def test_toggling_to_the_current_value_is_a_noop(self) -> None:
        result = self.promotion.set_policy_enabled(self.policy_id, True)
        self.assertFalse(result["changed"])
        self.assertIsNone(result["version_id"])
        self.assertEqual(len(self.promotion.list_versions()), 2)  # 初始基线 + 一次晋升

    def test_toggle_validation_and_unknown_policy(self) -> None:
        for bad in ("false", 0, 1, None):
            with self.subTest(enabled=bad), self.assertRaises(ValueError):
                self.promotion.set_policy_enabled(self.policy_id, bad)
        with self.assertRaises(promote.UnknownPolicyError) as ctx:
            self.promotion.set_policy_enabled("pol-missing", False)
        self.assertEqual(ctx.exception.status, 404)
        with self.assertRaises(ValueError):
            self.promotion.set_policy_enabled("", False)

    def test_rollback_restores_the_enabled_state(self) -> None:
        self.promotion.set_policy_enabled(self.policy_id, False)
        self.assertNotIn("别用列表", self.promotion.compile_current("general"))
        result = self.promotion.rollback()  # 回退到晋升那一版（Policy 启用）
        self.assertEqual(result["restored_from"], self.promoted["version_id"])
        self.assertIn("别用列表", self.promotion.compile_current("general"))
        policy = self.promotion.compile_snapshot("general")["policies"][0]
        self.assertTrue(policy["enabled"])


class VersionReadTests(PromotionCase):
    def test_list_versions_orders_newest_first_and_truncates_summary(self) -> None:
        conversation_id = self.make_conversation()
        self.signal(conversation_id, facets=["format"], text="别用列表" + "，" * 80)
        promoted = self.promote(conversation_id=conversation_id)
        self.promotion.set_policy_enabled(
            self.promotion.compile_snapshot("general")["policies"][0]["id"], False
        )
        versions = self.promotion.list_versions()
        self.assertEqual([version["id"] for version in versions],
                         sorted((version["id"] for version in versions), reverse=True))
        self.assertEqual(versions[-1]["id"], 1)  # 最早的是初始基线
        self.assertEqual(versions[-2]["id"], promoted["version_id"])
        for version in versions:
            self.assertLessEqual(len(version["summary"]), promote.VERSION_SUMMARY_CHARS)
        self.assertEqual(self.promotion.list_versions(limit=1), versions[:1])

    def test_version_detail_carries_snapshot_diff_and_note(self) -> None:
        conversation_id = self.make_conversation()
        self.signal(conversation_id, facets=["format"], text="别用列表")
        promoted = self.promote(conversation_id=conversation_id)
        version = self.promotion.get_version(promoted["version_id"])
        self.assertEqual(set(version), {
            "id", "created_at", "reason", "conversation_id", "snapshot", "diff",
            "parent_version_id", "applied_candidate_ids", "note", "summary",
        })
        self.assertEqual(version["conversation_id"], conversation_id)
        self.assertIn("snapshot", version)
        self.assertEqual(json.loads(json.dumps(version, ensure_ascii=False)), version)


class PersistenceTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)

    def test_state_and_versions_survive_a_reopen_on_the_same_database(self) -> None:
        db = self.base / "events.db"
        event_store = EventStore(db)
        self.addCleanup(event_store.close)
        chats = store.ConversationStore(self.base / "chats", self.base / "archive")
        conversation = chats.create(mode="general")
        conversation_id = conversation["id"]
        chats.append_turns(
            conversation_id,
            {"role": "user", "text": "给我一个列表", "created_at": STAMP},
            {"role": "assistant", "text": "1. 第一点", "created_at": STAMP},
        )
        signals.record_signal(event_store, chats, signal_type="dislike",
                              conversation_id=conversation_id, response_index=1,
                              facets=["format"], text="别用列表")
        first = promote.PromotionStore(db)
        result = first.promote("archive", conversation_id=conversation_id,
                               store=event_store, llm=ForbiddenLLM())
        compiled = first.compile_current("general")
        first.close()

        second = promote.PromotionStore(db)
        self.addCleanup(second.close)
        self.assertEqual(second.compile_current("general"), compiled)
        self.assertEqual(second.current_state()["current_version_id"],
                         result["version_id"])
        self.assertEqual(len(second.list_versions()), 2)
        self.assertEqual(second.get_version(result["version_id"])["reason"], "archive")

    def test_same_file_as_the_event_store(self) -> None:
        import sqlite3
        from contextlib import closing

        db = self.base / "events.db"
        event_store = EventStore(db)
        self.addCleanup(event_store.close)
        promotion = promote.PromotionStore(db)
        self.addCleanup(promotion.close)
        event_id = event_store.append_event("signal", payload={"signal_type": "dislike"})
        self.assertEqual(event_store.get_event(event_id)["type"], "signal")
        self.assertTrue(promotion.compile_current("general").strip())
        # 同一个 SQLite 文件里同时有 A1 事件表与 A4 晋升/版本表。
        with closing(sqlite3.connect(db)) as raw:
            tables = {row[0] for row in raw.execute("SELECT name FROM sqlite_master")}
        self.assertIn("events", tables)
        self.assertIn("versions", tables)
        self.assertIn("policy_current", tables)


class ThreadSafetyTests(PromotionCase):
    def test_concurrent_compile_is_stable_and_concurrent_promote_is_idempotent(self) -> None:
        conversation_id = self.make_conversation()
        self.signal(conversation_id, facets=["format"], text="别用列表")
        outputs: list[str] = []
        errors: list[BaseException] = []

        def compile_once() -> None:
            try:
                outputs.append(self.promotion.compile_current("general"))
            except BaseException as exc:  # noqa: BLE001 - 线程内失败要带回主线程
                errors.append(exc)

        threads = [threading.Thread(target=compile_once) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(5)
        self.assertEqual(errors, [])
        self.assertEqual(len(set(outputs)), 1)

        results: list[dict] = []

        def promote_once() -> None:
            try:
                results.append(self.promote(conversation_id=conversation_id))
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=promote_once) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
        self.assertEqual(errors, [])
        self.assertEqual(sum(1 for result in results if result["changed"]), 1)
        self.assertEqual(len(self.promotion.list_versions()), 2)
        self.assertEqual(len(self.promotion.compile_snapshot("general")["policies"]), 1)


# ------------------------------------------------------------------ 边界钩子


class RecordingPromotion:
    """VoiceApp 注入用：只记录边界调用，验证钩子条件（不碰数据库）。"""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    def promote(self, reason: str, **kwargs) -> dict:
        self.calls.append({"reason": reason, **kwargs})
        return {"changed": False}


class ContextBoundaryTests(unittest.TestCase):
    """ADR-0002：历史占到模型窗口 80% 的会话边界（voice_app.chat 钩子）。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.event_store = EventStore(self.base / "events.db")
        self.addCleanup(self.event_store.close)
        self.chats = store.ConversationStore(self.base / "chats", self.base / "archive")
        self.llm = FakeLLM(text="回答")
        self.promotion = RecordingPromotion()
        self.app = voice_app.VoiceApp(
            llm_provider=self.llm,
            event_store=self.event_store,
            promotion=self.promotion,
        )
        self.app.store = self.chats

    def test_long_history_triggers_the_context_window_boundary(self) -> None:
        conversation = self.chats.create(mode="general")
        conversation_id = conversation["id"]
        long_text = "长" * voice_app.CONTEXT_PROMOTE_CHARS
        self.chats.append_turns(
            conversation_id,
            {"role": "user", "text": long_text, "created_at": STAMP},
            {"role": "assistant", "text": "长回答", "created_at": STAMP},
        )
        result = self.app.chat(conversation_id=conversation_id, text="你好",
                               web=False, speak=False)
        self.assertEqual(result["reply"], "回答")
        # 每轮开头先做隐式阈值判断（ADR-0002「判断器认定」；无候选=纯本地检查），
        # 历史达到 80% 后再触发 context_window 边界。
        self.assertEqual(
            [call["reason"] for call in self.promotion.calls],
            ["implicit_threshold", "context_window"],
        )
        call = self.promotion.calls[-1]
        self.assertEqual(call["conversation_id"], conversation_id)
        self.assertEqual(call["mode"], "general")
        self.assertIs(call["store"], self.event_store)  # 与 A1 事件库同一实例
        self.assertIs(call["llm"], self.llm)
        self.assertFalse(call.get("implicit_only"))  # 真正的上下文边界不限制候选

    def test_short_history_does_not_trigger_the_boundary(self) -> None:
        result = self.app.chat(text="你好", web=False, speak=False)
        self.assertEqual(result["reply"], "回答")
        # 只有每轮开头的隐式阈值判断；没有 context_window 边界。
        self.assertEqual(
            [call["reason"] for call in self.promotion.calls], ["implicit_threshold"]
        )

    def test_promotion_failure_does_not_break_the_reply(self) -> None:
        class BrokenPromotion:
            def promote(self, *args, **kwargs):
                raise RuntimeError("晋升库坏了")

        app = voice_app.VoiceApp(
            llm_provider=FakeLLM(text="照常回答"),
            event_store=self.event_store,
            promotion=BrokenPromotion(),
        )
        app.store = self.chats
        conversation = self.chats.create(mode="general")
        self.chats.append_turns(
            conversation["id"],
            {"role": "user", "text": "长" * voice_app.CONTEXT_PROMOTE_CHARS, "created_at": STAMP},
            {"role": "assistant", "text": "长回答", "created_at": STAMP},
        )
        from contextlib import redirect_stdout
        from io import StringIO

        out = StringIO()
        with redirect_stdout(out):
            result = app.chat(conversation_id=conversation["id"], text="你好",
                              web=False, speak=False)
        self.assertEqual(result["reply"], "照常回答")
        self.assertIn("晋升失败", out.getvalue())

    def test_long_history_without_signals_produces_no_version(self) -> None:
        promotion = promote.PromotionStore(self.base / "events.db")
        self.addCleanup(promotion.close)
        app = voice_app.VoiceApp(
            llm_provider=FakeLLM(text="回答"),
            event_store=self.event_store,
            promotion=promotion,
        )
        app.store = self.chats
        conversation = self.chats.create(mode="general")
        self.chats.append_turns(
            conversation["id"],
            {"role": "user", "text": "长" * voice_app.CONTEXT_PROMOTE_CHARS, "created_at": STAMP},
            {"role": "assistant", "text": "长回答", "created_at": STAMP},
        )
        # 无未晋升候选：边界晋升是纯本地检查（不调模型）、不追加版本、不抛。
        result = app.chat(conversation_id=conversation["id"], text="你好",
                          web=False, speak=False)
        self.assertEqual(result["reply"], "回答")
        self.assertEqual(promotion.list_versions(), [])

    def test_real_promotion_produces_a_version_at_the_context_boundary(self) -> None:
        promotion = promote.PromotionStore(self.base / "events.db")
        self.addCleanup(promotion.close)
        app = voice_app.VoiceApp(
            llm_provider=FakeLLM(text="回答"),
            event_store=self.event_store,
            promotion=promotion,
        )
        app.store = self.chats
        conversation = self.chats.create(mode="general")
        conversation_id = conversation["id"]
        self.chats.append_turns(
            conversation_id,
            {"role": "user", "text": "长" * voice_app.CONTEXT_PROMOTE_CHARS, "created_at": STAMP},
            {"role": "assistant", "text": "长回答", "created_at": STAMP},
        )
        signals.record_signal(self.event_store, self.chats, signal_type="dislike",
                              conversation_id=conversation_id, response_index=1,
                              facets=["format"], text="别用列表")
        result = app.chat(conversation_id=conversation_id, text="你好", web=False, speak=False)
        self.assertEqual(result["reply"], "回答")
        versions = promotion.list_versions()
        self.assertEqual(len(versions), 2)  # 初始基线 + 一次晋升
        self.assertEqual(versions[0]["reason"], "context_window")
        self.assertEqual(versions[-1]["reason"], promote.REASON_INITIAL)
        self.assertIn("别用列表", promotion.compile_current("general"))


# ------------------------------------------------------------ HTTP 用户路由


class HttpCase(unittest.TestCase):
    """起端口 0 的本地 handler（仿 test_signals 的 HttpCase），收尾关线程。"""

    def start_httpd(self) -> None:
        import server

        handler = type("QuietHandler", (server.Handler,), {"log_message": lambda *a: None})
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop_httpd)

    def _stop_httpd(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(2)

    def request(self, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
        connection = HTTPConnection("127.0.0.1", self.httpd.server_port, timeout=5)
        try:
            raw = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers = {"Content-Type": "application/json"} if raw is not None else {}
            connection.request(method, path, raw, headers)
            response = connection.getresponse()
            data = response.read()
            try:
                parsed = json.loads(data.decode("utf-8")) if data else {}
            except (UnicodeDecodeError, json.JSONDecodeError):
                parsed = {}
            return response.status, parsed
        finally:
            connection.close()


class PromotionHttpCase(HttpCase):
    """HTTP 集成：临时组合根（VoiceApp + 临时 events/promotion/chats）。"""

    def setUp(self) -> None:
        import server

        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name)
        self.event_store = EventStore(base / "events.db")
        self.addCleanup(self.event_store.close)
        self.promotion = promote.PromotionStore(base / "events.db")
        self.addCleanup(self.promotion.close)
        self.chats = store.ConversationStore(base / "chats", base / "archive")
        self.app = voice_app.VoiceApp(
            llm_provider=FakeLLM(text="回答"),
            event_store=self.event_store,
            promotion=self.promotion,
        )
        self.app.store = self.chats
        old_app = server.APP
        server.APP = self.app
        self.addCleanup(setattr, server, "APP", old_app)
        self.start_httpd()

    def chat(self, text: str = "给我一个列表", **kwargs) -> dict:
        body = {"text": text, "speak": False, "web": False}
        body.update(kwargs)
        status, data = self.request("POST", "/api/chat", body)
        self.assertEqual(status, 200, data)
        return data

    def signal(self, conversation_id: str, **body) -> dict:
        body.setdefault("signal_type", "dislike")
        body.setdefault("conversation_id", conversation_id)
        body.setdefault("response_index", 1)
        status, data = self.request("POST", "/api/signals", body)
        self.assertEqual(status, 200, data)
        return data


class ArchiveBoundaryHttpTests(PromotionHttpCase):
    """归档边界：archive 成功后晋升；晋升失败不影响归档（ADR-0002）。"""

    def setUp(self) -> None:
        super().setUp()
        self.conversation = self.chat()
        self.conversation_id = self.conversation["conversation_id"]
        self.signal(self.conversation_id, facets=["format"], text="别用列表")

    def test_archive_promotes_and_versions_appear(self) -> None:
        status, data = self.request(
            "POST", f"/api/chats/{self.conversation_id}/archive"
        )
        self.assertEqual(status, 200)
        self.assertEqual(data["id"], self.conversation_id)
        versions = self.promotion.list_versions()
        self.assertEqual([version["reason"] for version in versions],
                         ["archive", "initial"])
        self.assertEqual(versions[0]["conversation_id"], self.conversation_id)
        self.assertIn("别用列表", self.promotion.compile_current("general"))

        status, current = self.request("GET", "/api/current")
        self.assertEqual(status, 200)
        self.assertEqual(len(current["policies"]), 1)
        self.assertIn("别用列表", current["policies"][0]["text"])
        self.assertEqual(current["current_version_id"], versions[0]["id"])

    def test_promotion_failure_does_not_fail_archive(self) -> None:
        import server

        class BrokenPromotion:
            def promote(self, *args, **kwargs):
                raise RuntimeError("晋升库坏了")

        self.app._promotion = BrokenPromotion()  # noqa: SLF001 - 模拟晋升失败
        from contextlib import redirect_stdout
        from io import StringIO

        out = StringIO()
        with redirect_stdout(out):
            status, data = self.request(
                "POST", f"/api/chats/{self.conversation_id}/archive"
            )
        self.assertEqual(status, 200)
        self.assertEqual(data["id"], self.conversation_id)
        self.assertIn("晋升失败", out.getvalue())
        archived = self.chats.get(self.conversation_id, archived=True)
        self.assertEqual(len(archived["messages"]), 2)
        self.assertEqual(self.promotion.list_versions(), [])  # 没有写入版本

    def test_archive_of_unknown_chat_stays_404(self) -> None:
        status, data = self.request("POST", f"/api/chats/{'f' * 32}/archive")
        self.assertEqual(status, 404)
        self.assertEqual(data.get("type"), "ChatNotFound")


class VersionApiHttpTests(PromotionHttpCase):
    def setUp(self) -> None:
        super().setUp()
        self.conversation = self.chat()
        self.conversation_id = self.conversation["conversation_id"]
        self.signal(self.conversation_id, facets=["format"], text="别用列表")
        result = self.promotion.promote(
            "archive", conversation_id=self.conversation_id,
            store=self.event_store, llm=ForbiddenLLM(),
        )
        self.promoted = result
        self.policy_id = self.promotion.compile_snapshot("general")["policies"][0]["id"]

    def test_versions_list_and_detail(self) -> None:
        status, data = self.request("GET", "/api/versions")
        self.assertEqual(status, 200)
        self.assertEqual(data["current_version_id"], self.promoted["version_id"])
        self.assertEqual([version["reason"] for version in data["versions"]],
                         ["archive", "initial"])
        for version in data["versions"]:
            self.assertLessEqual(len(version["summary"]), promote.VERSION_SUMMARY_CHARS)

        status, detail = self.request("GET", f"/api/versions/{self.promoted['version_id']}")
        self.assertEqual(status, 200)
        self.assertEqual(detail["id"], self.promoted["version_id"])
        self.assertEqual(detail["reason"], "archive")
        self.assertIn("snapshot", detail)
        self.assertIn("diff", detail)

    def test_unknown_or_malformed_version_is_404(self) -> None:
        for path in ("/api/versions/999", "/api/versions/abc"):
            with self.subTest(path=path):
                status, data = self.request("GET", path)
                self.assertEqual(status, 404)
                self.assertIn("error", data)

    def test_current_state(self) -> None:
        status, data = self.request("GET", "/api/current")
        self.assertEqual(status, 200)
        self.assertEqual(set(data), {"current_version_id", "persona", "policies", "compiled"})
        self.assertEqual(data["persona"]["general"]["text"], prompts.GENERAL_PROMPT)
        self.assertEqual(len(data["policies"]), 1)
        self.assertTrue(data["policies"][0]["enabled"])
        self.assertIn("别用列表", data["compiled"]["general"])

    def test_rollback_to_previous_version_via_http(self) -> None:
        status, data = self.request("POST", "/api/versions/rollback", {"version_id": None})
        self.assertEqual(status, 200)
        self.assertTrue(data["changed"])
        self.assertEqual(data["restored_from"], 1)  # initial 基线
        self.assertNotIn("别用列表", data["snapshot"]["text"])
        status, current = self.request("GET", "/api/current")
        self.assertEqual(status, 200)
        self.assertEqual(current["policies"], [])
        self.assertNotIn("【规约】", current["compiled"]["general"])

    def test_rollback_validation_errors(self) -> None:
        for body in ({"version_id": "1"}, {"version_id": True}, {"version_id": 1.5}):
            with self.subTest(body=body):
                status, _data = self.request("POST", "/api/versions/rollback", body)
                self.assertEqual(status, 400)
        status, data = self.request("POST", "/api/versions/rollback", {"version_id": 999})
        self.assertEqual(status, 404)
        self.assertEqual(data.get("type"), "UnknownVersionError")

    def test_policy_toggle_via_http_changes_compile_immediately(self) -> None:
        status, data = self.request(
            "POST", f"/api/policies/{self.policy_id}/toggle", {"enabled": False}
        )
        self.assertEqual(status, 200)
        self.assertFalse(data["policy"]["enabled"])
        self.assertEqual(data["version_id"], self.promotion.current_state()["current_version_id"])
        status, current = self.request("GET", "/api/current")
        self.assertNotIn("别用列表", current["compiled"]["general"])
        self.assertEqual(len(self.promotion.list_versions()), 3)

        status, data = self.request(
            "POST", f"/api/policies/{self.policy_id}/toggle", {"enabled": True}
        )
        self.assertEqual(status, 200)
        self.assertTrue(data["policy"]["enabled"])
        status, current = self.request("GET", "/api/current")
        self.assertIn("别用列表", current["compiled"]["general"])

    def test_policy_toggle_validation_and_unknown_policy(self) -> None:
        for body in ({"enabled": "false"}, {"enabled": 0}, {}):
            with self.subTest(body=body):
                status, _data = self.request(
                    "POST", f"/api/policies/{self.policy_id}/toggle", body
                )
                self.assertEqual(status, 400)
        status, data = self.request(
            "POST", "/api/policies/pol-missing/toggle", {"enabled": False}
        )
        self.assertEqual(status, 404)
        self.assertEqual(data.get("type"), "UnknownPolicyError")


if __name__ == "__main__":
    unittest.main()
