"""classifier.py 的测试（A3 分类器：信号事件 → 候选）。

接缝（票面 A3；docs/spec/conditioning.md §测试决策 Seam 2）：
- `classifier.classify_signal`：显式否定（不喜欢/重新生成 + 属性）按
  `signals` 路由表**直接**产出高置信候选，不调模型；一个属性都没选但有文本
  时才是 LLM 窄调用（fake LLM 注入，**绝不真调模型**）。
- `classifier.classify_and_record` / `classify_pending`：候选只追加为
  `type="candidate"` 事件，幂等；A4 晋升读这批事件。
- `classifier.build_classify_messages`：稳定前缀（system + Persona/Policy
  快照）在前、信号 + 分类指令在尾部（前缀缓存是软目标，不是契约）。

期望值来自独立规格（docs/design/user-signals.md §属性维度决定路由、
§分类器不是评审器），不 import 实现里的路由表做同义反复。
测试不真调模型、不发网络请求、不写仓库 data/（临时目录注入）。
"""

from __future__ import annotations

import json
import math
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for candidate in (str(ROOT), str(ROOT / "audio" / "src"), str(ROOT / "tts" / "src")):
    if candidate not in sys.path:
        sys.path.insert(0, candidate)

import classifier  # noqa: E402
import signals  # noqa: E402
import store  # noqa: E402
from events import EventStore  # noqa: E402
from providers import Reply  # noqa: E402

STAMP = "2026-12-01T10:00:00+0800"
LEARNING_TYPES = frozenset({"like", "dislike", "regenerate"})

# design §属性维度决定路由 的独立规格（不 import 实现）。
FACET_TARGETS = {
    "personality": "persona",
    "tone": "persona",
    "address": "persona",
    "length": "policy",
    "format": "policy",
    "structure": "policy",
    "out_of_scope": "policy",
    "forbidden_speech": "policy",
    "timbre": "tts",
    "speed": "tts",
    "volume": "tts",
    "content_error": "recall",
    "wrong_fact": "recall",
}


def signal_event(
    event_id: int = 1,
    *,
    signal_type: str = "dislike",
    facets=(),
    text: str = "",
    needs_classification: bool | None = None,
    learning: bool | None = None,
) -> dict:
    """A2 `signals.record_signal` 真实 payload 形状的事件 dict（get_event 形状）。"""
    facet_list = list(facets)
    if learning is None:
        learning = signal_type in LEARNING_TYPES
    if needs_classification is None:
        needs_classification = signal_type == "dislike" and not facet_list and bool(text)
    return {
        "id": event_id,
        "type": "signal",
        "conversation_id": "c1",
        "response_id": None,
        "occurred_at": "2026-12-01T10:00:00+08:00",
        "event_date": "2026-12-01",
        "source": "live",
        "external_key": None,
        "payload": {
            "signal_type": signal_type,
            "facets": facet_list,
            "text": text,
            "learning": learning,
            "needs_classification": needs_classification,
            "answer": {"response_index": 1, "response_id": None, "created_at": STAMP},
        },
    }


class FakeLLM:
    """LLMProvider fake：记录 messages、返回脚本化文本；不碰网络/模型。"""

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


class CandidateShapeTests(unittest.TestCase):
    """Candidate 是 A3 → A4 的稳定交接面（payload 字段名即契约）。"""

    def test_to_payload_has_stable_keys_and_round_trips(self):
        candidate = classifier.Candidate(
            facet="format",
            target="policy",
            kind="policy_candidate",
            suggested_text="不要使用列表",
            confidence=0.86,
            source_signal_event_id=7,
            guessed=True,
            signal_type="dislike",
        )
        payload = candidate.to_payload()
        self.assertEqual(
            set(payload),
            {
                "facet",
                "target",
                "kind",
                "suggested_text",
                "confidence",
                "source_signal_event_id",
                "guessed",
                "signal_type",
            },
        )
        self.assertEqual(classifier.Candidate.from_payload(payload), candidate)
        self.assertEqual(json.loads(json.dumps(payload))["facet"], "format")

    def test_from_payload_rejects_unknown_facet(self):
        payload = {
            "facet": "loudness",
            "target": "policy",
            "kind": "policy_candidate",
            "suggested_text": "x",
            "confidence": 0.5,
            "source_signal_event_id": 1,
            "guessed": True,
            "signal_type": "dislike",
        }
        with self.assertRaises(ValueError):
            classifier.Candidate.from_payload(payload)


class ExecutableRuleTextTests(unittest.TestCase):
    """A3 显式 facet 规则文本必须是**可执行祈使句**，不是变更描述。

    代码评审确证：旧模板（「在 Policy 中加入回答格式约束」）是变更描述，真实
    模型照旧列清单（A5 golden 字面「别用列表」3/3 仍出列表）。修复口径：
    - 每条 facet 模板是可直接作为 system 规则执行的祈使句（含 facet label）；
    - 用户原话只作括注附后，不再把「变更描述 + 原话」当规则；
    - LLM 分类提示词要求 `suggested_text` 是祈使句，不是变更描述。
    """

    def test_every_template_is_an_imperative_rule_with_its_facet_label(self):
        for facet in FACET_TARGETS:
            with self.subTest(facet=facet):
                rule = classifier.SUGGESTED_TEMPLATES[facet]
                # 祈使句：可直接作为 system 规则；不是「在 Policy 中加入…」这类描述。
                self.assertTrue(rule.strip().endswith("。"), rule)
                self.assertIn(signals.facet_info(facet)["label"], rule)
                for change_description in ("在 Policy 中加入", "按这次反馈调整", "加入回答"):
                    self.assertNotIn(change_description, rule)
                self.assertNotIn("反馈", rule)  # GLOSSARY：Signal/Correction 的 Avoid 词

    def test_policy_rules_name_the_target_behavior_in_imperatives(self):
        self.assertIn("不要使用列表", classifier.SUGGESTED_TEMPLATES["format"])
        self.assertIn("简短", classifier.SUGGESTED_TEMPLATES["length"])
        self.assertIn("硬约束", classifier.SUGGESTED_TEMPLATES["out_of_scope"])
        self.assertIn("硬约束", classifier.SUGGESTED_TEMPLATES["forbidden_speech"])

    def test_user_text_is_attached_as_a_parenthetical(self):
        candidates = classifier.classify_signal(
            signal_event(facets=["format"], text="别用列表"), llm=FakeLLM()
        )
        rule = candidates[0].suggested_text
        self.assertTrue(rule.startswith("格式："))
        self.assertIn("（用户原话：别用列表）", rule)
        without_text = classifier.classify_signal(signal_event(facets=["format"]), llm=FakeLLM())
        self.assertEqual(
            without_text[0].suggested_text,
            "格式：回答不要使用列表、编号或分条，也不要用「第一、第二、第三」这类"
            "行内序号枚举，改用连贯的自然段落。",
        )

    def test_llm_prompt_demands_an_executable_imperative_not_a_change_description(self):
        prefix = classifier.CLASSIFY_SYSTEM_PREFIX
        self.assertIn("祈使句", prefix)
        self.assertIn("直接作为 system 规则执行", prefix)
        self.assertIn("不要写", prefix)
        self.assertIn("变更描述", prefix)


class ExplicitSignalTests(unittest.TestCase):
    """显式否定 + 属性：不经模型，直接按路由表产出高置信候选。"""

    def test_dislike_with_length_facet_routes_to_policy_without_llm(self):
        llm = FakeLLM()
        candidates = classifier.classify_signal(
            signal_event(facets=["length"], text="太长了"), llm=llm
        )
        self.assertEqual(len(candidates), 1)
        candidate = candidates[0]
        self.assertEqual(candidate.facet, "length")
        self.assertEqual(candidate.target, "policy")
        self.assertEqual(candidate.kind, "policy_candidate")
        self.assertFalse(candidate.guessed)
        self.assertGreaterEqual(candidate.confidence, 0.9)
        self.assertLessEqual(candidate.confidence, 1.0)
        self.assertEqual(candidate.source_signal_event_id, 1)
        self.assertEqual(candidate.signal_type, "dislike")
        self.assertIn("长度", candidate.suggested_text)
        self.assertIn("太长了", candidate.suggested_text)
        self.assertEqual(llm.call_count, 0)

    def test_timbre_speed_volume_go_to_tts_not_policy(self):
        for facet in ("timbre", "speed", "volume"):
            with self.subTest(facet=facet):
                candidates = classifier.classify_signal(
                    signal_event(facets=[facet], text="换个声音"), llm=FakeLLM()
                )
                self.assertEqual(len(candidates), 1)
                self.assertEqual(candidates[0].target, "tts")
                self.assertEqual(candidates[0].kind, "tts_config")
                self.assertNotEqual(candidates[0].kind, "policy_candidate")
                self.assertEqual(candidates[0].target, FACET_TARGETS[facet])

    def test_out_of_scope_and_forbidden_speech_are_hard_policy_constraints(self):
        for facet in ("out_of_scope", "forbidden_speech"):
            with self.subTest(facet=facet):
                candidates = classifier.classify_signal(
                    signal_event(facets=[facet], text="别聊那个"), llm=FakeLLM()
                )
                self.assertEqual(len(candidates), 1)
                self.assertEqual(candidates[0].target, "policy")
                self.assertEqual(candidates[0].kind, "policy_constraint")
                self.assertIn("硬约束", candidates[0].suggested_text)

    def test_multiple_facets_produce_one_candidate_each_in_order(self):
        candidates = classifier.classify_signal(
            signal_event(facets=["length", "format", "timbre"], text="短一点，别用列表，声音别太尖"),
            llm=FakeLLM(),
        )
        self.assertEqual([c.facet for c in candidates], ["length", "format", "timbre"])
        self.assertEqual(
            [(c.target, c.kind) for c in candidates],
            [("policy", "policy_candidate"), ("policy", "policy_candidate"), ("tts", "tts_config")],
        )
        self.assertTrue(all(c.guessed is False for c in candidates))

    def test_regenerate_with_facet_is_explicit_negative_too(self):
        candidates = classifier.classify_signal(
            signal_event(signal_type="regenerate", facets=["tone"], text="语气太冲"),
            llm=FakeLLM(),
        )
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0].target, "persona")
        self.assertEqual(candidates[0].kind, "persona_revision")
        self.assertGreaterEqual(candidates[0].confidence, 0.9)

    def test_every_design_facet_has_a_semantic_template(self):
        for facet, target in FACET_TARGETS.items():
            with self.subTest(facet=facet):
                candidates = classifier.classify_signal(
                    signal_event(facets=[facet], text="这句是用户原话"), llm=FakeLLM()
                )
                self.assertEqual(len(candidates), 1)
                candidate = candidates[0]
                self.assertEqual(candidate.target, target)
                self.assertTrue(candidate.suggested_text.strip())
                self.assertIn("这句是用户原话", candidate.suggested_text)
                self.assertIn(signals.facet_info(facet)["label"], candidate.suggested_text)

    def test_facet_without_text_still_gets_a_standalone_suggestion(self):
        candidates = classifier.classify_signal(signal_event(facets=["format"]), llm=FakeLLM())
        self.assertEqual(len(candidates), 1)
        self.assertTrue(candidates[0].suggested_text.strip())
        self.assertIn("格式", candidates[0].suggested_text)


class LlmClassificationTests(unittest.TestCase):
    """无属性有文本：LLM 只猜「表达了哪个属性」（fake LLM，不真调模型）。"""

    def classify(self, *, llm_text: str = "[]", text: str = "别用列表", snapshot=None,
                 event_id: int = 3, llm_error: Exception | None = None):
        llm = FakeLLM(llm_text, error=llm_error)
        event = signal_event(event_id, facets=[], text=text)
        return classifier.classify_signal(event, snapshot=snapshot, llm=llm), llm, event

    def test_text_only_signal_guesses_format_and_routes_to_policy(self):
        # 票面验收原话：一条「别用列表」的事件产出目标为 Policy 的候选。
        candidates, llm, event = self.classify(
            llm_text='[{"facet":"format","suggested_text":"不要使用列表","confidence":0.86}]'
        )
        self.assertEqual(len(candidates), 1)
        candidate = candidates[0]
        self.assertEqual(candidate.facet, "format")
        self.assertEqual(candidate.target, "policy")
        self.assertEqual(candidate.kind, "policy_candidate")
        self.assertTrue(candidate.guessed)
        self.assertAlmostEqual(candidate.confidence, 0.86)
        # format 规则会被补齐成完整可执行规则（模型文本保留在前）。
        self.assertIn("不要使用列表", candidate.suggested_text)
        self.assertIn("行内序号", candidate.suggested_text)
        self.assertEqual(candidate.source_signal_event_id, 3)
        self.assertEqual(candidate.signal_type, "dislike")
        self.assertEqual(llm.call_count, 1)
        # 窄调用用的消息就是公开构造函数产出的稳定前缀 + 尾部。
        self.assertEqual(llm.calls[0], classifier.build_classify_messages(None, event))

    def test_multiple_guessed_facets_become_multiple_candidates(self):
        candidates, llm, _event = self.classify(
            llm_text=json.dumps(
                [
                    {"facet": "length", "suggested_text": "回答再短一点", "confidence": 0.8},
                    {"facet": "format", "suggested_text": "不要使用列表", "confidence": 0.7},
                ],
                ensure_ascii=False,
            ),
            text="太长了，别用列表",
        )
        self.assertEqual([c.facet for c in candidates], ["length", "format"])
        self.assertEqual([c.target for c in candidates], ["policy", "policy"])
        self.assertTrue(all(c.guessed for c in candidates))
        self.assertEqual(llm.call_count, 1)

    def test_unknown_facet_is_dropped_and_known_ones_kept(self):
        candidates, _llm, _event = self.classify(
            llm_text=json.dumps(
                [
                    {"facet": "loudness", "suggested_text": "x", "confidence": 0.9},
                    {"facet": "length", "suggested_text": "短一点", "confidence": 0.6},
                ],
                ensure_ascii=False,
            )
        )
        self.assertEqual([c.facet for c in candidates], ["length"])

    def test_duplicate_facets_are_deduped_keeping_the_first(self):
        candidates, _llm, _event = self.classify(
            llm_text=json.dumps(
                [
                    {"facet": "format", "suggested_text": "第一次", "confidence": 0.5},
                    {"facet": "format", "suggested_text": "第二次", "confidence": 0.9},
                ],
                ensure_ascii=False,
            )
        )
        self.assertEqual(len(candidates), 1)
        # format 规则会补齐成完整可执行规则；去重口径仍是「保留模型第一个 facet」。
        self.assertIn("第一次", candidates[0].suggested_text)

    def test_confidence_is_clamped_to_unit_interval(self):
        candidates, _llm, _event = self.classify(
            llm_text=json.dumps(
                [
                    {"facet": "length", "suggested_text": "短一点", "confidence": 1.7},
                    {"facet": "format", "suggested_text": "别用列表", "confidence": -0.5},
                ],
                ensure_ascii=False,
            )
        )
        self.assertEqual([c.confidence for c in candidates], [1.0, 0.0])

    def test_invalid_confidence_drops_that_item(self):
        candidates, _llm, _event = self.classify(
            llm_text=json.dumps(
                [
                    {"facet": "length", "suggested_text": "短一点", "confidence": "很高"},
                    {"facet": "format", "suggested_text": "别用列表", "confidence": 0.7},
                ],
                ensure_ascii=False,
            )
        )
        self.assertEqual([c.facet for c in candidates], ["format"])

    def test_missing_suggested_text_falls_back_to_the_facet_template(self):
        candidates, _llm, _event = self.classify(
            llm_text='[{"facet": "format", "confidence": 0.6}]'
        )
        self.assertEqual(len(candidates), 1)
        self.assertIn("格式", candidates[0].suggested_text)
        self.assertIn("别用列表", candidates[0].suggested_text)

    def test_json_array_wrapped_in_prose_or_code_fence_is_still_parsed(self):
        wrapped = (
            "分类结果如下：\n```json\n"
            '[{"facet": "format", "suggested_text": "不要使用列表", "confidence": 0.9}]\n'
            "```\n以上。"
        )
        candidates, _llm, _event = self.classify(llm_text=wrapped)
        self.assertEqual([c.facet for c in candidates], ["format"])

    def test_bad_empty_and_non_array_responses_return_no_candidates(self):
        for llm_text in ("这不是 JSON", "", '{"facet": "format"}', "[{坏项", "[]"):
            with self.subTest(llm_text=llm_text):
                candidates, _llm, _event = self.classify(llm_text=llm_text)
                self.assertEqual(candidates, [])

    def test_llm_exception_does_not_raise_through(self):
        candidates, llm, _event = self.classify(llm_error=RuntimeError("模型挂了"))
        self.assertEqual(candidates, [])
        self.assertEqual(llm.call_count, 1)

    def test_default_llm_comes_from_the_providers_seam(self):
        import providers

        fake = FakeLLM(
            '[{"facet": "format", "suggested_text": "不要使用列表", "confidence": 0.8}]'
        )
        previous = providers.get_llm()
        providers.set_llm(fake)
        self.addCleanup(providers.set_llm, previous)
        candidates = classifier.classify_signal(
            signal_event(facets=[], text="别用列表"), llm=None
        )
        self.assertEqual([c.facet for c in candidates], ["format"])
        self.assertEqual(fake.call_count, 1)

    def test_snapshot_reaches_the_llm_prefix(self):
        snapshot = {"persona": "你是小助手，说话温和。", "policy": ["回答保持简短"]}
        _candidates, llm, _event = self.classify(
            llm_text='[{"facet": "format", "suggested_text": "不要使用列表", "confidence": 0.8}]',
            snapshot=snapshot,
        )
        system = llm.calls[0][0]["content"]
        self.assertIn("你是小助手，说话温和。", system)
        self.assertIn("回答保持简短", system)


class ClassifyMessagesTests(unittest.TestCase):
    """消息排布：稳定前缀在前、信号与分类指令在尾部（前缀缓存软目标）。"""

    SNAPSHOT = {"persona": "你是小助手，说话温和。", "policy": ["回答保持简短", "不要用列表"]}

    def test_snapshot_is_in_the_system_prefix_and_signal_is_at_the_tail(self):
        event = signal_event(facets=[], text="别用列表")
        messages = classifier.build_classify_messages(self.SNAPSHOT, event)
        self.assertEqual([message["role"] for message in messages], ["system", "user"])
        system = messages[0]["content"]
        tail = messages[-1]["content"]
        self.assertIn("你是小助手，说话温和。", system)
        self.assertIn("不要用列表", system)
        self.assertIn("回答保持简短", system)
        self.assertIn("别用列表", tail)
        self.assertNotIn("别用列表", system)
        # 分类指令在尾部：只问属性、只输出 JSON；
        self.assertIn("facet", tail)
        self.assertIn("属性", tail)
        # system 只做分类不做评审。
        self.assertIn("不评审", system)
        self.assertIn("length", system)  # 属性词表（稳定 key）在稳定前缀里
        self.assertIn("timbre", system)

    def test_prefix_is_verbatim_stable_across_calls_and_signals(self):
        first = classifier.build_classify_messages(
            self.SNAPSHOT, signal_event(1, facets=[], text="别用列表")
        )[0]["content"]
        second = classifier.build_classify_messages(
            self.SNAPSHOT, signal_event(2, facets=[], text="声音小一点")
        )[0]["content"]
        repeat = classifier.build_classify_messages(
            self.SNAPSHOT, signal_event(1, facets=[], text="别用列表")
        )[0]["content"]
        self.assertEqual(first, second)
        self.assertEqual(first, repeat)
        self.assertNotIn("别用列表", first)
        self.assertNotIn("声音小一点", first)

    def test_different_snapshot_changes_prefix_but_not_tail(self):
        event = signal_event(facets=[], text="别用列表")
        a = classifier.build_classify_messages({"persona": "甲"}, event)
        b = classifier.build_classify_messages({"persona": "乙"}, event)
        self.assertNotEqual(a[0]["content"], b[0]["content"])
        self.assertEqual(a[-1]["content"], b[-1]["content"])

    def test_empty_snapshot_is_usable(self):
        messages = classifier.build_classify_messages(None, signal_event(facets=[], text="别用列表"))
        self.assertEqual([message["role"] for message in messages], ["system", "user"])
        self.assertTrue(messages[0]["content"].strip())
        self.assertIn("别用列表", messages[-1]["content"])


class NoCandidateTests(unittest.TestCase):
    """纯负信号与遥测不产生候选；也不该调模型。"""

    def test_pure_negative_produces_no_candidate(self):
        llm = FakeLLM()
        self.assertEqual(classifier.classify_signal(signal_event(facets=[], text=""), llm=llm), [])
        self.assertEqual(llm.call_count, 0)

    def test_telemetry_signals_produce_no_candidate(self):
        for signal_type in ("copy", "replay"):
            with self.subTest(signal_type=signal_type):
                llm = FakeLLM()
                self.assertEqual(
                    classifier.classify_signal(signal_event(signal_type=signal_type), llm=llm), []
                )
                self.assertEqual(llm.call_count, 0)

    def test_like_produces_no_candidate(self):
        llm = FakeLLM()
        self.assertEqual(classifier.classify_signal(signal_event(signal_type="like"), llm=llm), [])
        self.assertEqual(llm.call_count, 0)

    def test_malformed_flag_without_text_does_not_call_the_llm(self):
        llm = FakeLLM()
        event = signal_event(facets=[], text="", needs_classification=True)
        self.assertEqual(classifier.classify_signal(event, llm=llm), [])
        self.assertEqual(llm.call_count, 0)


class A2RecordedSignalTests(unittest.TestCase):
    """用 A2 真实写侧产出的事件（不是手搓形状）验证端到端契约。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name)
        self.events = EventStore(base / "events.db")
        self.addCleanup(self.events.close)
        self.chats = store.ConversationStore(base / "chats", base / "archive")
        conversation = self.chats.create(mode="general")
        self.conversation_id = conversation["id"]
        self.chats.append_turns(
            self.conversation_id,
            {"role": "user", "text": "给我一个列表", "source": "text", "created_at": STAMP},
            {"role": "assistant", "text": "1. 第一点\n2. 第二点", "sources": [], "tool_rounds": 0,
             "model": "fake-model", "llm_ms": 10, "created_at": STAMP},
        )

    def record(self, **kwargs) -> dict:
        kwargs.setdefault("signal_type", "dislike")
        kwargs.setdefault("conversation_id", self.conversation_id)
        kwargs.setdefault("response_index", 1)
        return signals.record_signal(self.events, self.chats, **kwargs)

    def test_real_a2_signal_routes_directly_and_carries_its_event_id(self):
        result = self.record(facets=["format"], text="别用列表")
        event = self.events.get_event(result["event_id"])
        llm = FakeLLM()
        candidates = classifier.classify_signal(event, llm=llm)
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0].target, "policy")
        self.assertEqual(candidates[0].kind, "policy_candidate")
        self.assertEqual(candidates[0].facet, "format")
        self.assertEqual(candidates[0].source_signal_event_id, result["event_id"])
        self.assertFalse(candidates[0].guessed)
        self.assertEqual(llm.call_count, 0)

    def test_real_a2_text_only_signal_is_marked_for_llm_classification(self):
        result = self.record(facets=[], text="别用列表")
        event = self.events.get_event(result["event_id"])
        self.assertTrue(event["payload"]["needs_classification"])
        self.assertTrue(event["payload"]["learning"])


class PipelineCase(unittest.TestCase):
    """临时事件库 + 临时会话存储；信号经 A2 真实写侧产出（不手搓事件）。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name)
        self.events = EventStore(base / "events.db")
        self.addCleanup(self.events.close)
        self.chats = store.ConversationStore(base / "chats", base / "archive")
        conversation = self.chats.create(mode="general")
        self.conversation_id = conversation["id"]
        self.chats.append_turns(
            self.conversation_id,
            {"role": "user", "text": "给我一个列表", "source": "text", "created_at": STAMP},
            {"role": "assistant", "text": "1. 第一点\n2. 第二点", "sources": [], "tool_rounds": 0,
             "model": "fake-model", "llm_ms": 10, "created_at": STAMP},
        )

    def signal(self, **kwargs) -> dict:
        kwargs.setdefault("signal_type", "dislike")
        kwargs.setdefault("conversation_id", self.conversation_id)
        kwargs.setdefault("response_index", 1)
        return signals.record_signal(self.events, self.chats, **kwargs)

    def candidate_events(self) -> list[dict]:
        return self.events.list_events(classifier.CANDIDATE_TYPE)

    @staticmethod
    def format_llm(confidence: float = 0.86) -> FakeLLM:
        return FakeLLM(
            json.dumps(
                [{"facet": "format", "suggested_text": "不要使用列表",
                  "confidence": confidence}],
                ensure_ascii=False,
            )
        )


class RecordCandidateTests(PipelineCase):
    """classify_and_record：候选只追加为 candidate 事件，幂等，可被 A4 读回。"""

    def test_writes_candidate_events_with_the_stable_payload(self):
        signal = self.signal(facets=["length"], text="太长了")
        llm = FakeLLM()
        written = classifier.classify_and_record(signal["event_id"], store=self.events, llm=llm)
        self.assertEqual(len(written), 1)
        self.assertEqual(llm.call_count, 0)

        events = self.candidate_events()
        self.assertEqual(len(events), 1)
        event = events[0]
        self.assertEqual(event["type"], classifier.CANDIDATE_TYPE)
        self.assertEqual(event["conversation_id"], self.conversation_id)
        self.assertEqual(event["payload"], written[0].to_payload())
        self.assertEqual(event["payload"]["source_signal_event_id"], signal["event_id"])
        self.assertEqual(event["payload"]["target"], "policy")

    def test_is_idempotent_and_does_not_reclassify(self):
        signal = self.signal(facets=["length"], text="太长了")
        first = classifier.classify_and_record(signal["event_id"], store=self.events, llm=FakeLLM())
        self.assertEqual(len(first), 1)
        second_llm = FakeLLM()
        second = classifier.classify_and_record(signal["event_id"], store=self.events, llm=second_llm)
        self.assertEqual(second, [])
        self.assertEqual(second_llm.call_count, 0)
        self.assertEqual(len(self.candidate_events()), 1)

    def test_writes_one_candidate_event_per_facet(self):
        signal = self.signal(facets=["length", "timbre"], text="短一点，声音别太尖")
        written = classifier.classify_and_record(signal["event_id"], store=self.events, llm=FakeLLM())
        self.assertEqual([candidate.facet for candidate in written], ["length", "timbre"])
        self.assertEqual([event["payload"]["facet"] for event in self.candidate_events()],
                         ["length", "timbre"])

    def test_unknown_signal_events_are_ignored(self):
        self.assertEqual(classifier.classify_and_record(999, store=self.events), [])
        message_event = self.events.append_event(
            "message", conversation_id=self.conversation_id,
            payload={"role": "user", "text": "不是信号"},
        )
        self.assertEqual(classifier.classify_and_record(message_event, store=self.events), [])
        self.assertEqual(self.candidate_events(), [])

    def test_a4_can_read_candidates_back_from_the_event_log(self):
        signal = self.signal(facets=["format"], text="别用列表")
        written = classifier.classify_and_record(signal["event_id"], store=self.events, llm=FakeLLM())
        loaded = classifier.list_candidates(self.events)
        self.assertEqual(loaded, written)
        self.assertEqual(
            classifier.list_candidates(self.events, source_signal_event_id=signal["event_id"]),
            written,
        )
        self.assertEqual(classifier.list_candidates(self.events, source_signal_event_id=999), [])

    def test_candidate_events_stay_out_of_the_message_projection(self):
        signal = self.signal(facets=["format"], text="别用列表")
        classifier.classify_and_record(signal["event_id"], store=self.events, llm=FakeLLM())
        self.assertEqual(self.events.timeline(self.conversation_id), [])
        self.assertEqual(self.events.search_messages("Policy"), [])

    def test_corrupt_candidate_payload_is_skipped_not_fatal(self):
        self.events.append_event(classifier.CANDIDATE_TYPE, payload={"bogus": True})
        signal = self.signal(facets=["length"], text="太长了")
        classifier.classify_and_record(signal["event_id"], store=self.events, llm=FakeLLM())
        loaded = classifier.list_candidates(self.events)
        self.assertEqual([candidate.facet for candidate in loaded], ["length"])


class PendingTests(PipelineCase):
    """classify_pending：A4 在会话边界调用；只处理尚未有候选的学习信号。"""

    def test_only_unclassified_learning_signals_are_processed(self):
        text_signal = self.signal(facets=[], text="别用列表")
        explicit_signal = self.signal(facets=["length"], text="太长了")
        self.signal(signal_type="copy")  # 遥测：learning=False，不处理

        llm = self.format_llm()
        written = classifier.classify_pending(self.events, llm=llm)
        self.assertEqual({candidate.source_signal_event_id for candidate in written},
                         {text_signal["event_id"], explicit_signal["event_id"]})
        self.assertEqual(llm.call_count, 1)  # 只有文本信号调模型
        self.assertEqual(len(self.candidate_events()), 2)

        # 第二次调用：已有候选的信号不再重复分类，也不重复调模型。
        again = classifier.classify_pending(self.events, llm=llm)
        self.assertEqual(again, [])
        self.assertEqual(llm.call_count, 1)
        self.assertEqual(len(self.candidate_events()), 2)

    def test_limit_bounds_the_signals_processed_per_call(self):
        signals_ = [self.signal(facets=[], text=f"第 {index} 条反馈") for index in range(3)]
        llm = self.format_llm()
        first = classifier.classify_pending(self.events, llm=llm, limit=2)
        self.assertEqual([candidate.source_signal_event_id for candidate in first],
                         [signals_[0]["event_id"], signals_[1]["event_id"]])
        self.assertEqual(llm.call_count, 2)
        second = classifier.classify_pending(self.events, llm=llm, limit=2)
        self.assertEqual([candidate.source_signal_event_id for candidate in second],
                         [signals_[2]["event_id"]])
        self.assertEqual(llm.call_count, 3)

    def test_zero_and_negative_limit_do_nothing(self):
        self.signal(facets=[], text="别用列表")
        llm = self.format_llm()
        self.assertEqual(classifier.classify_pending(self.events, llm=llm, limit=0), [])
        self.assertEqual(classifier.classify_pending(self.events, llm=llm, limit=-3), [])
        self.assertEqual(llm.call_count, 0)

    def test_signals_with_existing_candidates_are_skipped(self):
        signal = self.signal(facets=["length"], text="太长了")
        classifier.classify_and_record(signal["event_id"], store=self.events, llm=FakeLLM())
        llm = self.format_llm()
        self.assertEqual(classifier.classify_pending(self.events, llm=llm), [])
        self.assertEqual(llm.call_count, 0)

    def test_snapshot_is_passed_to_the_classification_call(self):
        self.signal(facets=[], text="别用列表")
        llm = self.format_llm()
        classifier.classify_pending(
            self.events, llm=llm,
            snapshot={"persona": "你是小助手，说话温和。", "policy": ["回答保持简短"]},
        )
        system = llm.calls[0][0]["content"]
        self.assertIn("你是小助手，说话温和。", system)
        self.assertIn("回答保持简短", system)

    def test_llm_failure_at_the_boundary_is_not_fatal(self):
        signal = self.signal(facets=[], text="别用列表")
        written = classifier.classify_pending(
            self.events, llm=FakeLLM(error=RuntimeError("模型挂了"))
        )
        self.assertEqual(written, [])
        self.assertEqual(self.events.get_event(signal["event_id"])["type"], "signal")
        self.assertEqual(self.candidate_events(), [])

    def test_end_to_end_text_only_dislike_becomes_a_policy_candidate_event(self):
        # 票面验收原话：一条「别用列表」事件 → classify_pending → 目标 Policy 的候选。
        signal = self.signal(facets=[], text="别用列表")
        self.assertTrue(self.events.get_event(signal["event_id"])["payload"]["needs_classification"])

        written = classifier.classify_pending(self.events, llm=self.format_llm())
        self.assertEqual(len(written), 1)
        events = self.candidate_events()
        self.assertEqual(len(events), 1)
        payload = events[0]["payload"]
        self.assertEqual(payload["facet"], "format")
        self.assertEqual(payload["target"], "policy")
        self.assertEqual(payload["kind"], "policy_candidate")
        self.assertTrue(payload["guessed"])
        self.assertEqual(payload["source_signal_event_id"], signal["event_id"])
        self.assertEqual(payload["signal_type"], "dislike")

        # 信号事件本身不被改写；候选只追加、不进消息投影。
        original = self.events.get_event(signal["event_id"])
        self.assertEqual(original["payload"]["facets"], [])
        self.assertEqual(self.events.timeline(self.conversation_id), [])
        self.assertEqual(self.events.stats()["events"], 2)


if __name__ == "__main__":
    unittest.main()
