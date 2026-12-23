"""Independent D4 pair scoring and paired evaluation on one authorized D3 result."""
from math import isfinite
from numbers import Real
from time import perf_counter

from .contracts import Ranking
from .metrics import _rank_scores


def cross_encoder(ranking, rows, query, *, reranker):
    """Score exactly the candidates supplied by D3. Preserve D3 order on ties."""
    start = perf_counter()
    by_id = {row.id: row.text for row in rows}
    if (len(by_id) != len(rows) or len(set(ranking.ids)) != len(ranking.ids)
            or by_id.keys() != set(ranking.ids)):
        raise ValueError("D4 requires the exact candidate set")
    texts = tuple(by_id[sid] for sid in ranking.ids)
    values = tuple(reranker(query.text, texts)) if texts else ()
    if len(values) != len(texts) or any(
            not isinstance(v, Real) or isinstance(v, bool) or not isfinite(v) for v in values):
        raise ValueError("D4 requires one finite score per candidate")
    scores = dict(zip(ranking.ids, map(float, values)))
    order = tuple(sorted(ranking.ids, key=scores.__getitem__, reverse=True))
    details = dict(strategy="cross_encoder", pairs=len(scores), scores=scores,
                   elapsed_ms=(perf_counter() - start) * 1000)
    return Ranking(order, ranking.details | {"rerank": details})


def install(registry):
    registry.register("D4", "cross_encoder", cross_encoder, providers=("reranker",))


def compare_rerank(ranking, rows, query, reranker, *, relevant, k, evidence=()):
    """Labels are evaluator-only. Measure evidence in ranked rows before D5 clipping."""
    if type(k) is not int or k < 1:
        raise ValueError("k must be positive")
    ordered = cross_encoder(ranking, rows, query, reranker=reranker)
    parents = {row.id: getattr(row, "parent", row).id for row in rows}
    texts = {row.id: row.text for row in rows}
    labels = {(sid, text) for sid, text in evidence if text}
    gold = frozenset(relevant)

    def evaluate(ids):
        kept = ids[:k]
        metrics = _rank_scores(gold, tuple(parents[i] for i in kept), k)
        covered = sum(any(parents[i] == sid and text in texts[i] for i in kept)
                      for sid, text in labels)
        return dict(ids=kept, **metrics,
                    evidence_recall=covered / len(labels) if labels else None)

    baseline, scored = evaluate(ranking.ids), evaluate(ordered.ids)
    dropped = [name for name, value in baseline.items()
               if name != "ids" and value is not None and scored[name] < value]
    return dict(candidates=ranking.ids, k=k, score=baseline, cross_encoder=scored,
                regressions=dropped, cost=ordered.details["rerank"])


class LocalCrossEncoder:
    """Local single-logit sequence classifier. The tokenizer encodes query/text pairs."""

    def __init__(self, path, *, max_length=512, batch_size=8):
        from pathlib import Path

        import onnxruntime as ort
        from tokenizers import Tokenizer

        if type(batch_size) is not int or batch_size < 1:
            raise ValueError("batch_size must be positive")
        path = Path(path)
        tokenizer = Tokenizer.from_file(str(path / "tokenizer.json"))
        if type(max_length) is not int or max_length < tokenizer.num_special_tokens_to_add(True) + 2:
            raise ValueError("insufficient token budget for pairs")
        tokenizer.enable_truncation(max_length=max_length, strategy="longest_first")
        pad = next((p for p in ("<pad>", "[PAD]") if tokenizer.token_to_id(p) is not None), None)
        if pad is None:
            raise ValueError("missing tokenizer padding token")
        tokenizer.enable_padding(pad_id=tokenizer.token_to_id(pad), pad_token=pad)
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        self.model = ort.InferenceSession(str(path / "model.onnx"), sess_options=options,
                                          providers=["CPUExecutionProvider"])
        self.tokenizer = tokenizer
        self.batch_size = batch_size

    def __call__(self, query, texts):
        import numpy as np

        attrs = {"input_ids": "ids", "attention_mask": "attention_mask", "token_type_ids": "type_ids"}
        scores = []
        for offset in range(0, len(texts), self.batch_size):
            pairs = [(query, text) for text in texts[offset:offset + self.batch_size]]
            batch = self.tokenizer.encode_batch(pairs)
            feed = {arg.name: np.asarray([getattr(enc, attrs[arg.name]) for enc in batch],
                                         dtype=np.int32 if arg.type == "tensor(int32)" else np.int64)
                    for arg in self.model.get_inputs()}
            logits = self.model.run(None, feed)[0]
            if logits.shape not in ((len(batch), 1), (len(batch),)):
                raise ValueError("expected one logit per query/document pair")
            scores.extend(logits.reshape(-1).tolist())
        return scores
