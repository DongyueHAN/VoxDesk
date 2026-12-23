"""Verify a completed run and export a compact, text-free Git receipt."""
import argparse
import json
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED

from .matrix import LEGACY
from .runner import digest, validate_delivery


def archive(run: Path, directory: Path) -> dict:
    files = ("manifest.json", "cases.jsonl", "summary.json")
    checks = json.loads((run/"checksums.json").read_bytes())
    if checks != {name: digest(run/name) for name in files}:
        raise ValueError(f"invalid or incomplete run: {run}")
    meta = json.loads((run/"manifest.json").read_bytes())
    if meta["run_id"] != run.name or meta["dirty"]:
        raise ValueError("only original clean runs can be archived")
    report = json.loads((run/"summary.json").read_bytes())
    cfg = meta["config"]
    if set(report) != {p["id"] for p in cfg["plans"]}:
        raise ValueError("inconsistent experiment set")
    if "limits" in cfg:
        with (run / "cases.jsonl").open(encoding="utf8") as stream:
            for line in stream:
                row = json.loads(line)
                if row["experiment"] not in LEGACY:
                    validate_delivery(row, cfg["limits"])
    directory.mkdir(exist_ok=True, parents=True)
    path = directory / (run.name + ".zip")
    with ZipFile(path, "x", ZIP_DEFLATED) as z:
        for name in (*files, "checksums.json"):
            z.write(run/name, name)
    with ZipFile(path) as z:
        if z.testzip() is not None:
            raise ValueError("invalid archive")
    # Never put prompts, model outputs or replay text into the Git receipt.
    keys = ("n", "positives", "turn_labelled", "recall", "complete", "context_complete",
            "whole_turn_complete", "forbidden", "trigger_correct", "mean_context_chars")
    return {
        "run": run.name, "commit": meta["git"], "source_sha256": meta["dataset_sha256"],
        "config_sha256": meta["config_sha256"], "archive_sha256": digest(path),
        "dataset": cfg["dataset"], "k": cfg["k"], "budget": cfg["budget"],
        "host": cfg["host"], "limit": cfg["limit"], "jobs": cfg["jobs"],
        "columns": keys,
        **({"limits": cfg["limits"]} if "limits" in cfg else {}),
        "scores": {eid: [row["all"].get(key) for key in keys] for eid,row in report.items()},
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", type=Path, nargs="+")
    parser.add_argument("--directory", required=True, type=Path)
    parser.add_argument("--receipt", required=True, type=Path)
    args = parser.parse_args()
    with args.receipt.open("x", encoding="utf-8") as f:
        for run in args.runs:
            f.write(json.dumps(archive(run,args.directory), ensure_ascii=False)+"\n")
