"""Single-axis search policies for the offline assembler.

B3 binds an authorized, per-request view to the existing lazy retrieval kernels.
No old EXP strategy dictionaries are forwarded to the ranker.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from functools import partial
from itertools import islice

from recall import parse_time_window

from .contracts import Embed, Excerpt, Ranking, Request, Session, ToolDecision
from .engine import HISTORY, SKILL, SKILL_INDEX, render
from .retrieval import _RRF_CONSTANT, _dense_scores, _lexical_scores, _rrf_scores, _tokens
from .windows import load_windows


@dataclass(frozen=True)
class Query:
    text: str
    since: str | None = None
    until: str | None = None
    alternatives: tuple[str, ...] = ()


def _time(request: Request) -> Query:
    window, keyword = parse_time_window(request.text.strip(), now=request.now)
    return Query(keyword, window.since, window.until)


# Request-local providers supply literal names and antecedents. Never substitute
# negations, qualifiers or time expressions; keep rewrites out of evidence.
_PROTECTED = re.compile(
    r"不|没|无|别|非|未|勿|禁止|取消|除外|仅|只|"
    r"\b(?:no|not|never|without|only|except)\b|n't", re.I
)


def _substitute(text, bindings, now):
    if not isinstance(bindings, Mapping):
        raise ValueError("expected query substitutions")
    if not bindings:
        return text
    for key, value in bindings.items():
        for part in (key, value):
            if (not isinstance(part, str) or not part.strip() or _PROTECTED.search(part)
                    or parse_time_window(part, now=now)[0].since):
                raise ValueError("unsafe query substitution")

    def literal(name):
        left = r"(?<![a-zA-Z0-9_])" if name[0].isascii() and name[0].isalnum() else ""
        right = r"(?![a-zA-Z0-9_])" if name[-1].isascii() and name[-1].isalnum() else ""
        return left + re.escape(name) + right

    # Longest literal first, once, so substituted names cannot become new keys.
    pattern = "|".join(map(literal, sorted(bindings, key=len, reverse=True)))
    rewritten = re.sub(pattern, lambda m: bindings[m.group()], text)
    if _PROTECTED.findall(rewritten) != _PROTECTED.findall(text):
        raise ValueError("query qualifiers changed")
    return rewritten


def _rewrite(request, *, aliases=None, references=None):
    query = _time(request)
    names = aliases(request) if aliases is not None else {}
    refs = references(request) if references is not None else {}
    resolved = _substitute(query.text, refs, request.now)
    canonical = _substitute(resolved, names, request.now)
    if aliases is not None and references is not None:
        variants = (resolved, _substitute(query.text, names, request.now), canonical)
        alternatives = tuple(dict.fromkeys(v for v in variants if v != query.text))
        return replace(query, alternatives=alternatives)
    return replace(query, text=canonical)


def transform_query(call, request, text, mode):
    # D1 tools may emit shortened keywords. Resolve constraints on the
    # original request in new strategies; preserve historical inputs elsewhere.
    source = request if mode in ("aliases", "reference", "multi") else replace(request, text=text)
    return call("D2", source)


def run_queries(call, index, query, k, rows, trace, original, trigger):
    """Fan out on one authorized index. Fuse bounded D3 lists before one D4."""
    texts = (query.text, *query.alternatives)
    trace["query"] = dict(original=original, trigger=trigger, since=query.since,
                          until=query.until, subqueries=list(texts))
    if len(texts) == 1:
        return call("D3", index, query, k)

    allowed = {s.id for s in rows}
    scores, routes, terms = {}, {}, {}
    hits = []
    for i, text in enumerate(texts):
        sub = replace(query, text=text, alternatives=())
        result = call("D3", index, sub, k)
        if (not isinstance(result, Ranking) or not isinstance(result.ids, tuple)
                or len(result.ids) > k or len(set(result.ids)) != len(result.ids)
                or not allowed.issuperset(result.ids)):
            raise ValueError("D3 returned invalid subquery candidates")
        hits.append(result.ids)
        terms.update(dict.fromkeys(result.details.get("terms", ())))
        for rank, sid in enumerate(result.ids, 1):
            scores[sid] = scores.get(sid, 0.0) + 1 / (_RRF_CONSTANT + rank)
            per_route = result.details.get("routes", {}).get(sid, {})
            routes.setdefault(sid, {}).update({f"q{i}/{r}": v for r, v in per_route.items()})
    ids = tuple(sorted(scores, key=scores.get, reverse=True)[:k])
    for rank, sid in enumerate(ids, 1):
        routes[sid]["query_rrf"] = dict(rank=rank, score=scores[sid])
    trace["query"].update(hits=hits, rrf_constant=_RRF_CONSTANT)
    return Ranking(ids, dict(keyword=query.text, since=query.since, until=query.until,
                             terms=list(terms), routes={sid: routes[sid] for sid in ids}))


def _rules(request: Request, skill: str) -> str | None:
    return request.text if HISTORY.search(request.text) else None


def _tool(request: Request, skill: str, *, decide: ToolDecision) -> str | None:
    result = decide(request, skill)
    if result is None:
        return None
    if not isinstance(result, str):
        raise ValueError("tool must return a query or None")
    return result if result.strip() else None


def _hybrid_trigger(request: Request, skill: str, *, decide: ToolDecision) -> str | None:
    return _rules(request, skill) or _tool(request, skill, decide=decide)


@dataclass(frozen=True)
class SearchIndex:
    rows: tuple[Session, ...]
    lexical_enabled: bool
    mixed_tokens: bool = True
    embed: Embed | None = None

    def terms(self, query: Query) -> list[str]:
        return list(dict.fromkeys(_tokens(query.text, self.mixed_tokens)))

    def lexical(self, terms: list[str]) -> list[str]:
        return list(self.lexical_scores(terms))

    def lexical_scores(self, terms: list[str]) -> dict[str, float | None]:
        if not self.lexical_enabled:
            raise ValueError("lexical lookup needs a text index")
        return _lexical_scores(list(self.rows), terms, self.mixed_tokens)

    def dense(self, query: Query) -> list[str]:
        return list(self.dense_scores(query))

    def dense_scores(self, query: Query) -> dict[str, float]:
        if self.embed is None:
            raise ValueError("dense lookup needs an embedding provider")
        return _dense_scores(list(self.rows), query.text, self.embed)


def _index(rows, *, lexical=True, mixed_tokens=True, embed=None):
    # Match historical ordering: later inputs win timestamp ties.
    return SearchIndex(tuple(sorted(rows, key=lambda s: s.at)[::-1]), lexical, mixed_tokens, embed)


def _ranking(index, query, k, route, scores, *, components=None, **details):
    # Each route is an ordered score map. Keep the original route ranks, even
    # when a fused top-k candidate was below k on an individual route.
    ids = tuple(islice(scores, k))
    routes = {sid: {} for sid in ids}
    for name, ranking in {route: scores, **(components or {})}.items():
        for rank, (sid, score) in enumerate(ranking.items(), 1):
            if sid in routes:
                routes[sid][name] = dict(rank=rank, score=score)
    return Ranking(ids, dict(keyword=query.text, since=query.since, until=query.until,
                             terms=index.terms(query), routes=routes, **details))


def _recent(index, query, k, **details):
    return _ranking(index, query, k, "recent", dict.fromkeys(r.id for r in index.rows), **details)


def _lexical_search(index, query, k):
    return _ranking(index, query, k, "lexical", index.lexical_scores(index.terms(query)))


def _semantic_search(index, query, k):
    return _ranking(index, query, k, "dense", index.dense_scores(query))


def _hybrid_search(index, query, k):
    lexical = index.lexical_scores(index.terms(query))
    dense = index.dense_scores(query)
    fused = _rrf_scores(list(index.rows), list(lexical), list(dense))
    return _ranking(index, query, k, "rrf", fused, components={"lexical": lexical, "dense": dense},
                    rrf_constant=_RRF_CONSTANT, lexical_count=len(lexical), dense_count=len(dense))


def _date_or_search(index, query, k, *, search):
    # D2 has already narrowed the visible rows. A date alone asks for the
    # newest records in that interval, with no text to score or embed.
    if query.since and query.until and not query.text.strip():
        return _recent(index, query, k, date_only=True)
    return search(index, query, k)


def _by_time(ranking: Ranking, rows: tuple[Session, ...], query: Query) -> Ranking:
    at = {s.id: s.at for s in rows}
    return Ranking(tuple(sorted(ranking.ids, key=at.__getitem__, reverse=True)), ranking.details)


def _render(rows, ranking, request, *, mode):
    by_id = {s.id: s for s in rows}
    context = render(by_id, ranking.ids, request.budget, mode)
    return tuple(Excerpt(sid, text, 0, len(text)) for sid, text in context)


def _windows(rows, ranking, request, *, mode):
    by_id = {s.id: s for s in rows}
    terms = ranking.details.get("terms", ())
    _, spans = load_windows(by_id, ranking.ids, request.budget, mode, terms)
    return tuple(Excerpt(sid, by_id[sid].text[a:b], a, b) for sid, a, b in spans)


def install(registry):
    add = registry.register
    skill_users = {"D1": ("tool", "skill", "hybrid")}
    add("E1", "none", lambda request: "")
    add("E1", "index", lambda request: SKILL_INDEX, requires=skill_users)
    add("E1", "full", lambda request: SKILL, requires=skill_users)
    add("E1", "rules", lambda request: SKILL if HISTORY.search(request.text) else "",
        requires=skill_users)

    add("D1", "always", lambda request, skill: request.text)
    add("D1", "off", lambda request, skill: None)
    add("D1", "rules", _rules)
    add("D1", "tool", _tool, providers=("decide",))
    add("D1", "skill", _tool, providers=("decide",), requires={"E1": ("index", "full", "rules")})
    add("D1", "hybrid", _hybrid_trigger, providers=("decide",))
    add("D2", "raw", lambda request: Query(request.text.strip()))
    add("D2", "time", _time)
    add("D2", "aliases", _rewrite, providers=("aliases",))
    add("D2", "reference", _rewrite, providers=("references",))
    add("D2", "multi", _rewrite, providers=("aliases", "references"))

    add("B3", "scan", partial(_index, lexical=False))
    add("B3", "fts", partial(_index, mixed_tokens=False))
    add("B3", "ngram", _index)
    add("B3", "flat", partial(_index, lexical=False), providers=("embed",))
    add("B3", "mixed", _index, providers=("embed",))
    add("D3", "recent", _recent, requires={"B3": ("scan",)})
    for name, search, indexes in (
        ("boolean", _lexical_search, ("fts", "ngram")),
        ("dense", _semantic_search, ("flat",)),
        ("hybrid", _hybrid_search, ("mixed",)),
    ):
        add("D3", name, partial(_date_or_search, search=search), requires={"B3": indexes})
    add("D4", "score", lambda ranking, rows, query: ranking)
    add("D4", "recent", _by_time)
    for mode in ("budget", "fair", "snippet", "layered"):
        add("D5", mode, partial(_render, mode=mode))
    for mode in ("weighted", "window", "window_weighted"):
        add("D5", mode, partial(_windows, mode=mode))
