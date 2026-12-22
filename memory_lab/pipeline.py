"""Fixed policy boundaries and execution order for trusted, in-process lab strategies."""
from collections import Counter
from contextlib import AbstractContextManager
from dataclasses import asdict, replace
from math import isfinite
from datetime import date
from types import MappingProxyType

from events import TZ
from .contracts import (Candidate, CandidateRanking, Excerpt, Ranking, Request, Result,
                        RouteScore, Session)
from . import chunking, postprocess, provenance
from .plugin_search import Query, run_queries, transform_query


def _same_source(a, b):
    return isinstance(a, Session) and replace(a, turns=b.turns) == b


def _check_rows(axis, before, after, *, projection=False):
    allowed = {s.id: s for s in before}
    out = tuple(after)
    for s in out:
        original = allowed.pop(s.id, None)
        if original is None or not (_same_source(s, original) if projection else s == original):
            raise ValueError(f"{axis} changed visibility or source identity")
    return out


def _candidates(axis, ranking, rows, k):
    allowed = {s.id: s for s in rows}
    if not isinstance(ranking, Ranking) or not isinstance(ranking.ids, tuple):
        raise ValueError(f"{axis} must return Ranking with immutable ids")
    ids = ranking.ids
    if len(ids) > k or len(set(ids)) != len(ids) or not set(ids) <= allowed.keys():
        raise ValueError(f"{axis} returned invalid candidates")
    return tuple(allowed[sid] for sid in ids)


def _parent(row):
    return row.parent if isinstance(row, chunking.ChunkRow) else row


def _recall(initial, rows, original):
    if not isinstance(initial.details, dict):
        raise ValueError("invalid D3 metadata")
    routes = initial.details.get("routes", {})
    if not isinstance(routes, dict) or not routes.keys() <= set(initial.ids):
        raise ValueError("invalid D3 route metadata")
    result = []
    for position, row in enumerate(rows, 1):
        scores = []
        per_route = routes.get(row.id, {})
        if not isinstance(per_route, dict):
            raise ValueError("invalid D3 route map")
        for name, data in per_route.items():
            if not isinstance(data, dict) or not {"rank", "score"} <= data.keys():
                raise ValueError("missing D3 route rank or score")
            rank, score = data["rank"], data["score"]
            if (not isinstance(name, str) or not name or type(rank) is not int or rank < 1
                    or (score is not None and (type(score) not in (int, float) or not isfinite(score)))):
                raise ValueError("invalid D3 route rank or score")
            scores.append(RouteScore(name, rank, score))
        parent = _parent(row)
        source = original[parent.id]
        chunk = row.chunk if isinstance(row, chunking.ChunkRow) else provenance.make_chunk(source, row)
        spans = (provenance.locate(source, parent, chunk, chunk.start, chunk.end)
                 if chunk.start < chunk.end else ())
        result.append(Candidate(row.id, chunk, tuple(scores), position, original_spans=spans))
    return CandidateRanking(initial.ids, initial.details, tuple(result))


def _prefix(ranking, candidates, k):
    ids = ranking.ids[:k]
    selected = tuple(replace(candidates[sid], rerank_rank=i) for i, sid in enumerate(ids, 1))
    details = dict(ranking.details)
    # D4 may return IDs alone. Keep D3 scores authoritative and scoped to this prefix.
    details["routes"] = {
        c.sid: {r.route: dict(rank=r.rank, score=r.score) for r in c.routes} for c in selected
    }
    return CandidateRanking(ids, details, selected)


def _context(rows, excerpts, budget, original, candidates, *, expand=False):
    available = {s.id: s for s in rows}
    context, evidence, spans = [], [], []
    for item in excerpts:
        expanded = isinstance(item, postprocess.ParentExcerpt)
        if expanded and not expand:
            raise ValueError("D5 cannot expand a parent in this mode")
        if expanded or isinstance(item, Excerpt):
            sid, text, start, end = item
        else:
            # Legacy custom D5 plugins can return pairs only for unambiguous text.
            sid, text = item
            if sid not in available or not isinstance(text, str):
                raise ValueError("D5 returned an unknown source or invalid text")
            body = available[sid].text
            start = body.find(text)
            if start != body.rfind(text):
                raise ValueError("D5 requires explicit offsets for repeated text")
            end = start + len(text)
        row = available.pop(sid, None)
        if expanded:
            row = _parent(row)
        if (row is None or not isinstance(text, str) or not text
                or type(start) is not int or type(end) is not int
                or not 0 <= start < end <= len(row.text) or row.text[start:end] != text):
            raise ValueError("D5 must deliver a unique excerpt from a ranked source")
        budget -= len(text)
        if budget < 0:
            raise ValueError("D5 exceeded budget")
        context.append((sid, text))
        parent = _parent(row)
        source = original[parent.id]
        chunk = provenance.make_chunk(source, parent) if expanded else candidates[sid].chunk
        a, b = start + chunk.start, end + chunk.start
        spans.append((sid, start, end))
        evidence.extend(provenance.locate(source, parent, chunk, a, b))
    return tuple(context), tuple(evidence), spans


class Pipeline(AbstractContextManager):
    def __init__(self, config, bound):
        self.cfg = MappingProxyType(config)
        self._bound = bound
        self._writes = Counter(B1=1)
        self.store = bound["B1"]()

    def ingest(self, session: Session):
        if not session.id or session.at.utcoffset() is None or (
                session.expires is not None and session.expires.utcoffset() is None):
            raise ValueError("session ID and aware dates required")
        if not session.allowed:
            return
        self._writes["A1"] += 1
        row = self._bound["A1"](session)
        if row is None:
            return
        if not _same_source(row, session):
            raise ValueError("A1 changed source metadata")
        self._writes["A2"] += 1
        accept = self._bound["A2"](row)
        if not isinstance(accept, bool):
            raise ValueError("A2 must return bool")
        if accept:
            self.store.put(row)

    def forget(self, sid):
        self.store.delete(sid)

    def _visible(self, request, call, since=date.min, until=date.max):
        cutoff = request.as_of or request.now
        if cutoff.utcoffset() is None or cutoff > request.now:
            raise ValueError("invalid as_of")
        # Policies can narrow this namespace but never expand it. Resolve conflicts
        # before discarding expired updates so old values cannot spring back.
        # Expired rows carry only conflict metadata. Their text never reaches a reader.
        rows = tuple((replace(s, turns=()) if s.expires and s.expires <= cutoff else s)
                     for s in self.store.all() if s.allowed and s.at <= cutoff
                     and (not s.scope or s.scope == request.scope)
                     and (not s.persona or s.persona == request.persona))
        for axis in ("E2", "C3", "C2"):
            rows = _check_rows(axis, rows, call(axis, rows, request))
        rows = tuple(s for s in rows if (s.expires is None or s.expires > cutoff)
                     and since <= s.at.astimezone(TZ).date() <= until)
        for axis in ("C1", "C4"):
            rows = _check_rows(axis, rows, call(axis, rows, request))
        return rows

    def _prepare(self, rows, original, call):
        for axis in ("A3", "A4"):
            rows = _check_rows(axis, rows, call(axis, rows), projection=True)
        output = call("B2", rows)
        if isinstance(output, chunking.Partitions):
            return chunking.materialize(original, rows, output)
        return _check_rows("B2", rows, output, projection=True)

    def index_rows(self) -> tuple[Session, ...]:
        """Explicit offline build only. A query must still narrow its own view."""
        rows = tuple(s for s in self.store.all() if s.allowed)
        return self._prepare(rows, {s.id: s for s in rows},
                             lambda axis, *args: self._bound[axis](*args))

    def resolve(self, evidence: provenance.Evidence, request: Request) -> str:
        """Recheck visibility and version, including after forgetting or supersession."""
        rows = self._visible(request, lambda axis, *args: self._bound[axis](*args))
        for row in rows:
            if provenance.source_of(row) == evidence.source:
                return provenance.resolve(row, evidence)
        raise ValueError("evidence unavailable")

    def retrieve(self, request: Request) -> Result:
        cutoff = request.as_of or request.now
        if cutoff.utcoffset() is None or cutoff > request.now:
            raise ValueError("invalid as_of")
        limits = request.limits
        trace = dict(limits=asdict(limits), recalled=(),
                     counts=dict(candidates=0, reranked=0, contexts=0, chars=0),
                     pipeline="plugins", selected=dict(self.cfg), writes=dict(self._writes),
                     executed=[], context_chars=0)

        def call(axis, *args):
            trace["executed"].append(axis)
            return self._bound[axis](*args)

        skill = call("E1", request)
        if not isinstance(skill, str):
            raise ValueError("E1 must return text")
        trace["skill_chars"] = len(skill)
        text = call("D1", request, skill)
        if text is None:
            trace["query"] = dict(original=request.text, trigger=None, subqueries=[])
            return Result(Ranking(()), False, (), trace)
        if not isinstance(text, str):
            raise ValueError("D1 must return a query or None")
        query = transform_query(call, request, text, self.cfg["D2"])
        if not isinstance(query, Query) or not isinstance(query.text, str):
            raise ValueError("D2 must return a Query")
        since = date.fromisoformat(query.since) if query.since else date.min
        until = date.fromisoformat(query.until) if query.until else date.max
        if since > until:
            raise ValueError("D2 returned a reversed time interval")

        rows = self._visible(request, call, since, until)
        original = {s.id: s for s in rows}
        rows = self._prepare(rows, original, call)
        trace["eligible"] = len(rows)
        index = call("B3", rows)
        initial = run_queries(call, index, query, limits.candidate_k, rows, trace, request.text, text)
        rows = _candidates("D3", initial, rows, limits.candidate_k)
        recalled = _recall(initial, rows, original)
        candidates = {c.sid: c for c in recalled.candidates}
        if any(isinstance(row, chunking.ChunkRow) for row in rows):
            trace["parents"] = {row.id: _parent(row).id for row in rows}
        trace["recalled"] = recalled.ids
        trace["candidates"] = [asdict(c) for c in recalled.candidates]

        # Validate the full response before cutting it, including any rejected tail.
        ordered = call("D4", recalled, rows, query)
        final = _candidates("D4", ordered, rows, limits.candidate_k)
        ranking = _prefix(ordered, candidates, limits.rerank_k)
        delivery = _prefix(ranking, candidates, limits.context_k)
        view = final[:limits.context_k]
        bounded = replace(request, k=limits.context_k, budget=limits.context_budget,
                          **asdict(limits))
        mode = self.cfg["D5"]
        if mode in ("passthrough", "dedup", "expand", "compress"):
            fresh = self._visible(request, call, since, until)
            current = {s.id: s for s in fresh}
            if any(current.get(_parent(s).id) != original[_parent(s).id] for s in view):
                raise ValueError("D5 source changed or unavailable")
        excerpts = call("D5", view, delivery, bounded)
        if isinstance(excerpts, postprocess.Delivery):
            trace["delivery"] = excerpts.report
        context, evidence, spans = _context(view, excerpts, limits.context_budget, original,
                                            candidates, expand=mode == "expand")
        chars = sum(len(t) for _, t in context)
        trace.update(context_chars=chars, spans=spans, evidence=[asdict(e) for e in evidence],
                     counts=dict(candidates=len(recalled.ids), reranked=len(ranking.ids),
                                 contexts=len(context), chars=chars))
        return Result(ranking, True, context, trace, recalled.candidates, evidence)

    def close(self):
        self.store.close()

    def __exit__(self, *args):
        self.close()
