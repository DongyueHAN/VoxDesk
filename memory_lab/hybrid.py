"""D3 controls on one authorized index and an offline paired comparison."""
from collections.abc import Callable
from dataclasses import asdict, dataclass
from functools import partial
from math import isclose
from time import perf_counter_ns

from .contracts import Case
from .metrics import _rank_scores, score
from .plugin_search import SearchIndex, _date_or_search, _ranking
from .retrieval import _RRF_CONSTANT, _rrf_scores

ROUTES = ("lexical", "exact", "rrf", "weighted")


def _weighted(rows, lexical, dense):
    # SQLite BM25 is negative. Scale the best hit to one, absent hits to zero.
    # Cosine has a known scale, so weak nearest neighbours stay weak.
    best = min(lexical.values(), default=0)
    scores = {}
    for row in rows:
        sid = row.id
        if sid in lexical or sid in dense:
            term = lexical.get(sid, 0) / best if best else 0
            semantic = (1 + dense[sid]) / 2 if sid in dense else 0
            scores[sid] = (term + semantic) / 2
    return dict(sorted(scores.items(), key=lambda pair: pair[1], reverse=True))


def _search(index, query, k, *, mode):
    routes = {}
    if mode != "exact":
        routes["lexical"] = index.lexical_scores(index.terms(query))
    if mode != "lexical":
        routes["dense"] = index.dense_scores(query)

    # B2 assigns a distinct row ID to each indexed unit. Two different chunks
    # from the same source may each contribute a different piece of evidence.
    allowed = {r.id for r in index.rows}
    if any(not hits.keys() <= allowed for hits in routes.values()):
        raise ValueError("route returned an unauthorized retrieval unit")
    details = dict(route_counts={name: len(hits) for name, hits in routes.items()},
                   dedup_key="indexed_row_id")
    if len(routes) == 1:
        route, scores = next(iter(routes.items()))
        return _ranking(index, query, k, route, scores, **details)

    lexical, dense = routes["lexical"], routes["dense"]
    details["overlap_count"] = len(lexical.keys() & dense.keys())
    if mode == "rrf":
        scores = _rrf_scores(index.rows, list(lexical), list(dense))
        details["rrf_constant"] = _RRF_CONSTANT
    else:
        scores = _weighted(index.rows, lexical, dense)
        details.update(lexical_weight=0.5, normalization="bm25/best, (1+cosine)/2",
                       best_bm25=min(lexical.values(), default=None))
    details["route_counts"][mode] = len(scores)
    return _ranking(index, query, k, mode, scores, components=routes, **details)


@dataclass(frozen=True, kw_only=True)
class PersistentView(SearchIndex):
    lookup: Callable

    def dense_scores(self, query):
        return self.lookup(self.rows, query.text)


def _persistent(rows, *, vector_index):
    ordered = tuple(sorted(rows, key=lambda row: row.at)[::-1])
    return PersistentView(ordered, True, lookup=vector_index)


def install(registry):
    registry.register("B3", "persistent", _persistent, providers=("vector_index",),
                      requires={"D3": ROUTES, "B2": ("session", "turn", "window", "structure")})
    for mode in ROUTES:
        search = partial(_date_or_search, search=partial(_search, mode=mode))
        registry.register("D3", mode, search, requires={"B3": ("persistent",)})


def _run(case, index, mode):
    from .plugins import assemble

    with assemble(dict(A1="documents", E2="split", B3="persistent", D3=mode),
                  vector_index=index) as engine:
        for row in case.history:
            engine.ingest(row)
        start = perf_counter_ns()
        result = engine.retrieve(case.request)
        elapsed = (perf_counter_ns() - start) / 1e6
    ids = result.trace["recalled"]
    return result, dict(ms=elapsed, eligible=result.trace["eligible"],
                        recalled=ids, ranked=result.ranking.ids,
                        counts=result.trace["counts"],
                        recall_at_candidate_k=_rank_scores(
                            case.gold, ids, case.request.limits.candidate_k)["recall"],
                        forbidden_candidate=not case.forbidden.isdisjoint(ids),
                        metrics=score(case, result))


def _parity(left, right):
    def same_score(a, b):
        return a == b or (a is not None and b is not None and
                          isclose(a, b, rel_tol=1e-10, abs_tol=1e-12))

    def routes(result):
        return {(c.id, r.route, r.rank): r.score for c in result.recalled for r in c.routes}

    a, b = routes(left), routes(right)
    return dict(candidates=left.trace["recalled"] == right.trace["recalled"],
                routes=a.keys() == b.keys() and all(same_score(a[key], b[key]) for key in a),
                ranking=left.ranking.ids == right.ranking.ids,
                context=left.context == right.context, evidence=left.evidence == right.evidence)


def compare(case: Case, reference, accelerated):
    """Replay a fixed session-level case against two pre-synced exact indexes.

    The lexical control never calls the vector backend. Times are per-request
    observations including query encoding, not isolated kernel benchmarks.
    """
    if reference.accelerated or not accelerated.accelerated:
        raise ValueError("expected Python and accelerated indexes in that order")
    if reference.identity != accelerated.identity:
        raise ValueError("comparison requires matching model, revision and dimension")
    report = dict(case=case.id, model=reference.identity, limits=asdict(case.request.limits), strategies={})
    for mode in ROUTES:
        baseline, stats = _run(case, reference, mode)
        entry = report["strategies"][mode] = dict(reference=stats)
        if mode != "lexical":
            fast, entry["accelerated"] = _run(case, accelerated, mode)
            entry["parity"] = _parity(baseline, fast)
    return report
