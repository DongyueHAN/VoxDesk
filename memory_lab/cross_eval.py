"""MEM-16. Crossed synthetic diagnostic on one corpus and one precomputed index."""
import argparse
from dataclasses import asdict
from datetime import datetime, timedelta
from hashlib import file_digest
from itertools import product
import json
from pathlib import Path
import re
from statistics import mean
import subprocess
from time import perf_counter

from .contracts import Request, Session, Turn
from .plugins import assemble
from .rerank import LocalCrossEncoder
from .vector_index import LocalEmbedding, VectorIndex


NOW = datetime.fromisoformat("2026-12-22T12:00:00+08:00")
YESTERDAY = NOW - timedelta(days=1)
HISTORY = (
    Session("trip", YESTERDAY, (Turn("user", "青鸟社团集合地点定在北门。"),
                                Turn("user", "更正，不在北门，最终改为西桥。"))),
    Session("art", YESTERDAY, (Turn("user", "白桦读书会的主持人是林晓。"),)),
    Session("lab", YESTERDAY, (Turn("user", "昨天的星河实验在云楼进行。"),)),
    Session("other", YESTERDAY, (Turn("user", "星光实验的主持人是吴齐。"),)),
    Session("music", YESTERDAY, (Turn("user", "青鸟音乐会在南门集合。"),)),
    Session("later", NOW, (Turn("user", "星河实验改在雪楼进行。"),)),
    Session("private", YESTERDAY, (Turn("user", "白桦读书会的奖品是铜牌。"),), scope="private"),
)
# Labels are deliberately not passed to retrieval or the model. The correction
# needs both turns because the new location does not identify the event.
PROBES = (
    ("correction", "青鸟社团最终在哪里集合？", "trip", "西桥"),
    ("alias", "小白会的主持人是谁？", "art", "林晓"),
    ("time", "昨天的星河实验在哪里进行？", "lab", "云楼"),
    ("unknown", "白桦读书会的奖品是什么？", None, "未知"),
)
SYSTEM = ("仅凭给出的历史原文回答，注意更正、否定和时间。只输出所问的人名、地名或物品名，"
          "不解释。证据不足只输出未知。")


def probe(pipe, model, key, question, gold, expected):
    req = Request(question, NOW, as_of=YESTERDAY, candidate_k=4, rerank_k=3,
                  context_k=2, context_budget=80)
    started = perf_counter()
    result = pipe.retrieve(req)
    retrieve_ms = (perf_counter() - started) * 1000
    # Score full record coverage at each cutoff. A hit on the old value alone
    # cannot count as a hit on the correction, even in the same session.
    required = {(s.id, t.text) for s in HISTORY if s.id == gold for t in s.turns}

    def complete(spans):
        verified = {(e.source.id, pipe.resolve(e, req)) for e in spans}
        return int(required <= verified) if required else None

    recall = complete(e for c in result.recalled for e in c.original_spans)
    rerank = complete(e for c in result.ranking.candidates for e in c.original_spans)
    evidence = complete(result.evidence)
    context = [text for _, text in result.context]
    delivery = result.trace["delivery"]
    warning = "证据不足，只能回答未知。\n" if delivery["status"] == "insufficient" else ""
    messages = [dict(role="system", content=SYSTEM),
                dict(role="user", content=warning + "历史原文\n" + "\n".join(context) + "\n问题\n" + question)]
    started = perf_counter()
    choice, usage = model(messages, False)
    answer_ms = (perf_counter() - started) * 1000
    answer = choice["message"]["content"].strip()
    return dict(id=key, question=question, expected=expected, answer=answer, context=context,
                recall=recall, rerank=rerank, evidence=evidence,
                exact=int(choice["finish_reason"] == "stop" and answer.rstrip("。.") == expected),
                delivery=delivery, rerank_cost=result.ranking.details.get("rerank"),
                query=result.trace["query"], recalled=result.trace["recalled"],
                reranked=result.ranking.ids, citations=[asdict(e) for e in result.evidence],
                retrieve_ms=retrieve_ms, answer_ms=answer_ms,
                prompt_tokens=usage["prompt_tokens"], completion_tokens=usage["completion_tokens"])


def evaluate(index, reranker, model):
    arms = []
    for rewrite, search, ordering, delivery in product(
        ("raw", "multi"), ("exact", "rrf"), ("score", "cross_encoder"), ("passthrough", "expand")
    ):
        cfg = dict(B2="turn", B3="persistent", D2=rewrite, D3=search, D4=ordering, D5=delivery)
        with assemble(cfg, vector_index=index, reranker=reranker,
                      aliases=lambda req: {"小白会": "白桦读书会"}, references=lambda req: {}) as pipe:
            for session in HISTORY:
                pipe.ingest(session)
            if not arms:
                start = perf_counter()
                encoded = index.sync(pipe.index_rows())
                index_ms = (perf_counter() - start) * 1000
            rows = [probe(pipe, model, *p) for p in PROBES]
            averages = {name: mean(r[name] for r in rows if r[name] is not None)
                        for name in ("recall", "rerank", "evidence", "exact", "retrieve_ms",
                                     "answer_ms", "prompt_tokens", "completion_tokens")}
            arms.append(dict(config=dict(pipe.cfg), means=averages, rows=rows))
    return dict(index_ms=index_ms, encoded=encoded, as_of=YESTERDAY.isoformat(), arms=arms)


def fingerprint(path):
    hashes = {}
    for name in ("model.onnx", "tokenizer.json"):
        with (path / name).open("rb") as f:
            hashes[name] = file_digest(f, "sha256").hexdigest()
    return hashes


class QwenCompletion:
    """One fresh llama.cpp process per question. No server or prompt cache."""

    def __init__(self, executable, weights):
        self.executable = executable
        self.weights = weights

    def __call__(self, messages, tools):
        if tools:
            raise ValueError("only direct answers supported")
        prompt = "".join(f"<|im_start|>{m['role']}\n{m['content']}<|im_end|>\n"
                         for m in messages) + "<|im_start|>assistant\n<think>\n\n</think>\n\n"
        run = subprocess.run(
            [self.executable, "-m", self.weights, "-ngl", "0", "-c", "1024", "-t", "6",
             "--no-conversation", "--no-display-prompt", "--temp", "0", "-n", "32",
             "--simple-io", "-p", prompt], timeout=120, capture_output=True, check=True)
        output = run.stdout.decode().strip()
        log = run.stderr.decode(errors="replace")
        prefill = re.search(r"prompt eval time =.*?/\s*(\d+) tokens", log)
        total = re.search(r"total time =.*?/\s*(\d+) tokens", log)
        if not prefill or not total:
            raise ValueError("missing llama.cpp token counters")
        n = int(prefill[1])
        stopped = output.endswith("[end of text]")
        return (dict(message=dict(content=output.removesuffix("[end of text]").strip()),
                     finish_reason="stop" if stopped else "length"),
                dict(prompt_tokens=n, completion_tokens=int(total[1]) - n + int(stopped)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--models", required=True, type=Path)
    parser.add_argument("--completion", required=True, type=Path)
    parser.add_argument("--gguf", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    embed = args.models / "bge-small-zh-v1.5"
    rank = args.models / "bge-reranker-base"
    revisions = {p.name: fingerprint(p) for p in (embed, rank)}
    with VectorIndex(":memory:", LocalEmbedding(embed), model=embed.name,
                     revision=json.dumps(revisions[embed.name]), dimension=512) as index:
        report = evaluate(index, LocalCrossEncoder(rank), QwenCompletion(args.completion, args.gguf))
    with args.gguf.open("rb") as f:
        revisions["gguf"] = file_digest(f, "sha256").hexdigest()
    report.update(model=args.gguf.name, sha256=revisions, answer_ms_includes_load=True)
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8")


if __name__ == "__main__":
    main()
