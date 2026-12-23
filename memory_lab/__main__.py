"""Run from repository root using python -m memory_lab."""

import argparse
from pathlib import Path

from .matrix import PLANS, SUITES
from .runner import run


def main():
    p = argparse.ArgumentParser(description="离线记忆检索实验，默认不联网")
    p.add_argument("--dataset", choices=("zh", "longmemeval", "locomo"), default="zh")
    p.add_argument("--data", type=Path, default=Path(".scratch/memory-lab/data"))
    p.add_argument("--output", type=Path, default=Path("out/memory-runs"))
    selection = p.add_mutually_exclusive_group()
    selection.add_argument("--experiments", nargs="+", choices=list(PLANS))
    selection.add_argument("--suite", choices=SUITES)
    selection.add_argument("--compose", nargs="+", metavar="AXIS=NAME",
                           help="从 EXP-0083 默认值按轴替换插件")
    selection.add_argument("--plugins", action="store_true", help="列出可执行插件及依赖")
    p.add_argument("--list", action="store_true")
    p.add_argument("--fetch", action="store_true", help="允许下载所选公开集并校验")
    p.add_argument("--limit", type=int)
    p.add_argument("--budget", type=int, default=2000)
    p.add_argument("--jobs", type=int, default=1)
    p.add_argument("--k", type=int, default=5)
    p.add_argument("--candidate-k", type=int, help="插件粗召回候选上限")
    p.add_argument("--rerank-k", type=int, help="插件精排保留数，也是排名评分截点")
    p.add_argument("--context-k", type=int, help="插件最多交付片段数")
    p.add_argument("--context-budget", type=int, help="插件交付正文总字符预算")
    host = p.add_mutually_exclusive_group()
    host.add_argument(
        "--scripted", action="store_true", help="用固定脚本测试宿主决策流程，无真实模型"
    )
    host.add_argument("--replay-path", type=Path)
    args = vars(p.parse_args())
    suite = args.pop("suite")
    if args.pop("plugins"):
        import json
        from .plugins import default_registry
        print(json.dumps(default_registry().catalog(), indent=2))
        return
    if args["compose"]:
        choices = {}
        for assignment in args["compose"]:
            axis, sep, value = assignment.partition("=")
            if not sep or axis in choices or not value:
                p.error(f"expected one choice per axis: {assignment}")
            choices[axis] = value
        args["compose"] = choices
        args["experiments"] = []
    elif suite:
        args["experiments"] = list(SUITES[suite])
    elif not args["experiments"]:
        args["experiments"] = ["EXP-0005", "EXP-0006"]
    if args.pop("list"):
        for eid, plan in PLANS.items():
            print(eid, plan.status, plan.name)
        return
    try:
        _, report = run(**args)
    except (ValueError, FileNotFoundError, KeyError) as err:
        p.error(str(err))
    for eid, data in report.items():
        s = data["all"]
        print(
            eid,
            f"n={s['n']} positives={s['positives']} recall={s['recall']} complete={s['complete']}",
        )


if __name__ == "__main__":
    main()
