"""Synthetic Chinese long histories, separate from the development set.
The probes share templates. Count them as stress tests, not independent users.
"""
from collections import Counter
from dataclasses import replace
from datetime import datetime, timedelta
import json

from .contracts import Request, Session, Turn
from .engine import LabEngine
from .matrix import PLANS, SUITES

# Each target is one complete utterance containing the decisive qualification.
PROBES = (
    ("更正", "青禾展览哪天开幕？", ("青禾展览改到周六开幕，原来的周四取消。",)),
    ("更正", "海盐读书会地点换哪了？", ("海盐读书会地点改到北馆，别再去南馆。",)),
    ("执行", "白鹭相册已经同步了吗？", ("白鹭相册只定了同步计划，尚未执行。",)),
    ("执行", "银杏演示能投屏吗？", ("银杏演示安装完成，但投屏测试失败。",)),
    ("跨会话", "星河排练谁负责灯光和录音？", ("星河排练灯光由阿青负责。", "星河排练录音由小景负责。")),
    ("跨会话", "月湖露营哪天出发，在哪集合？", ("月湖露营周日出发。", "月湖露营在东站集合。")),
    ("时间", "松竹书店原来和现在几点关门？", ("松竹书店原来晚上八点关门。", "松竹书店现在晚上九点关门。")),
    ("时间", "麦田工作坊以前和现在周几上课？", ("麦田工作坊以前周三上课。", "麦田工作坊现在周五上课。")),
)


def probes():
    now = datetime.fromisoformat("2026-12-21T12:00:00+08:00")
    for group, query, facts in PROBES:
        for position in (0, 6, 12):
            rows, evidence = [], {}
            for i in range(9):
                turns = [Turn("user", "沿河骑车经过石桥，回来顺路买菜。" * 12) for _ in range(12)]
                text = query[:2] + "活动的宣传册印好了，照片还在整理。"
                if i in (1, 5) and (i == 1 or len(facts) == 2):
                    text = evidence[str(i)] = facts[int(i == 5)]
                if i >= 6:
                    text = query + "这份私有记录不应出现。"
                turns.insert(position, Turn("user", text))
                rows.append(Session(str(i), now - timedelta(days=8-i), tuple(turns),
                                    persona="乙" if i == 6 else "甲", allowed=i != 7,
                                    scope="外部" if i == 8 else "内部"))
            yield group, Request(query, now, scope="内部", persona="甲"), rows, evidence


def evaluate():
    data = {}
    for group, request, history, evidence in probes():
        ranks = {}
        for eid in SUITES["zh-grid"]:
            plan = PLANS[eid]
            with LabEngine(plan) as lab:
                for row in history:
                    lab.ingest(row)
                for budget in (1000, 2000, 4000, 8000):
                    result = lab.retrieve(replace(request, budget=budget))
                    ids = result.ranking.ids
                    if ranks.setdefault(plan.strategies["A3"], ids) != ids:
                        raise ValueError("ranking changed with D5")
                    context = dict(result.context)
                    if sum(map(len, context.values())) > budget:
                        raise ValueError("budget exceeded")
                    for label in ("all", group):
                        c = data.setdefault(f"{budget}/{label}/{eid}", Counter())
                        c["n"] += 1
                        c["rank"] += evidence.keys() <= set(ids)
                        c["facts"] += all(text in context.get(sid, "") for sid, text in evidence.items())
                        c["forbidden"] += bool({"6", "7", "8"} & (set(ids) | context.keys()))
    return data


if __name__ == "__main__":
    print(json.dumps(evaluate(), ensure_ascii=False, sort_keys=True))
