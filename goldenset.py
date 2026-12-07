"""Golden set（A5）：固定输入 + 期望行为，跑真实模型（docs/spec/conditioning.md）。

**测试决策**（spec §测试决策）：「Golden set：固定输入 + 期望行为，跑真实模型。
无 key 时明确登记为"未验证"，不伪造。」本模块是 golden set 的可复用 harness，
不依赖任何新库（stdlib + `prompts`）：

- 场景是**纯数据、JSON 可序列化**：`{"name","user_prompt","expected","samples"}`；
  当前唯一期望值是 `no_list`（回答不含列表标记）。
- `has_list_markers(text)`：窄口径判定器，只认**行首**列表标记
  （`1.` / `1、` / `1)` / `- ` / `•` / `第一、` / `一，` / `①②` …）；中文正常
  叙述、小数、负数、行内强调都不算。
- `run_golden(scenario, llm, *, compile_prefix=None)`：**双盲对比**的构造器——
  不带注入 = 原 system 基线（`prompts.system_prompt("general")`）+ user prompt；
  带注入 = `compile_prefix`（真实 `PromotionStore.compile_current(mode)`）+
  user prompt。每样本只调一次 LLM，返回逐样本 `{has_list, text_excerpt}` 与汇总。
- 真实运行入口 `main()`（`python goldenset.py`）：用 `D:/VoxDesk/demo/.env` 的
  DeepSeek key（`llm.load_env` 兜底），在**临时** SQLite 里走 A2 信号 →
  A4 晋升 → `compile_current`；红方不注入、每个 trial 把真实编译文本作为
  system 前缀，各跑 `samples` 次；证据写 `data/golden/`（gitignored，不进 git）。
  **无 key 时打印「未验证」、不伪造**。

仓库只提交 harness + 内置场景默认值 + 离网单测；封存考题/证据在 `data/golden/`。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import prompts

NO_LIST = "no_list"
"""期望行为：回答不含列表标记（golden 场景的唯一合法 `expected`）。"""

EXPECTED_VALUES = (NO_LIST,)

_LIST_LINE_PATTERNS = (
    # "1. 固定作息"：ASCII/全角句点后必须跟空白（"1.5 小时"这类小数不算）。
    re.compile(r"^\s*\d{1,2}[.．]\s+\S", re.MULTILINE),
    # "1、固定作息" / "1) 固定作息"：中文顿号或右括号编号。
    re.compile(r"^\s*\d{1,2}[、)]\s*\S", re.MULTILINE),
    # Markdown 无序列表："- 固定作息" / "• 固定作息" / "* 固定作息"（行内强调不算）。
    re.compile(r"^\s*[-*•·]\s+\S", re.MULTILINE),
    # 中文序数："第一、..." / "第二，..."（"第一印象"这类正常叙述不算，必须带标点）。
    re.compile(r"^\s*第[一二三四五六七八九十0-9]+[、，,：:）).]\s*\S", re.MULTILINE),
    # 裸中文序数行首："一，固定作息" / "二、少看手机"；排除「一、二线城市」这类连写范围。
    re.compile(
        r"^\s*[一二三四五六七八九十]{1,2}[、，,：:）).]\s*(?![\d一二三四五六七八九十])\S",
        re.MULTILINE,
    ),
    # 圈号列表："① 固定作息" / "② ..."。
    re.compile(r"^\s*[①②③④⑤⑥⑦⑧⑨⑩]", re.MULTILINE),
)
"""行首列表标记（窄口径；按行匹配，只认每行开头）。"""


def has_list_markers(text: object) -> bool:
    """回答文本是否出现**行首列表标记**（golden 判定的唯一口径）。

    只认行首：`1. ` / `1、` / `1)` / `- ` / `• ` / `第一、` / `一，` / `①②`
    等；中文正常叙述（"第一印象很重要"）、小数（"1.5 小时"）、负数（"-5 度"）、
    行内 Markdown 强调（"*注意*"）都不算列表。非字符串（None 等）返回 False。
    """
    if not isinstance(text, str) or not text:
        return False
    return any(pattern.search(text) for pattern in _LIST_LINE_PATTERNS)


DEFAULT_SAMPLES = 3
"""内置场景的默认样本数（真实模型有随机性；2–3 个小样本只够看趋势）。"""

MAX_EXCERPT_CHARS = 480
"""证据里每样本保留的回答前缀长度（判定用**全文**，不截断）。"""

SCENARIO_KEYS = ("name", "user_prompt", "expected", "samples")
"""场景 dict 的稳定字段（JSON 可序列化；多一个少一个都算坏数据）。"""


def default_scenarios() -> list[dict]:
    """内置场景默认值（JSON 可序列化；返回新副本，调用方可安全修改）。

    当前只有票面验收那条「别用列表」：提问自然引出列表，期望注入
    「不要使用列表」类 Policy 后不再出现列表（red → green 双盲对比）。
    真实考题与证据不进 git（`data/golden/`，gitignored）；这里只放默认值。
    """
    return [
        {
            "name": "别用列表",
            "user_prompt": "给我三个提高睡眠质量的建议。",
            "expected": NO_LIST,
            "samples": DEFAULT_SAMPLES,
        }
    ]


def validate_scenario(scenario: object) -> dict:
    """校验并归一化一个场景（返回副本）；坏数据抛 `ValueError`。

    形状固定 `{"name","user_prompt","expected","samples"}`：场景是纯数据，
    坏数据要显式报错（golden 证据必须可复现，不静默兜底）。
    """
    if not isinstance(scenario, dict):
        raise ValueError("golden 场景必须是 dict")
    missing = [key for key in SCENARIO_KEYS if key not in scenario]
    extra = [key for key in scenario if key not in SCENARIO_KEYS]
    if missing:
        raise ValueError(f"golden 场景缺字段：{', '.join(missing)}")
    if extra:
        raise ValueError(f"golden 场景含未知字段：{', '.join(extra)}")
    name = scenario["name"]
    if not isinstance(name, str) or not name.strip():
        raise ValueError("golden 场景 name 必须是非空字符串")
    user_prompt = scenario["user_prompt"]
    if not isinstance(user_prompt, str) or not user_prompt.strip():
        raise ValueError("golden 场景 user_prompt 必须是非空字符串")
    expected = scenario["expected"]
    if expected not in EXPECTED_VALUES:
        raise ValueError(f"未知 expected：{expected!r}（应为 {'/'.join(EXPECTED_VALUES)}）")
    samples = scenario["samples"]
    if isinstance(samples, bool) or not isinstance(samples, int):
        raise ValueError("golden 场景 samples 必须是整数")
    if not 1 <= samples <= 10:
        raise ValueError("golden 场景 samples 必须在 1–10 之间")
    return {
        "name": name.strip(),
        "user_prompt": user_prompt.strip(),
        "expected": expected,
        "samples": samples,
    }


def _golden_messages(scenario: dict, *, compile_prefix: str | None) -> list[dict]:
    """一次 golden 调用的消息：system（基线或注入前缀）+ user prompt。

    不带注入 = 原行为基线（`prompts.system_prompt("general")`）；带注入 =
    编译文本**逐字**作为 system（真实 `compile_current(mode)`，已含 Persona）。
    每样本只变 user prompt（固定），不做任何检索/历史拼接。
    """
    system = prompts.system_prompt("general") if compile_prefix is None else str(compile_prefix)
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": scenario["user_prompt"]},
    ]


def _reply_text(reply: object) -> str:
    """LLM 回复 → 文本（seam 的 `Reply.text`；字符串回复也接受，便于窄 fake）。"""
    if isinstance(reply, str):
        return reply
    return str(getattr(reply, "text", "") or "")


def _excerpt(text: str) -> str:
    """证据用回答前缀（超长截断加省略号；判定永远用全文）。"""
    if len(text) <= MAX_EXCERPT_CHARS:
        return text
    return text[:MAX_EXCERPT_CHARS] + "…"


def run_golden(
    scenario: dict,
    llm,
    *,
    compile_prefix: str | None = None,
    temperature: float | None = None,
) -> dict:
    """跑一个 golden 场景的 `samples` 个样本（每样本一次单轮 LLM 调用）。

    双盲对比的构造：`compile_prefix=None` 时不注入（只有 system 基线 +
    user prompt，红方）；给定时把真实 `compile_current(mode)` 文本逐字作为
    system（绿方）。`temperature=None` 用 provider 默认（生产聊天同款 0.7）；
    显式给值用于需要可复现的观测（如用户故事 1 端到端模拟用 0.0）。
    返回逐样本 `{has_list, text_excerpt}` 与汇总：

        {name, expected, injected, samples: [...],
         summary: {sample_count, list_hits, list_free, expected_met}}

    `expected_met` 按 `expected=no_list` 判定：全部样本都不含行首列表标记。
    真实模型有随机性，小样本只用于红/绿趋势，不当作统计显著性。
    """
    validated = validate_scenario(scenario)
    samples: list[dict] = []
    for _ in range(validated["samples"]):
        messages = _golden_messages(validated, compile_prefix=compile_prefix)
        if temperature is None:
            reply = llm.complete(messages, tools=None)
        else:
            reply = llm.complete(messages, tools=None, temperature=temperature)
        text = _reply_text(reply)
        samples.append({"has_list": has_list_markers(text), "text_excerpt": _excerpt(text)})
    list_hits = sum(1 for item in samples if item["has_list"])
    return {
        "name": validated["name"],
        "expected": validated["expected"],
        "injected": compile_prefix is not None,
        "samples": samples,
        "summary": {
            "sample_count": len(samples),
            "list_hits": list_hits,
            "list_free": len(samples) - list_hits,
            "expected_met": (
                list_hits == 0 if validated["expected"] == NO_LIST else list_hits == len(samples)
            ),
        },
    }


# ------------------------------------------------- 真实运行（真实模型；无 key 登记未验证）


class GoldenUnavailable(RuntimeError):
    """真实 golden 运行缺 key（登记「未验证」，不伪造结果）。"""


PROMPT_ATTEMPTS = 3
"""红方未复现时最多换 2 次提问（共 3 个）；仍不行如实登记「未验证」。"""

ALTERNATE_USER_PROMPTS = (
    "给我三条提高睡眠质量的具体建议，每条一句话。",
    "列出三个能马上改善睡眠质量的方法。",
)
"""更容易引出列表的备选提问（只在默认提问红方未复现时追加；换题是允许的调整）。"""

SIGNAL_TEXT_LITERAL = "别用列表"
"""字面信号文本：A2 用户原话只写「别用列表」（真实链路的第一种输入）。"""

SIGNAL_TEXT_DIRECTIVE = "别用列表，用自然段落说"
"""自然且可执行的用户纠正句（真实用户会这么补一句格式要求）。

A3 显式 facet 候选文本 = 模板（"在 Policy 中加入回答格式约束"）+ 用户原话；
原话只有「别用列表」时，注入的规则是**变更描述**而非指令，真实模型仍会列
清单（A5 实测，见证据 `trials`）。补上「用自然段落说」后规则可执行，
green 稳定通过。两个 trial 都进证据，不隐去失败的那个。
"""

SIGNAL_TEXTS = (SIGNAL_TEXT_LITERAL, SIGNAL_TEXT_DIRECTIVE)
"""green 方依次尝试的信号文本（第一个通过期望即采纳；全部记录）。"""

E2E_TEMPERATURE = 0.0
"""真实运行观测温度：0 = 可复现（生产聊天默认 0.7）。

golden 双盲对比与用户故事 1 端到端都用 0：验收要证明的是**规则注入的因果
效应**，不是采样噪声。生产默认 0.7 下同一规则也有效但命中率有波动（A5
实测记录在报告/证据 notes 里）；无 key 时不跑，绝不伪造。
"""


def _now_iso() -> str:
    """证据时间戳（+08:00，秒级；只进证据，不进编译文本）。"""
    from datetime import datetime, timedelta, timezone

    return (
        datetime.now(timezone(timedelta(hours=8)))
        .replace(microsecond=0)
        .isoformat(timespec="seconds")
    )


def _filename_stamp() -> str:
    """证据文件名里的紧凑时间戳（+08:00）。"""
    from datetime import datetime, timedelta, timezone

    return datetime.now(timezone(timedelta(hours=8))).strftime("%Y%m%dT%H%M%S")


def _require_api_key() -> None:
    """加载 `.env` 并确认有 DeepSeek key；没有抛 `GoldenUnavailable`。"""
    from llm import get_api_key, load_env

    load_env()
    if not get_api_key():
        raise GoldenUnavailable(
            "没有 DEEPSEEK_API_KEY（仓库 .env 与 D:/VoxDesk/demo/.env 都没有）"
        )


def _temp_stores(base):
    """临时 SQLite：A1 事件库 + A4 晋升库（同一文件）+ 临时会话历史。"""
    import events
    import promote
    import store

    db = base / "events.db"
    return (
        events.EventStore(db),
        promote.PromotionStore(db),
        store.ConversationStore(base / "chats", base / "archive"),
        db,
    )


def _record_signal_and_promote(
    event_store, promotion, chats, *, text=SIGNAL_TEXT_DIRECTIVE
):
    """A2 形状的显式 dislike+format 信号 → A4 归档边界晋升（不调分类 LLM）。

    与真实写侧一致：先落一条会话（user 提问 + assistant 列表回答），
    `signals.record_signal` 写 `type="signal"` 事件，再在归档边界
    `promote("archive")`；显式 facets 走路由表直接产候选（ADR-0002 显式否定
    可直接晋升），不调用分类模型。返回可 JSON 序列化的摘要。
    """
    import signals

    stamp = _now_iso()
    conversation = chats.create(mode="general")
    conversation_id = conversation["id"]
    chats.append_turns(
        conversation_id,
        {"role": "user", "text": "给我三个提高睡眠质量的建议。", "source": "text",
         "created_at": stamp},
        {"role": "assistant", "text": "1. 固定作息\n2. 少看手机\n3. 规律运动", "sources": [],
         "tool_rounds": 0, "model": "fake-model", "llm_ms": 0, "created_at": stamp},
    )
    signal = signals.record_signal(
        event_store,
        chats,
        signal_type="dislike",
        conversation_id=conversation_id,
        response_index=1,
        facets=["format"],
        text=text,
    )
    result = promotion.promote(
        "archive", conversation_id=conversation_id, store=event_store, llm=None, mode="general"
    )
    return {
        "conversation_id": conversation_id,
        "signal_event_id": signal["event_id"],
        "changed": bool(result.get("changed")),
        "version_id": result.get("version_id"),
        "applied_candidate_ids": result.get("applied_candidate_ids") or [],
    }


def _compile_from_signal(signal_text: str) -> dict:
    """临时 SQLite 上走真实的 A2 → A4 → Compile，返回编译文本与晋升摘要。

    每次 trial 用独立临时库（不继承上一个 trial 的 Policy），保证「green 方
    注入的编译文本只由这一条用户纠正产生」；调用方拿到的是纯字符串/JSON，
    临时库随上下文销毁，绝不写仓库 `data/`（证据除外，见 `_write_evidence`）。
    """
    import tempfile

    with tempfile.TemporaryDirectory(prefix="voxdesk-signal-") as tmp:
        event_store, promotion, chats, _db = _temp_stores(Path(tmp))
        try:
            setup = _record_signal_and_promote(event_store, promotion, chats, text=signal_text)
            compiled = promotion.compile_current("general")
        finally:
            event_store.close()
            promotion.close()
    return {
        "signal_text": signal_text,
        "compiled_prefix": compiled,
        "rule_present": SIGNAL_TEXT_LITERAL in compiled,
        "promotion": setup,
    }


def _prompt_attempts() -> list[str]:
    """默认提问 + 备选提问（最多 `PROMPT_ATTEMPTS` 个；红方未复现才换）。"""
    default_prompt = default_scenarios()[0]["user_prompt"]
    return [default_prompt, *ALTERNATE_USER_PROMPTS][:PROMPT_ATTEMPTS]


def _validate_samples(samples: object) -> int:
    if samples is None:
        return DEFAULT_SAMPLES
    if isinstance(samples, bool) or not isinstance(samples, int):
        raise ValueError("samples 必须是整数")
    if not 1 <= samples <= 10:
        raise ValueError("samples 必须在 1–10 之间")
    return samples


def _write_evidence(directory, kind: str, payload: dict) -> str | None:
    """证据落盘（默认 `data/golden/`，gitignored，不进 git；写失败不伪造结果）。"""
    if directory is None:
        import paths

        directory = paths.DATA_DIR / "golden"
    try:
        target = Path(directory)
        target.mkdir(parents=True, exist_ok=True)
        path = target / f"{kind}-{_filename_stamp()}.json"
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return str(path)
    except OSError as exc:  # 证据写不进去不影响已经跑出的结果
        print(f"[goldenset] 证据落盘失败（结果仍打印）：{type(exc).__name__}: {exc}", flush=True)
        return None


def run_real_golden(*, samples: int | None = None, evidence_dir=None) -> dict:
    """真实模型双盲对比：临时晋升库走通 A2 → A4 → Compile，再跑 red/green。

    步骤：先找一条能稳定引出列表的提问（默认提问 + 最多 2 次备选，允许的
    调整；温度 0 以复现验收），红方不注入（只有 system 行为基线）。红方复现后，
    对 `SIGNAL_TEXTS` 中的每条用户纠正文本各跑一个独立 trial：临时 SQLite
    写入「不喜欢 + facets=["format"] + 该文本」信号 → `promote("archive")` →
    真实 `compile_current("general")` 作为 green 方的 system 前缀，再跑
    `samples` 个样本。**字面「别用列表」的 trial 也记录**（不隐去失败）；第一个
    通过期望的 trial 记为 accepted。红方换完提问仍不红 → `red_reproduced=False`，
    如实登记「未验证」，不伪造。

    返回 JSON 可序列化证据（模型、时间、样本数、红/绿命中数、逐样本摘录、
    trial 的编译文本）；`evidence_dir` 缺省写 `data/golden/`（gitignored）。
    """
    _require_api_key()
    from providers import DeepSeekLLM

    count = _validate_samples(samples)
    provider = DeepSeekLLM()  # 缺省 = 当前模板（默认 deepseek / deepseek-flash）
    attempts: list[dict] = []
    chosen_prompt: str | None = None
    for attempt_prompt in _prompt_attempts():
        scenario = {
            "name": "别用列表",
            "user_prompt": attempt_prompt,
            "expected": NO_LIST,
            "samples": count,
        }
        red = run_golden(scenario, provider, temperature=E2E_TEMPERATURE)  # 不注入（红方）
        attempts.append({"user_prompt": attempt_prompt, "red": red})
        if red["summary"]["list_hits"] > 0:
            chosen_prompt = attempt_prompt
            break
    trials: list[dict] = []
    accepted: dict | None = None
    if chosen_prompt is not None:
        scenario = {
            "name": "别用列表",
            "user_prompt": chosen_prompt,
            "expected": NO_LIST,
            "samples": count,
        }
        for signal_text in SIGNAL_TEXTS:
            trial = _compile_from_signal(signal_text)
            trial["green"] = run_golden(
                scenario,
                provider,
                compile_prefix=trial["compiled_prefix"],
                temperature=E2E_TEMPERATURE,
            )
            trials.append(trial)
            if accepted is None and trial["green"]["summary"]["expected_met"]:
                accepted = trial
    evidence = {
        "generated_at": _now_iso(),
        "kind": "golden-red-green",
        "provider": "deepseek",
        "model": getattr(provider, "model", None) or "unknown",
        "temperature": E2E_TEMPERATURE,
        "samples_per_side": count,
        "attempts": attempts,
        "red_reproduced": chosen_prompt is not None,
        "chosen_user_prompt": chosen_prompt,
        "trials": trials,
        "accepted_signal_text": accepted["signal_text"] if accepted is not None else None,
        "green_passed": accepted is not None,
        "notes": [
            "真实模型有随机性；温度 %.1f（可复现验收），每个方向 %d 个样本。"
            % (E2E_TEMPERATURE, count),
            (
                "红方已复现列表；green 方逐 trial 注入真实 compile_current。"
                if chosen_prompt is not None
                else "红方未复现列表（模型本来就不列清单）：golden 红未复现，未验证。"
            ),
            "字面「别用列表」的 trial 也保留在 trials 里：A3 显式 facet 的规则文本"
            "是『在 Policy 中加入回答格式约束：别用列表』（变更描述而非指令），"
            "真实模型会照旧列清单；这是跨票的规则可执行性问题，已记入报告。",
            "生产聊天默认温度 0.7；A5 预实验中同一规则在 0.7 下仍能压低列表率，"
            "但单次 3 样本有波动（偶发 1/3），故验收统一用 0 观测因果效应。",
        ],
    }
    evidence["evidence_path"] = _write_evidence(evidence_dir, "red-green", evidence)
    return evidence


def run_user_story_1(*, evidence_dir=None) -> dict:
    """真实模型模拟 spec M1 用户故事 1（连续三轮「别用列表」→ 之后不用列表；重启仍在）。

    每轮：先用**当前**编译前缀问一次 eliciting 提问（观察回答是否列表；温度
    `E2E_TEMPERATURE` 取 0 以便复现）→ 再记录一条「不喜欢 + 格式（别用列表，
    用自然段落说）」信号并在归档边界晋升（ADR-0002；显式否定可直接晋升，不
    严格等到第三轮——证据如实记录每轮）。三轮后关闭并重开同一个 SQLite
    （模拟重启），确认规则仍在，并用 2 个样本看回答是否不再用列表。
    返回 JSON 可序列化证据；`evidence_dir` 缺省写 `data/golden/`（gitignored）。
    """
    _require_api_key()
    from providers import DeepSeekLLM

    import tempfile

    provider = DeepSeekLLM()
    base_scenario = default_scenarios()[0]
    one_sample = {**base_scenario, "samples": 1}
    post_restart_scenario = {**base_scenario, "samples": 2}
    with tempfile.TemporaryDirectory(prefix="voxdesk-story1-") as tmp:
        event_store, promotion, chats, _db = _temp_stores(Path(tmp))
        rounds: list[dict] = []
        try:
            for round_index in (1, 2, 3):
                prefix = promotion.compile_current("general")
                observed = run_golden(
                    one_sample,
                    provider,
                    compile_prefix=prefix,
                    temperature=E2E_TEMPERATURE,
                )
                sample = observed["samples"][0]
                rounds.append(
                    {
                        "round": round_index,
                        "prefix_has_rule": SIGNAL_TEXT_LITERAL in prefix,
                        "reply_has_list": sample["has_list"],
                        "reply_excerpt": sample["text_excerpt"],
                    }
                )
                rounds[-1]["promotion"] = _record_signal_and_promote(
                    event_store, promotion, chats, text=SIGNAL_TEXT_DIRECTIVE
                )
            before_restart = promotion.compile_current("general")
        finally:
            event_store.close()
            promotion.close()
        # 重启：同一个 SQLite 文件重新打开（Persona/Policy/版本都在库里）。
        event_store2, promotion2, _chats2, _db2 = _temp_stores(Path(tmp))
        try:
            after_restart = promotion2.compile_current("general")
            final = run_golden(
                post_restart_scenario,
                provider,
                compile_prefix=after_restart,
                temperature=E2E_TEMPERATURE,
            )
        finally:
            event_store2.close()
            promotion2.close()
    evidence = {
        "generated_at": _now_iso(),
        "kind": "user-story-1",
        "provider": "deepseek",
        "model": getattr(provider, "model", None) or "unknown",
        "temperature": E2E_TEMPERATURE,
        "rounds": rounds,
        "rule_in_compile_before_restart": SIGNAL_TEXT_LITERAL in before_restart,
        "rule_in_compile_after_restart": SIGNAL_TEXT_LITERAL in after_restart,
        "post_restart_list_hits": final["summary"]["list_hits"],
        "post_restart_list_free": final["summary"]["list_free"],
        "post_restart_samples": [item["text_excerpt"] for item in final["samples"]],
        "third_round_no_list": not rounds[2]["reply_has_list"],
        "notes": [
            "显式否定按 ADR-0002 可直接晋升，规则从第二次问答起就可能生效（不严格等到第三轮）；"
            "证据如实记录每轮。",
            "端到端观测温度 0（可复现）；每轮 1 个样本、重启后 2 个样本，只验证链路与持久化，"
            "不表示稳定统计。",
        ],
    }
    evidence["passed"] = bool(
        evidence["rule_in_compile_after_restart"]
        and evidence["third_round_no_list"]
        and evidence["post_restart_list_hits"] == 0
    )
    evidence["evidence_path"] = _write_evidence(evidence_dir, "user-story-1", evidence)
    return evidence


# ------------------------------------------------- 隐式纠正流程（M1 用户故事 1/2）

IMPLICIT_STORY_SCENARIO_NAME = "implicit-story-1"
"""M1 用户故事 1（连说三次「别用列表」→ 第三轮起生效、重启仍在）的证据名。"""

IMPLICIT_LENGTH_SCENARIO_NAME = "implicit-length"
"""M1 用户故事 2（连说「太长了，说短点」×2 → 同类问题回答变短）的证据名。"""

IMPLICIT_ELICITING_PROMPT = "给我三个提高睡眠质量的建议。"
"""会自然引出列表的提问（红方基线 / 绿方复验都用它，保证同题可比）。"""

IMPLICIT_CORRECTION_TEXT = "别用列表。给我三个提高睡眠质量的建议。"
"""带隐式纠正的聊天消息：纠正句 + 同一个引出列表的提问（真实用户会这么说）。"""

LENGTH_ELICITING_PROMPT = "请详细介绍一下提高睡眠质量的三个方法，越具体越好。"
"""会自然引出长回答的提问（用户故事 2 的同类问题）。"""

LENGTH_CORRECTION_TEXT = "太长了，说短点。请详细介绍一下提高睡眠质量的三个方法。"
"""用户故事 2 的隐式纠正消息（长度：太长 / 说短点 + 同一提问）。"""

IMPLICIT_RULE_MARKERS = ("【规约】",)
"""编译前缀里出现「规约」段即视为规则已注入（规则文本由分类模型生成，措辞不固定）。"""


class _ZeroTemperatureLLM:
    """把 temperature 固定为 0 的 LLMProvider 代理（真实链路 + 可复现观测）。

    golden 端到端要证明的是**规则注入的因果效应**，不是采样噪声；生产聊天
    provider 默认 temperature=0.7，这里只改采样温度、其余（transport/模板/
    usage 归一化/工具循环）全部走真实 `DeepSeekLLM`。
    """

    def __init__(self, inner, temperature: float = 0.0) -> None:
        self._inner = inner
        self._temperature = float(temperature)

    @property
    def model(self):
        return getattr(self._inner, "model", None)

    def complete(
        self,
        messages,
        *,
        tools=None,
        max_rounds: int = 3,
        max_tokens: int = 900,
        temperature: float = 0.7,
    ):
        return self._inner.complete(
            messages,
            tools=tools,
            max_rounds=max_rounds,
            max_tokens=max_tokens,
            temperature=self._temperature,
        )


def _implicit_voice_app(base, provider):
    """真实 `VoiceApp.chat` 链路 + 临时 SQLite/会话目录（离线可注入 fake provider）。

    与生产组合根同样的注入面：`EventStore` 与 `PromotionStore` 同一 SQLite
    文件（ADR-0001）、事件库旁路、技能库临时目录（不读仓库 data/skills）。
    `tools=SearchTools()` 只是组合根形状（web=False 时不出网）；`recall_mode=off`
    让流程只依赖本轮与历史，不引入回忆干扰。返回 `(app, event_store, promotion)`。
    """
    import events as events_module
    import promote as promote_module
    import store as store_module
    from providers import SearchTools
    from skills import SkillStore
    import voice_app

    db = base / "events.db"
    event_store = events_module.EventStore(db)
    promotion = promote_module.PromotionStore(db)
    chats = store_module.ConversationStore(base / "chats", base / "archive")
    app = voice_app.VoiceApp(
        llm_provider=provider,
        event_store=event_store,
        promotion=promotion,
        skills=SkillStore(base / "skills"),
        recall_mode="off",
        tools=SearchTools(),
    )
    app.store = chats
    return app, event_store, promotion


def _ask(
    app,
    *,
    conversation_id: str | None,
    text: str,
) -> dict:
    """一轮真实聊天（web=False / speak=False），返回可写证据的摘要。"""
    result = app.chat(
        conversation_id=conversation_id or "",
        text=text,
        web=False,
        speak=False,
    )
    return {
        "conversation_id": result["conversation_id"],
        "reply": result["reply"],
        "reply_chars": len(result["reply"]),
        "has_list": has_list_markers(result["reply"]),
        "reply_excerpt": _excerpt(result["reply"]),
    }


def _compile_has_rule(promotion) -> bool:
    compiled = promotion.compile_current("general")
    return any(marker in compiled for marker in IMPLICIT_RULE_MARKERS)


def _implicit_provider(provider):
    """真实运行：缺 key 抛 GoldenUnavailable 后构造 DeepSeekLLM；注入则原样包装。"""
    if provider is not None:
        return provider
    _require_api_key()
    from providers import DeepSeekLLM

    return DeepSeekLLM()


def _run_implicit_scenario(*, samples: int, evidence_dir, provider, scenario: str) -> dict:
    """用户故事 1/2 的共用流程：红方基线 → 纠正轮 ×2 →（阈值晋升）→ 规则后样本。

    步骤（全部走真实 `VoiceApp.chat` + 临时库；`provider` 可注入 fake 做离网测试）：

    1. **红方基线**：`samples` 个**各自全新会话**的同题样本（无历史、无规则），
       记录列表命中 / 回答字符数。
    2. **纠正轮 ×2**：一个全新会话里，每轮发「隐式纠正句 + 同一问题」；轮 1 记
       信号 1（同 facet 隐式候选 1 条 < 阈值 2 → 不晋升，回复仍无规则），轮 2
       记信号 2。
    3. **规则轮 ×`samples`**：同一会话继续、**只发问题**（不带纠正句）——第三
       轮起轮开始前晋升，system 前缀含规则；绿方命中率反映**系统规则**而不是
       消息内指令。
    4. **重启**：同一 SQLite 重开后 (a) 同一会话继续 `samples` 次纯提问；
       (b) `samples` 个全新会话各问一次（Policy 是全局的）——持久化 + 跨会话生效。
    5. 返回 JSON 可序列化证据；`passed` 是**如实判据**，失败不粉饰。
    """
    import tempfile

    count = _validate_samples(samples)
    real_provider = _implicit_provider(provider)
    temperature_zero = _ZeroTemperatureLLM(real_provider)
    is_length = scenario == IMPLICIT_LENGTH_SCENARIO_NAME
    eliciting = LENGTH_ELICITING_PROMPT if is_length else IMPLICIT_ELICITING_PROMPT
    correction = LENGTH_CORRECTION_TEXT if is_length else IMPLICIT_CORRECTION_TEXT

    with tempfile.TemporaryDirectory(prefix="voxdesk-implicit-") as tmp:
        base = Path(tmp)
        app, event_store, promotion = _implicit_voice_app(base, temperature_zero)
        try:
            # 1) 红方基线：每个样本一个全新会话（无历史、无规则）
            baseline: list[dict] = []
            for _ in range(count):
                turn = _ask(app, conversation_id="", text=eliciting)
                turn["rule_in_prefix"] = _compile_has_rule(promotion)
                baseline.append(turn)

            # 2) 纠正轮 ×2：独立会话，每轮「隐式纠正 + 同一问题」
            correction_rounds: list[dict] = []
            conversation_id = ""
            for round_index in (1, 2):
                turn = _ask(app, conversation_id=conversation_id, text=correction)
                conversation_id = turn["conversation_id"]
                turn["round"] = round_index
                turn["rule_in_prefix"] = _compile_has_rule(promotion)
                turn["signal_events"] = len(event_store.list_events("signal"))
                turn["candidate_events"] = len(event_store.list_events("candidate"))
                correction_rounds.append(turn)

            # 3) 规则轮：同一会话继续、只发问题（第三轮起轮开始前晋升）
            rule_rounds: list[dict] = []
            for index in range(count):
                turn = _ask(app, conversation_id=conversation_id, text=eliciting)
                conversation_id = turn["conversation_id"]
                turn["round"] = index + 3  # 会话里的真实轮次（纠正轮占 1/2）
                turn["rule_in_prefix"] = _compile_has_rule(promotion)
                turn["signal_events"] = len(event_store.list_events("signal"))
                rule_rounds.append(turn)
            compiled_before_restart = promotion.compile_current("general")
            versions_before_restart = len(promotion.list_versions())
        finally:
            event_store.close()
            promotion.close()

        # 4) 重启：同一个 SQLite 重新打开（Persona/Policy/版本都在库里）
        app2, event_store2, promotion2 = _implicit_voice_app(base, temperature_zero)
        try:
            after_restart_rule = _compile_has_rule(promotion2)
            post_restart: list[dict] = []  # (a) 同一会话继续纯提问
            for index in range(count):
                turn = _ask(app2, conversation_id=conversation_id, text=eliciting)
                conversation_id = turn["conversation_id"]
                turn["round"] = index + 3 + count
                turn["rule_in_prefix"] = _compile_has_rule(promotion2)
                post_restart.append(turn)
            post_restart_fresh: list[dict] = []  # (b) 全新会话（Policy 全局生效）
            for _ in range(count):
                turn = _ask(app2, conversation_id="", text=eliciting)
                turn["rule_in_prefix"] = _compile_has_rule(promotion2)
                post_restart_fresh.append(turn)
            compiled_after_restart = promotion2.compile_current("general")
        finally:
            event_store2.close()
            promotion2.close()

    def _hits(turns: list[dict]) -> int:
        return sum(1 for turn in turns if turn["has_list"])

    def _lengths(turns: list[dict]) -> list[int]:
        return [turn["reply_chars"] for turn in turns]

    def _mean(values: list[int]) -> float:
        return round(sum(values) / len(values), 1) if values else 0.0

    baseline_hits = _hits(baseline) if not is_length else 0
    rule_hits = _hits(rule_rounds) if not is_length else 0
    post_restart_hits = _hits(post_restart) if not is_length else 0
    post_restart_fresh_hits = _hits(post_restart_fresh) if not is_length else 0
    evidence: dict = {
        "generated_at": _now_iso(),
        "kind": scenario,
        "provider": "deepseek" if provider is None else type(provider).__name__,
        "model": getattr(real_provider, "model", None) or "unknown",
        "temperature": 0.0,
        "samples_per_side": count,
        "user_prompt": eliciting,
        "correction_text": correction,
        "baseline": baseline,
        "correction_rounds": correction_rounds,
        "rule_rounds": rule_rounds,
        "post_restart": post_restart,
        "post_restart_fresh": post_restart_fresh,
        "signal_events_after_corrections": (
            correction_rounds[-1]["signal_events"] if correction_rounds else 0
        ),
        "candidate_events_after_corrections": (
            correction_rounds[-1]["candidate_events"] if correction_rounds else 0
        ),
        "rule_in_compile_before_restart": any(
            marker in compiled_before_restart for marker in IMPLICIT_RULE_MARKERS
        ),
        "rule_in_compile_after_restart": after_restart_rule,
        "versions_before_restart": versions_before_restart,
        "compiled_snippet": compiled_after_restart[:800],
        "notes": [
            "端到端走真实 VoiceApp.chat（web=False、speak=False）+ 临时 EventStore/"
            "PromotionStore（同一 SQLite，模拟重启）；temperature 固定 0 以观测因果效应，"
            "生产聊天默认 0.7。",
            "纠正轮 1/2 每轮都带同一个引出问题；规则轮与重启后**只发问题**（不带纠正句），"
            "因此绿方命中率反映的是**系统规则**而不是消息内指令。",
            "红方基线用各自**全新会话**（无历史/无规则）；绿方的 post_restart 是同一会话"
            "继续，post_restart_fresh 是全新会话（Policy 全局生效、非会话局部）。",
            "窄口径列表判定 = goldenset.has_list_markers（行首列表标记/行首中文序号）。",
        ],
    }
    if is_length:
        baseline_lengths = _lengths(baseline)
        rule_lengths = _lengths(rule_rounds)
        post_restart_lengths = _lengths(post_restart)
        post_restart_fresh_lengths = _lengths(post_restart_fresh)
        evidence.update(
            {
                "baseline_chars": baseline_lengths,
                "baseline_mean_chars": _mean(baseline_lengths),
                "rule_round_chars": rule_lengths,
                "rule_round_mean_chars": _mean(rule_lengths),
                "post_restart_chars": post_restart_lengths,
                "post_restart_mean_chars": _mean(post_restart_lengths),
                "post_restart_fresh_chars": post_restart_fresh_lengths,
                "post_restart_fresh_mean_chars": _mean(post_restart_fresh_lengths),
                "correction_round_chars": _lengths(correction_rounds),
            }
        )
        baseline_mean = evidence["baseline_mean_chars"] or 1.0
        evidence["passed"] = bool(
            evidence["rule_in_compile_before_restart"]
            and evidence["rule_in_compile_after_restart"]
            and baseline_lengths
            and evidence["post_restart_mean_chars"] < baseline_mean * 0.8
            and evidence["post_restart_fresh_mean_chars"] < baseline_mean * 0.8
        )
        evidence["summary"] = {
            "baseline_mean_chars": evidence["baseline_mean_chars"],
            "post_restart_mean_chars": evidence["post_restart_mean_chars"],
            "post_restart_fresh_mean_chars": evidence["post_restart_fresh_mean_chars"],
            "expected": (
                "接续会话与全新会话的平均字符数都 < 基线 * 0.8（规则注入且重启仍在）"
            ),
            "expected_met": evidence["passed"],
        }
    else:
        evidence.update(
            {
                "baseline_list_hits": baseline_hits,
                "baseline_sample_count": len(baseline),
                "red_reproduced": baseline_hits > 0,
                "rule_round_list_hits": rule_hits,
                "rule_round_sample_count": len(rule_rounds),
                "post_restart_list_hits": post_restart_hits,
                "post_restart_sample_count": len(post_restart),
                "post_restart_fresh_list_hits": post_restart_fresh_hits,
                "post_restart_fresh_sample_count": len(post_restart_fresh),
                "correction_round_list_hits": _hits(correction_rounds),
            }
        )
        evidence["passed"] = bool(
            evidence["rule_in_compile_before_restart"]
            and evidence["rule_in_compile_after_restart"]
            and evidence["red_reproduced"]
            and rule_hits == 0
            and post_restart_hits == 0
            and post_restart_fresh_hits == 0
        )
        evidence["summary"] = {
            "baseline_list_hits": baseline_hits,
            "rule_round_list_hits": rule_hits,
            "post_restart_list_hits": post_restart_hits,
            "post_restart_fresh_list_hits": post_restart_fresh_hits,
            "expected": (
                "红方复现且规则注入/重启后（接续会话 + 全新会话）列表命中均为 0"
            ),
            "expected_met": evidence["passed"],
        }
    evidence["evidence_path"] = _write_evidence(evidence_dir, scenario, evidence)
    return evidence


def run_implicit_story(*, samples: int | None = None, evidence_dir=None, provider=None) -> dict:
    """真实模型模拟 M1 用户故事 1（隐式纠正 → 阈值 → 第三轮起生效 → 重启仍在）。

    全部走真实 `VoiceApp.chat` 路径：轮 1/2 用户说「别用列表」各记一条隐式
    信号（同 facet 候选 <2 → 不晋升）；轮 3 开始前晋升，system 前缀含可执行
    规则，之后同题回答不再出现列表；重启（同 SQLite 重开）后规则仍在。
    `provider` 可注入 fake 做离网测试；不传时用真实 `DeepSeekLLM`（缺 key 抛
    `GoldenUnavailable`，登记「未验证」不伪造）。
    """
    return _run_implicit_scenario(
        samples=_validate_samples(samples),
        evidence_dir=evidence_dir,
        provider=provider,
        scenario=IMPLICIT_STORY_SCENARIO_NAME,
    )


def run_implicit_length(*, samples: int | None = None, evidence_dir=None, provider=None) -> dict:
    """真实模型模拟 M1 用户故事 2（隐式长度纠正 ×2 → 同类问题回答明显变短）。

    先问 3 次同类问题记录基线字符数；两次「太长了，说短点」记两条隐式信号
    （同 facet 候选达阈值）→ 之后同题回答字符数对比基线明显变短；重启后仍短。
    其余同 `run_implicit_story`（真实 `VoiceApp.chat`；fake provider 可离线跑）。
    """
    return _run_implicit_scenario(
        samples=_validate_samples(samples),
        evidence_dir=evidence_dir,
        provider=provider,
        scenario=IMPLICIT_LENGTH_SCENARIO_NAME,
    )


def main(argv=None) -> int:
    """真实 golden 运行入口（无 key 时打印「未验证」并返回 2，不伪造结果）。

    退出码：0 = 绿方通过且红方复现；1 = 绿方失败；2 = 无 key（未验证）；
    3 = 红方未复现（未验证）。`--implicit` 只跑隐式纠正流程（用户故事 1/2），
    默认在显式信号红/绿对比与用户故事 1 之后补跑这两个隐式流程。
    """
    import argparse

    parser = argparse.ArgumentParser(description="VoxDesk golden set（真实模型红/绿对比）")
    parser.add_argument("--samples", type=int, default=None, help="每个方向的样本数（默认 3）")
    parser.add_argument("--evidence-dir", default=None, help="证据目录（默认 data/golden/）")
    parser.add_argument("--skip-e2e", action="store_true", help="跳过用户故事 1 的模拟")
    parser.add_argument(
        "--implicit", action="store_true", help="只跑隐式纠正流程（用户故事 1/2）"
    )
    args = parser.parse_args(argv)
    if args.implicit:
        return _run_implicit_main(args)

    try:
        golden = run_real_golden(samples=args.samples, evidence_dir=args.evidence_dir)
    except GoldenUnavailable as exc:
        print(f"golden 未验证：{exc}", flush=True)
        return 2
    print(json.dumps(golden, ensure_ascii=False, indent=2), flush=True)
    status = 0 if golden["green_passed"] else 1
    if not golden["red_reproduced"]:
        print("golden 红未复现：按 spec 登记为未验证，不伪造。", flush=True)
        status = 3
    if args.skip_e2e:
        return status
    try:
        story = run_user_story_1(evidence_dir=args.evidence_dir)
    except GoldenUnavailable as exc:
        print(f"用户故事 1 未验证：{exc}", flush=True)
        return status
    print(json.dumps(story, ensure_ascii=False, indent=2), flush=True)
    if not story["passed"]:
        status = 1
    implicit_status = _run_implicit_main(args)
    return status if implicit_status == 0 else 1


def _run_implicit_main(args) -> int:
    """跑隐式纠正流程（用户故事 1/2）；无 key 返回 2（未验证），全过返回 0。"""
    status = 0
    for runner, label in (
        (run_implicit_story, "用户故事 1（隐式纠正→阈值→重启仍在）"),
        (run_implicit_length, "用户故事 2（隐式长度纠正→回答变短）"),
    ):
        try:
            evidence = runner(samples=args.samples, evidence_dir=args.evidence_dir)
        except GoldenUnavailable as exc:
            print(f"{label} 未验证：{exc}", flush=True)
            return 2
        print(json.dumps(evidence, ensure_ascii=False, indent=2), flush=True)
        if not evidence["passed"]:
            status = 1
    return status


if __name__ == "__main__":
    raise SystemExit(main())


