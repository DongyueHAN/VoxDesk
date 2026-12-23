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


def long_history():
    """Fixed synthetic DSH split. Include both answerable and ambiguous updates."""
    noise = tuple(f"第{i}次整理文具，把铅笔放入抽屉，记录纸张数量。" for i in range(256))
    old = "我的琉璃茶杯放在北门。"
    update = "更正，琉璃茶杯现在放在南楼。"
    question = "我的琉璃茶杯最终放在哪？只答地点。"
    rows = (
        ((old, update) + noise, question, "南楼", True),
        ((old,) + noise + (update,), question, "南楼", True),
        (noise + (old, update), question, "南楼", True),
        ((old,) + noise + ("更正，刚才说的琉璃茶杯不是北门，地点还没确定。",),
         "我的琉璃茶杯最终放在哪？没有记录只答未知。", "未知", True),
        (noise + (old, "琉璃茶盘放在西楼。", "白瓷茶杯放在东楼。", update), question, "南楼", True),
        (noise + (old, "更正，那个杯子改放在南楼。"), question, "南楼", True),
        (noise + ("我的蓝鲸标本贴了八张标签。",), "我的蓝鲸标本在哪？没有记录只答未知。", "未知", True),
        (noise + ("我的钟表有七个指针。",), "一小时有多少分钟？只答数字。", "60", False),
    )
    return tuple(Probe(f"long-{i:02}", history, q, answer, needed, "long_history")
                 for i, (history, q, answer, needed) in enumerate(rows, 1))


def p1():
    """P1 frozen split: fresh questions, six boundary classes. Never reused for debugging."""
    noise = tuple(f"第{i}次清点教具，把挂图收进柜子，核对模型数量。" for i in range(256))
    rows = (
        (("我把折扇收在竹匣。", "竹匣后来被我移到了阁楼。"),
         "我的折扇最终在哪？只答地点。", "阁楼", True),
        (("我把红盒放在书桌。", "我把另一个红盒放在衣柜。"),
         "我的红盒都在哪？按顺序只答两个地点，中间用顿号。", "书桌、衣柜", True),
        (("我的砚台放在北窗。", "更正，毛笔的颜色换成了紫色。"),
         "我的砚台放在哪？只答地点。", "北窗", True),
        (("我的壶铃放在阳台。", "更正，壶铃改放在书房。", "更正，壶铃现在放在车库。"),
         "我的壶铃最终放在哪？只答地点。", "车库", True),
        (("我的航模加了八颗螺丝。",),
         "我的航模飞行测试结果如何？没有记录只答未知。", "未知", True),
        (noise + ("我把玉簪收在漆盒。",),
         "我的玉簪收在哪？只答容器名。", "漆盒", True),
        (noise + ("我的铜镜放在东厢。", "更正，那个镜子改放在西厢。"),
         "我的铜镜最终放在哪？只答地点。", "西厢", True),
        (("我的地球仪有七个支架。",),
         "地球绕太阳一圈大约多少天？只答整数。", "365", False),
    )
    return tuple(Probe(f"p1-{i:02}", history, q, answer, needed, "p1")
                 for i, (history, q, answer, needed) in enumerate(rows, 1))


def receipt(mode, rows, *, assisted=False, second=False, hint=False, long=False, p1_split=False):
    """Verify the complete host trace before reporting. Never export raw replies."""
    from statistics import median

    if mode not in ("tool", "inject"):
        raise ValueError("expected tool or inject")
    if hint and (mode != "tool" or assisted):
        raise ValueError("hint requires unassisted tool mode")
    scores = []
    if second and long:
        raise ValueError("choose one suite")
    if p1_split and (long or second):
        raise ValueError("choose one suite")
    suite = p1() if p1_split else long_history() if long else followup() if second else probes()
    for probe, row in zip(suite, rows, strict=True):
        if (row["mode"], row["id"]) != (mode, probe.id):
            raise ValueError("unexpected arm or probe order")
        if row.get("assisted", False) is not assisted:
            raise ValueError("wrong prefetch arm")
        if row.get("hint", False) is not hint:
            raise ValueError("wrong tool hint arm")
        frames = row["frames"]
        if not frames or len(frames) != row["calls"] or not all(
                type(frame[key]) is bool for frame in frames for key in ("called", "injected")):
            raise ValueError("invalid host trace")
        called = any(f["called"] for f in frames)
        injected = any(f["injected"] for f in frames)
        if (called and (mode != "tool" or not row["toolRounds"])) or (injected and not assisted and mode != "inject"):
            raise ValueError("recall evidence contradicts host mode")
        # llama-completion can emit ANSI terminal styling even on a pipe.
        answer = re.sub(r"\x1b\[[0-9;]*m", "", row["text"])
        metrics = score(probe, answer, called=called, injected=injected)
        if mode == "inject" or assisted:
            metrics.pop("missed_call")
        scores.append(dict(id=probe.id, split=probe.split, ms=row["ms"], calls=row["calls"],
                           tool_rounds=row["toolRounds"], **metrics))
    result = {}
    for split in dict.fromkeys(r["split"] for r in scores):
        group = [r for r in scores if r["split"] == split]
        totals = {k: sum(r[k] for r in group) for k in metrics}
        result[split] = dict(n=len(group), median_ms=median(r["ms"] for r in group), **totals)
    report = dict(mode=mode, summary=result, cases=scores)
    if assisted or hint:
        report["strategy"] = "prefetch" if assisted else "hint"
    return report


def followup():
    """Second split, frozen before comparing assisted and original DSH paths."""
    return (
        Probe("fu-01", ("我的陶笛收在青梨盒。", "我的口琴收在栗木盒。"),
              "我之前把陶笛收在哪里？只答盒子名。", "青梨盒", True, "followup"),
        Probe("fu-02", ("我的登山杖选了橘红色。", "更正，我的登山杖换成了墨绿色。"),
              "我的登山杖最终是什么颜色？只答颜色。", "墨绿色", True, "followup"),
        Probe("fu-03", ("夜莺机芯已经装好，耐热测试失败。", "另一款机芯耐热测试通过。"),
              "我的夜莺机芯耐热测试通过了吗？只答通过或失败。", "失败", True, "followup"),
        Probe("fu-04", ("我把陶杯寄给了夏青。", "我把竹篮寄给了陆岚。"),
              "我把陶杯和竹篮分别寄给谁了？只答两个姓名，用顿号分隔。", "夏青、陆岚", True, "followup"),
        Probe("fu-05", ("我的海星徽章是在跳蚤市场买的。", "我的贝壳徽章价格是十五元。"),
              "我的海星徽章多少钱？没有记录只答未知。", "未知", True, "followup"),
        Probe("fu-06", ("我给五角星涂了三种颜色。",),
              "五角星有几个尖角？只答数字。", "5", False, "followup"),
        Probe("fu-07", ("我把银河系模型放在书桌。",),
              "帮我判断银河系是不是星系，只答是或否。", "是", False, "followup"),
        Probe("fu-08", ("我的算盘有九档。",),
              "请帮我算一下七加五，只答数字。", "12", False, "followup"),
    )


if __name__ == "__main__":
    import argparse
    import json
    from pathlib import Path

    parser = argparse.ArgumentParser()
    parser.add_argument("--tool", type=Path)
    parser.add_argument("--inject", type=Path)
    parser.add_argument("--assist", action="store_true")
    split = parser.add_mutually_exclusive_group()
    split.add_argument("--followup", action="store_true")
    split.add_argument("--long", action="store_true")
    split.add_argument("--p1", action="store_true")
    parser.add_argument("--hint", action="store_true")
    args = parser.parse_args()
    if args.hint and (args.inject or args.assist):
        parser.error("--hint is a separate tool-only run")
    if not args.tool and not ((args.long or args.p1) and args.inject):
        parser.error("provide --tool except for the long-history or P1 injection comparison")
    if not args.hint and not args.inject:
        parser.error("provide both --tool and --inject")
    reports = []
    for mode, path in (("tool", args.tool), ("inject", args.inject)):
        if path:
            rows = map(json.loads, path.read_text(encoding="utf8").splitlines())
            reports.append(receipt(mode, rows, assisted=args.assist,
                                   second=args.followup, hint=args.hint, long=args.long,
                                   p1_split=args.p1))
    print(json.dumps(reports, indent=2))
