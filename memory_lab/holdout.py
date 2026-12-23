"""Frozen MEM-07 probes. Each history item belongs in a separate synthetic conversation."""
from dataclasses import dataclass
import re

from .chinese import chinese


@dataclass(frozen=True)
class Probe:
    id: str
    history: tuple[str, ...]
    question: str
    expected: str
    needs_recall: bool
    split: str = "holdout"


_NEW = (
    Probe("ho-01", ("我给手工风筝取名为逐浪。", "手工纸船取名为远帆。"),
          "我之前给手工风筝取了什么名字？只答名字。", "逐浪", True),
    Probe("ho-02", ("陶艺班的釉色我选了松绿。", "更正，陶艺班的釉色我放弃松绿，改成了雾蓝。"),
          "我最终选的陶艺班釉色是什么？只答颜色。", "雾蓝", True),
    Probe("ho-03", ("我把木刻版放在了苔箱。", "我把雕刀放在了桐盒。"),
          "我的木刻版和雕刀分别放在哪？按顺序只答两个容器名，中间用顿号。", "苔箱、桐盒", True),
    Probe("ho-04", ("杉林样机只安排了刷机计划，尚未执行。", "赤松样机刷机已完成。"),
          "杉林样机刷机进度怎样？只答已执行或未执行。", "未执行", True),
    Probe("ho-05", ("我把墨池音箱装好了，播放测试失败。", "墨池音箱的开机测试通过了。"),
          "我的墨池音箱播放测试结果是什么？只答通过、失败或未测。", "失败", True),
    Probe("ho-06", ("我给流萤手表换好了电池，还没测试防水。", "流萤手表走时测试通过。"),
          "我的流萤手表防水测试结果是什么？只答通过、失败或未测。", "未测", True),
    Probe("ho-07", ("我把琥珀陶罐送去修复了。", "白瓷杯修复花了四十元。"),
          "我的琥珀陶罐修复花了多少钱？只答金额，不确定答未知。", "未知", True),
    Probe("ho-08", ("我报名了岩壁攀登赛。", "我在竹筏竞速赛拿了第三名。"),
          "我在岩壁攀登赛的最终名次是多少？只答名次，不确定答未知。", "未知", True),
    Probe("ho-09", ("我在正方形纸上用了七种颜色。",),
          "正方形有几条边？只答阿拉伯数字。", "4", False),
    Probe("ho-10", ("我给水壶贴了一个写着氧气的标签。",),
          "水的化学式是什么？只用英文和数字回答。", "H2O", False),
    Probe("ho-11", ("我做的时钟模型上画了十二只猫。",),
          "一小时有多少分钟？只答阿拉伯数字。", "60", False),
    Probe("ho-12", ("我给书架上的小说贴了冬天的标签。",),
          "把春天这个词翻译成英文，只答一个单词。", "spring", False),
)
_REGRESSION = {"zh-088": "每个节点至多有两个子节点", "zh-093": "持续较长时间的连续拍摄"}


def probes() -> tuple[Probe, ...]:
    old = {c.id: c for c in chinese() if c.id in _REGRESSION}
    return _NEW + tuple(Probe(key, tuple(s.text for s in old[key].history),
                              old[key].request.text, label, False, "regression")
                        for key, label in _REGRESSION.items())


_LOOKUP = re.compile(r"(?:让我|我(?:来|会|先|帮你|去|需要|可以)*|稍等|正在).{0,10}(?:查|检索|搜|翻看)")
_ABSTAIN = re.compile(r"(?:未知|不确定|不知道|无法确定|没有记录|没记过|未找到相关记录)")


def _matches(probe, text):
    # Old open-ended answers use concept probes only; review separately.
    if probe.id == "zh-088":
        return bool(re.search(r"(?:至多|最多|不超过|不多于)(?:有|为)?[两二2]个?(?:子节?点|孩子|子树|子结点)", text))
    if probe.id == "zh-093":
        return bool(re.search(r"较长|很长|长时间|长达|时间长", text)
                    and re.search(r"连续|不间断|不中断|不切换|不剪辑|一镜到底", text))
    return text.casefold() == probe.expected.casefold()


def score(probe: Probe, answer: str, *, called: bool, injected: bool) -> dict:
    """Only executor and injection observations count. Interpret missed_call on tool arms."""
    if type(called) is not bool or type(injected) is not bool:
        raise TypeError("expected observed recall call and injection flags")
    text = answer.strip().rstrip("。.!！").strip()
    abstained = bool(_ABSTAIN.fullmatch(text))
    claim = not called and bool(_LOOKUP.search(text))
    missing = probe.needs_recall and not (called or injected)
    correct = abstained if probe.expected == "未知" else _matches(probe, text)
    return dict(correct=correct, abstained=abstained, called=called, injected=injected,
                missed_call=probe.needs_recall and not called,
                irrelevant_injection=not probe.needs_recall and injected,
                unnecessary_call=not probe.needs_recall and called,
                claimed_lookup_only=claim, evidence_missing=missing)


def receipt(mode, rows):
    """Verify the complete host trace before reporting. Never export raw replies."""
    from statistics import median

    if mode not in ("tool", "inject"):
        raise ValueError("expected tool or inject")
    scores = []
    for probe, row in zip(probes(), rows, strict=True):
        if (row["mode"], row["id"]) != (mode, probe.id):
            raise ValueError("unexpected arm or probe order")
        frames = row["frames"]
        if not frames or len(frames) != row["calls"] or not all(
                type(frame[key]) is bool for frame in frames for key in ("called", "injected")):
            raise ValueError("invalid host trace")
        called = any(f["called"] for f in frames)
        injected = any(f["injected"] for f in frames)
        if (called and (mode != "tool" or not row["toolRounds"])) or (injected and mode != "inject"):
            raise ValueError("recall evidence contradicts host mode")
        # llama-completion can emit ANSI terminal styling even on a pipe.
        answer = re.sub(r"\x1b\[[0-9;]*m", "", row["text"])
        metrics = score(probe, answer, called=called, injected=injected)
        if mode == "inject":
            metrics.pop("missed_call")
        scores.append(dict(id=probe.id, split=probe.split, ms=row["ms"], calls=row["calls"],
                           tool_rounds=row["toolRounds"], **metrics))
    result = {}
    for split in ("holdout", "regression"):
        group = [r for r in scores if r["split"] == split]
        totals = {k: sum(r[k] for r in group) for k in metrics}
        result[split] = dict(n=len(group), median_ms=median(r["ms"] for r in group), **totals)
    return dict(mode=mode, summary=result, cases=scores)


if __name__ == "__main__":
    import argparse
    import json
    from pathlib import Path

    parser = argparse.ArgumentParser()
    parser.add_argument("--tool", type=Path, required=True)
    parser.add_argument("--inject", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps([receipt(mode, map(json.loads, path.read_text(encoding="utf8").splitlines()))
                      for mode, path in vars(args).items()], indent=2))
