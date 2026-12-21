"""Paired MEM-02 audit. Run with python -m memory_lab.paired <memory-lab directory>."""
from collections import defaultdict
import json
from pathlib import Path
import sys

from .datasets import longmemeval
from .engine import render
from .matrix import PLANS
from .runner import digest


def checked(path):
    checks = json.loads((path / "checksums.json").read_bytes())
    for name in ("manifest.json", "cases.jsonl", "summary.json"):
        if digest(path / name) != checks[name]:
            raise ValueError(f"invalid {path / name}")
    with (path / "cases.jsonl").open(encoding="utf8") as lines:
        for line in lines:
            yield json.loads(line)


def audit(root):
    runs = root / "runs"
    old = {(r["id"], r["experiment"]): r for r in checked(runs / "RUN-20261220-007")}
    entries, ranks, violations = {}, {}, defaultdict(list)
    repeated = 0
    for i in range(1, 11):
        path = runs / f"RUN-20261221-{i:03}"
        meta = json.loads((path / "manifest.json").read_bytes())
        budget = meta["config"]["budget"]
        for r in checked(path):
            q, exp = r["id"], r["experiment"]
            n = int(exp[-4:])
            family = 38 if n < 42 else 42 if n < 46 else 46
            rank = r["ranking"]
            if rank != ranks.setdefault((q, family), rank):
                raise ValueError(f"rank drift {q} {exp}")
            if family == 38 and rank != old[q, "EXP-0038"]["ranking"]:
                raise ValueError("RUN-007 rank drift")
            scores = r["scores"]
            if scores["ranked_forbidden"] or scores["forbidden"]:
                violations[q].append([exp, budget, i, scores["ranked_forbidden"], scores["forbidden"]])
            if sum(r["context_lengths"]) > budget:
                raise ValueError("budget exceeded")
            key = q, n, budget
            if i > 8:
                first = entries[key]
                for field in ("scores", "context_ids", "context_lengths"):
                    if r[field] != first[field]:
                        raise ValueError(f"repeat drift {field}")
                if r["trace"].get("spans") != first["trace"].get("spans"):
                    raise ValueError("repeat span drift")
                repeated += 1
            elif key in entries:
                raise ValueError("duplicate")
            else:
                entries[key] = r
    if repeated != 3300 or len(entries) != 13200:
        raise ValueError("incomplete sweep")
    totals = defaultdict(lambda: defaultdict(lambda: [0] * 6))
    for case in longmemeval(root / "data" / "longmemeval_s_cleaned.json"):
        rows = {s.id: s for s in case.history}
        for budget in (1000, 2000, 4000, 8000):
            base = entries[case.id, 38, budget]["scores"]["whole_turn_complete"]
            if base is None:
                continue
            for n in range(37, 42):
                r = entries[case.id, n, budget]
                rank, eid = r["ranking"], r["experiment"]
                if n <= 38:
                    texts = dict(render(rows, rank["ids"], budget, PLANS[eid].strategies["D5"],
                                        rank["details"]["terms"]))
                    if budget == 2000 and r["scores"] != old[case.id, eid]["scores"]:
                        raise ValueError("baseline drift")
                else:
                    texts = {sid: rows[sid].text[a:b] for sid, a, b in r["trace"]["spans"]}
                if list(texts) != r["context_ids"] or list(map(len, texts.values())) != r["context_lengths"]:
                    raise ValueError("span mismatch")
                found = [sid for sid, text in case.evidence if text in texts.get(sid, "")]
                hit = case.gold <= set(found)
                if hit != r["scores"]["whole_turn_complete"]:
                    raise ValueError("coverage mismatch")
                groups = ["all", case.category]
                if not r["later"]:
                    groups.extend(["strict", "strict/" + case.category])
                for group in groups:
                    counts = totals[f"{budget}/{group}"][eid]
                    values = (1, r["scores"]["complete"], hit, len(found) == len(case.evidence),
                              hit and not base, base and not hit)
                    for j, value in enumerate(values):
                        counts[j] += value
    return dict(forbidden=violations, repeat_pairs=repeated, columns=["n", "rank", "whole", "all_turns",
                                               "wins_vs_38", "losses_vs_38"], groups=totals)


if __name__ == "__main__":
    print(json.dumps(audit(Path(sys.argv[1])), sort_keys=True, indent=2))
