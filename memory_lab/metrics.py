"""Session retrieval scores. Aggregate each key over its non-None observations."""
from __future__ import annotations

from math import log2

from .contracts import Case, Result


def _rank_scores(gold: frozenset[str], ids: tuple[str, ...], k: int) -> dict:
    """Binary relevance, first hit per session. Precision uses actual result count.

    Duplicates consume a rank without earning extra gain. For positive questions,
    retrieving nothing scores zero, regardless of the trigger decision.
    """
    if not gold:
        return dict.fromkeys(("recall", "precision", "complete", "mrr", "ndcg"))
    seen = set()
    ranks = []
    for rank, sid in enumerate(ids, 1):
        if sid in gold and sid not in seen:
            seen.add(sid)
            ranks.append(rank)
    dcg = sum(1 / log2(rank + 1) for rank in ranks)
    ideal = sum(1 / log2(rank + 1) for rank in range(1, min(k, len(gold)) + 1))
    return {
        "recall": len(ranks) / len(gold),
        "precision": len(ranks) / len(ids) if ids else 0.0,
        "complete": int(len(ranks) == len(gold)),
        "mrr": 1 / ranks[0] if ranks else 0.0,
        "ndcg": dcg / ideal,
    }


def score(case: Case, result: Result) -> dict[str, float | int | None]:
    """Separate top-k retrieval from IDs actually delivered under the text budget.

    A negative QA probe is not a label to skip retrieval. Only explicit trigger
    labels enter the trigger confusion matrix. Empty context is not a QA verdict.
    """
    k = case.request.limits.rerank_k
    parents = result.trace.get("parents", {})
    ranked = tuple(parents.get(sid, sid) for sid in result.ranking.ids[:k])
    texts = {}
    for sid, text in result.context:
        if text.strip():
            texts.setdefault(parents.get(sid, sid), []).append(text)
    context = set(texts)
    labelled = {sid for sid, text in case.evidence if text}
    covered = {sid for sid, text in case.evidence if text and any(text in t for t in texts.get(sid, ()))}
    measurable = bool(case.gold) and case.gold <= labelled
    wanted, actual = case.needs_recall, result.triggered
    return {
        **_rank_scores(case.gold, ranked, k),
        "empty": int(not ranked),
        "context_empty": int(not context),
        "context_recall": len(case.gold & context) / len(case.gold) if case.gold else None,
        "context_complete": int(case.gold <= context) if case.gold else None,
        "whole_turn_complete": int(case.gold <= covered) if measurable else None,
        "ranked_forbidden": int(not case.forbidden.isdisjoint(ranked)),
        "forbidden": int(not case.forbidden.isdisjoint(context)),
        "triggered": int(actual),
        "trigger_correct": int(actual == wanted) if wanted is not None else None,
        "trigger_tp": int(wanted and actual) if wanted is not None else None,
        "trigger_fp": int(not wanted and actual) if wanted is not None else None,
        "trigger_fn": int(wanted and not actual) if wanted is not None else None,
        "trigger_tn": int(not wanted and not actual) if wanted is not None else None,
    }
