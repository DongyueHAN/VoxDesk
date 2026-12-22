"""Offline session retrieval benchmark. No answer generation or real user data."""

from __future__ import annotations

from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
import hashlib
from itertools import islice
import json
import math
import os
from pathlib import Path
import platform
import sqlite3
from statistics import mean
import subprocess
from time import perf_counter_ns

from .chinese import chinese
from .contracts import Limits
from .datasets import SOURCES, download, longmemeval, locomo
from .engine import LabEngine
from .matrix import LEGACY, PLANS
from .metrics import score

ROOT = Path(__file__).resolve().parents[1]
TZ = timezone(timedelta(hours=8))


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, allow_nan=False)


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def reserve(base: Path):
    day = datetime.now(TZ).strftime("%Y%m%d")
    for i in range(1, 100000):
        path = base / f"RUN-{day}-{i:03d}"
        try:
            path.mkdir(parents=True)
            return path
        except FileExistsError:
            continue
    raise RuntimeError("daily run IDs exhausted")


def validate_delivery(row, limits):
    """Cross-check reported plugin counts against the actual delivered outputs."""
    trace = row["trace"]
    lengths = row["context_lengths"]
    recalled = [c["sid"] for c in trace.get("candidates", ())]
    ranked = [c["sid"] for c in row["ranking"].get("candidates", ())]
    if recalled != list(trace["recalled"]) or ranked != list(row["ranking"]["ids"]):
        raise ValueError("candidate identifiers disagree with stage results")
    if not (set(row["context_ids"]) <= set(ranked[:limits["context_k"]]) and set(ranked) <= set(recalled)):
        raise ValueError("context is outside the allowed ranking")
    actual = {
        "candidates": len(recalled),
        "reranked": len(ranked),
        "contexts": len(row["context_ids"]),
        "chars": sum(lengths),
    }
    if trace.get("limits") != limits or trace.get("counts") != actual:
        raise ValueError("plugin trace disagrees with limits or delivery")
    if not (len(lengths) == actual["contexts"] <= actual["reranked"] <= actual["candidates"]
            <= limits["candidate_k"] and actual["reranked"] <= limits["rerank_k"]
            and actual["contexts"] <= limits["context_k"] and actual["chars"] <= limits["context_budget"]):
        raise ValueError("plugin delivery exceeds stage limits")


def evaluate(args):
    case, plan, later, host, replay = args
    eid = plan.id
    decide = embed = summarize = None
    if host == "scripted":
        from .host import scripted
        from .semantic import lsa
        from .evolution import extract

        decide = scripted
        embed = lsa

        def summarize(session):
            return extract((session,))[0].text
    elif host == "replay":

        def decide(req, skill):
            return replay["query"]  # missing rows fail before evaluation

    with LabEngine(
        plan, allow_later_same_day=later, decide=decide, embed=embed, summarize=summarize
    ) as engine:
        start = perf_counter_ns()
        for s in case.history:
            engine.ingest(s)
        written = perf_counter_ns()
        result = engine.retrieve(case.request)
        done = perf_counter_ns()
    scores = score(case, result)
    if not case.gold:
        stage = "no_gold"
    elif not result.triggered:
        stage = "not_triggered"
    elif not scores["complete"]:
        stage = "rank_incomplete"
    elif not scores["context_complete"]:
        stage = "context_incomplete"
    else:
        stage = "covered_ids"
    row = dict(
        id=case.id,
        category=case.category,
        experiment=eid,
        question=case.request.text,
        now=case.request.now.isoformat(),
        gold=sorted(case.gold),
        forbidden=sorted(case.forbidden),
        stage=stage,
        later=any(s.at > case.request.now for s in case.history),
        ranking=asdict(result.ranking),
        context_ids=[i for i, _ in result.context],
        context_lengths=[len(text) for _, text in result.context],
        scores=scores,
        trace=result.trace,
        write_ms=(written - start) / 1e6,
        retrieve_ms=(done - written) / 1e6,
    )
    if eid not in LEGACY:
        validate_delivery(row, asdict(case.request.limits))
    return row


def aggregate(rows):
    result = dict(
        n=len(rows),
        turn_labelled=sum(r["scores"]["whole_turn_complete"] is not None for r in rows),
        positives=sum(bool(r["gold"]) for r in rows),
        stages=dict(Counter(r["stage"] for r in rows)),
    )
    for metric in rows[0]["scores"]:
        values = [r["scores"][metric] for r in rows if r["scores"][metric] is not None]
        if metric in {"trigger_tp", "trigger_fp", "trigger_fn", "trigger_tn"}:
            result[metric] = sum(values) if values else None
        else:
            result[metric] = round(mean(values), 6) if values else None
    tp = result["trigger_tp"]
    if tp is not None:
        for name, other in (("precision", "fp"), ("recall", "fn")):
            denom = tp + result["trigger_" + other]
            result["trigger_" + name] = round(tp / denom, 6) if denom else None
    for key in ("write_ms", "retrieve_ms"):
        samples = sorted(r[key] for r in rows)
        result[key] = {
            f"p{p}": round(samples[math.ceil(len(rows) * p / 100) - 1], 4) for p in (50, 95, 99)
        }
    result["mean_context_chars"] = round(mean(r["trace"].get("context_chars", 0) for r in rows), 2)
    return result


def summarize(rows):
    groups = sorted({r["category"] for r in rows})
    data = dict(
        all=aggregate(rows),
        by_type={g: aggregate([r for r in rows if r["category"] == g]) for g in groups},
    )
    clean = [r for r in rows if not r["later"]]
    if 0 < len(clean) < len(rows):
        data["without_later_sessions"] = aggregate(clean)
    return data


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT, encoding="utf-8").strip()


def run(
    *,
    dataset: str,
    experiments: list[str],
    data: Path,
    output: Path,
    k=5,
    budget=2000,
    jobs=1,
    limit=None,
    fetch=False,
    scripted=False,
    replay_path=None,
    compose=None,
    candidate_k=None,
    rerank_k=None,
    context_k=None,
    context_budget=None,
):
    if (any(type(v) is not int or v < 1 for v in (k, budget, jobs))
            or (limit is not None and (type(limit) is not int or limit < 1))):
        raise ValueError("positive k, budget, jobs and limit required")
    if compose is not None:
        if experiments or replay_path:
            raise ValueError("custom plugins cannot use registered IDs or replay files")
        from .plugins import compose_plan
        custom = compose_plan(compose)
        definitions = {custom.id: custom}
        experiments = [custom.id]
    else:
        definitions = {eid: PLANS[eid] for eid in experiments}
    if not experiments or len(set(experiments)) != len(experiments):
        raise ValueError("select distinct experiments")
    legacy = [eid in LEGACY for eid in experiments]
    if any(legacy) and any(v is not None for v in (candidate_k, rerank_k, context_k, context_budget)):
        raise ValueError("stage limits require plugin experiments only")
    limits = {}
    if not all(legacy):
        limits = asdict(Limits.resolve(k, budget, candidate_k=candidate_k, rerank_k=rerank_k,
                                       context_k=context_k, context_budget=context_budget))
        # Keep historical score/receipt consumers aligned with the final ranking.
        k, budget = limits["rerank_k"], limits["context_budget"]
    if scripted and replay_path:
        raise ValueError("select only one host")
    host = "scripted" if scripted else "replay" if replay_path else "none"
    replay = {}
    if replay_path:
        from .host import load_replay

        replay = load_replay(replay_path)
    for eid in experiments:
        plan = definitions[eid]
        if plan.status == "planned" or (
            plan.status == "external"
            and (host == "none" or host == "replay" and plan.strategies["D1"] == "always")
        ):
            raise ValueError(f"{eid} requires an implementation or explicit provider")
    if dataset == "zh":
        source = Path(__file__).with_name("chinese.py")
        cases = chinese()
    else:
        spec = SOURCES[dataset]
        source = download(dataset, data) if fetch else data / spec.filename
        cases = {"longmemeval": longmemeval, "locomo": locomo}[dataset](source)
    plans = [asdict(definitions[e]) for e in experiments]
    if dataset == "longmemeval" and any(legacy) and not all(legacy):
        raise ValueError("run legacy and strict plugin time policies separately")
    later = dataset == "longmemeval" and all(legacy)
    import numpy

    conf = dict(
        dataset=dataset,
        plans=plans,
        k=k,
        budget=budget,
        jobs=jobs,
        limit=limit,
        host=host,
        allow_later_same_day=later,
        replay_sha256=digest(replay_path) if replay_path else None,
    )
    if limits:
        conf["limits"] = limits
    info = dict(
        config=conf,
        config_sha256=hashlib.sha256(encode(conf).encode()).hexdigest(),
        dataset_sha256=digest(source),
        git=git("rev-parse", "HEAD"),
        url=SOURCES[dataset].url if dataset in SOURCES else None,
        plan_sha256={p["id"]: hashlib.sha256(encode(p).encode()).hexdigest() for p in plans},
        dirty=bool(git("status", "--porcelain")),
        python=platform.python_version(),
        numpy=numpy.__version__,
        sqlite=sqlite3.sqlite_version,
        os=platform.platform(),
        cpu=platform.processor(),
        cores=os.cpu_count(),
        seed=None,
        llm_calls=0,
        started=datetime.now(TZ).isoformat(),
    )
    out = reserve(output)
    info["run_id"] = out.name
    print(out, flush=True)
    (out / "manifest.json").write_text(encode(info), encoding="utf-8")

    def tasks():
        seen = set()
        for case in islice(cases, limit):
            if case.id in seen:
                raise ValueError(f"duplicate case {case.id}")
            seen.add(case.id)
            case = replace(case, request=replace(case.request, k=k, budget=budget))
            plugin_case = replace(case, request=replace(case.request, **limits)) if limits else case
            for eid in experiments:
                row = {}
                if replay_path and definitions[eid].status == "external":
                    row["query"] = replay[eid, case.id]
                current = case if eid in LEGACY else plugin_case
                yield current, definitions[eid], later, host, row

    groups = {eid: [] for eid in experiments}
    pool = ProcessPoolExecutor(max_workers=jobs) if jobs > 1 else None
    try:
        with (out / "cases.jsonl").open("x", encoding="utf-8") as f:
            iterator = tasks()
            while batch := list(islice(iterator, max(16, jobs * 8))):
                for r in pool.map(evaluate, batch) if pool else map(evaluate, batch):
                    f.write(encode(r) + "\n")
                    groups[r["experiment"]].append(r)
        if not groups[experiments[0]]:
            raise ValueError("no cases")
        report = {eid: summarize(rows) for eid, rows in groups.items()}
        (out / "summary.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        checks = {
            name: digest(out / name) for name in ("manifest.json", "cases.jsonl", "summary.json")
        }
        (out / "checksums.json").write_text(encode(checks), encoding="utf-8")
        return out, report
    except Exception as exc:
        (out / "failed.txt").write_text(f"{type(exc).__name__}: {exc}", encoding="utf-8")
        raise
    finally:
        if pool:
            pool.shutdown(cancel_futures=True)
