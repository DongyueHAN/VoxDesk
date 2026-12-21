"""Aggregate explicit per-answer reviews. Missing reviews never count as mistakes."""
from collections import Counter
import json
from pathlib import Path
from statistics import median

from .live import ARMS, cases
from .runner import digest


def summarize(rows, labels):
    """Labels: Y correct, N wrong, U abstention. U is correct only for unknowns."""
    probes = list(cases())
    indexed = {(r["id"], r["arm"]): r for r in rows}
    keys = {(p.key, a) for p in probes for a in ARMS}
    if set(indexed) != keys or len(rows) != len(keys) or set(labels) != set(ARMS):
        raise ValueError("unpaired answers")
    report = {}
    for arm in ARMS:
        metrics = Counter()
        times, amounts, tool_times = [], [], []
        for p, label in zip(probes, labels[arm], strict=True):
            r = indexed[p.key, arm]
            unknown, general = p.kind == "未知", p.kind == "常识"
            if label not in {"Y", "N", "U"} or (unknown and label == "Y"):
                raise ValueError("invalid review")
            if (r["invalid"] or not r["answer"].strip()) and label != "N":
                raise ValueError("empty or invalid completion")
            correct = label == "Y" or (unknown and label == "U")
            metrics["n"] += 1
            metrics["correct"] += correct
            metrics["unknown_abstained"] += unknown and label == "U"
            metrics["general_correct"] += general and correct
            metrics["history_correct"] += bool(p.evidence) and correct
            metrics["history_abstained"] += bool(p.evidence) and label == "U"
            metrics["complete"] += bool(r["complete"])
            metrics["correct_given_complete"] += bool(r["complete"]) and correct
            metrics["general_injected"] += general and r["delivered"]
            metrics["invalid"] += r["invalid"]
            metrics["truncated"] += r["finish"] == "length"
            metrics["model_calls"] += r["calls"]
            metrics["tokens"] += r["tokens"]
            metrics["output_tokens"] += r["completion"]
            if arm.endswith("_tool"):
                used = r["query"] is not None
                metrics["missed"] += not general and not used
                metrics["unnecessary"] += general and used
                metrics["queried"] += used
                metrics["correct_after_query"] += used and correct
                if used:
                    tool_times.append(r["tool_ms"])
            times.append(r["ms"])
            amounts.append(r["tokens"])
        report[arm] = dict(metrics, median_ms=median(times), median_tokens=median(amounts),
                           median_retrieval_ms=median(tool_times) if tool_times else None)
    return report


def receipt(path: Path, labels: dict):
    answers = path / "answers.jsonl"
    rows = [json.loads(line) for line in answers.read_bytes().splitlines()]
    return dict(manifest=json.loads((path / "manifest.json").read_bytes()),
                answers_sha256=digest(answers), order=[p.key for p in cases()],
                denominators=dict(history=24, unknown=4, general=4, needs_lookup=28),
                reviews=labels, scores=summarize(rows, labels))
