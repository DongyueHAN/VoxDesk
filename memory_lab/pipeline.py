"""Fixed policy boundaries and execution order for trusted, in-process lab strategies."""
from collections import Counter
from contextlib import AbstractContextManager
from dataclasses import replace
from datetime import date
from types import MappingProxyType

from events import TZ
from .contracts import Ranking, Request, Result, Session
from .plugin_search import Query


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


def _context(rows, context, budget):
    text = {s.id: s.text for s in rows}
    result = tuple(context)
    for sid, excerpt in result:
        if sid not in text or not isinstance(excerpt, str) or not excerpt or excerpt not in text.pop(sid):
            raise ValueError("D5 must deliver a unique excerpt from a ranked source")
        budget -= len(excerpt)
        if budget < 0:
            raise ValueError("D5 exceeded budget")
    return result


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

    def retrieve(self, request: Request) -> Result:
        cutoff = request.as_of or request.now
        if cutoff.utcoffset() is None or cutoff > request.now:
            raise ValueError("invalid as_of")
        trace = dict(pipeline="plugins", selected=dict(self.cfg), writes=dict(self._writes),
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
            return Result(Ranking(()), False, (), trace)
        if not isinstance(text, str):
            raise ValueError("D1 must return a query or None")
        query = call("D2", replace(request, text=text))
        if not isinstance(query, Query) or not isinstance(query.text, str):
            raise ValueError("D2 must return a Query")
        since = date.fromisoformat(query.since) if query.since else date.min
        until = date.fromisoformat(query.until) if query.until else date.max
        if since > until:
            raise ValueError("D2 returned a reversed time interval")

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
        for axis in ("A3", "A4", "B2"):
            rows = _check_rows(axis, rows, call(axis, rows), projection=True)
        trace["eligible"] = len(rows)
        index = call("B3", rows)
        initial = call("D3", index, query, request.k)
        candidates = _candidates("D3", initial, rows, request.k)
        trace["recalled"] = initial.ids
        ranking = call("D4", initial, candidates, query)
        final = _candidates("D4", ranking, candidates, request.k)
        context = _context(final, call("D5", final, ranking, request), request.budget)
        trace["context_chars"] = sum(len(t) for _, t in context)
        return Result(ranking, True, context, trace)

    def close(self):
        self.store.close()

    def __exit__(self, *args):
        self.close()
