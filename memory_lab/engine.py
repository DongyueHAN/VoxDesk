"""Deterministic memory policies. No implicit LLM, account, global DB or clock."""
from __future__ import annotations

from contextlib import AbstractContextManager
from dataclasses import replace
from pathlib import Path
import re
from time import perf_counter_ns

from .contracts import Embed, Plan, Ranker, Ranking, Request, Result, Session, Store, Summarize, ToolDecision, Turn
from .evolution import expand, extract
from .storage import MemoryStore, SQLiteStore

SKILL_INDEX = "回顾用户先前的活动、偏好或项目状态时使用记忆检索。"
SKILL = SKILL_INDEX + "仅在当前上下文不足时查询。提取实体与时间，保留否定和例外。缺证据时说明未知。"
HISTORY = re.compile(r"上周|上次|上月|昨天|之前|以前|记得|我的|我(?:学|做|喜欢|完成)|进度|继续|习惯|偏好"
                     r"|\b(?:my|previously|last week|yesterday|remember)\b", re.I)


def trigger(req: Request, strategies: dict, decide: ToolDecision | None):
    mode = strategies["D1"]
    matched = bool(HISTORY.search(req.text))
    skills = {"none": "", "index": SKILL_INDEX, "full": SKILL,
              "rules": SKILL if matched else "", "model": SKILL_INDEX}
    skill = skills[strategies["E1"]]
    if mode == "off":
        return None, skill, "off"
    if mode == "always":
        return req.text, skill, "always"
    if mode == "rules" or (mode == "hybrid" and matched):
        return req.text if matched else None, skill, "rule"
    if mode not in ("tool", "skill", "hybrid") or decide is None:
        raise ValueError("host tool decision required")
    query = decide(req, skill)
    return query if query and query.strip() else None, skill, "host"


def project(rows, req, cfg, allow_later):
    cutoff = req.as_of or req.now
    if cutoff.utcoffset() is None or cutoff > req.now:
        raise ValueError("invalid as_of")
    visible = {}
    ordered = sorted(rows, key=lambda row: row.at)
    for row in ordered:
        if not row.allowed:
            continue
        if row.scope and row.scope != req.scope:
            continue
        if row.persona and (cfg["E2"] != "split" or row.persona != req.persona):
            continue
        if row.at > cutoff and not (allow_later and not req.as_of and row.at.date() == cutoff.date()):
            continue
        identity = ("id", row.id)
        if row.key and cfg["C2"] in ("latest", "evidence"):
            identity = ("key", row.scope, row.persona, row.key)
            if cfg["C2"] == "evidence" and identity in visible:
                # Explicit confirmation outranks a later unconfirmed mention.
                if visible[identity].pinned and not row.pinned:
                    continue
        elif cfg["C4"] == "exact":
            identity = ("same", row.scope, row.persona, row.key, row.turns)
        visible[identity] = row
    # A superseded value never springs back just because its replacement expired.
    keep = {row.id for row in visible.values()
            if not (cfg["C1"] == "expiry" and row.expires and row.expires <= cutoff)}
    return tuple(row for row in rows if row.id in keep)


def render(rows, ids, budget, mode, terms=()):
    texts = [rows[sid].text for sid in ids]
    if mode == "matched":
        # In-session reranking uses query vocabulary alone. Divide the budget
        # between sessions before giving any spare room to earlier ranks.
        from .retrieval import _tokens
        words = set(terms)
        texts = []
        for sid in ids:
            def relevance(turn):
                return len(words.intersection(_tokens(turn.text, False)))
            turns = sorted(rows[sid].turns, key=relevance, reverse=True)
            texts.append(" ".join(t.text for t in turns))
    if mode == "snippet":
        texts = [body[:160] for body in texts]
    elif mode in ("layered", "matched", "fair"):
        # First allocate previews to all hits, then expand in rank order.
        preview = budget // max(1, len(ids))
        if mode == "layered":
            preview = min(80, preview)
        reserved = sum(min(len(t), preview) for t in texts)
        for i, text in enumerate(texts):
            reserved -= min(len(text), preview)
            texts[i] = text[:budget-reserved]
            budget -= len(texts[i])
        return tuple((sid, t) for sid, t in zip(ids, texts) if t)
    result = []
    for sid, text in zip(ids, texts):
        if budget <= 0:
            break
        if text:
            result.append((sid, text[:budget]))
            budget -= len(result[-1][1])
    return tuple(result)


def LabEngine(plan: Plan, *, allow_later_same_day=False, **options):
    """Keep historical semantics only for the original EXP-0001…0082 definitions."""
    from .matrix import LEGACY
    if plan.id in LEGACY:
        if plan.strategies != LEGACY[plan.id]:
            raise ValueError("frozen experiment changed; use assemble() or a new plan ID")
        return _LegacyEngine(plan, allow_later_same_day=allow_later_same_day, **options)
    from .plugins import assemble
    from .matrix import AXES
    if plan.status == "planned" or set(plan.strategies) != set(AXES):
        raise ValueError("new experiments require an executable, complete 18-axis plan")
    if allow_later_same_day:
        raise ValueError("plugin experiments require a strict cutoff")
    if "ranker" in options or "store" in options:
        raise ValueError("register replacements by axis for plugin experiments")
    return assemble(plan.strategies, **options)


class _LegacyEngine(AbstractContextManager):
    def __init__(self, plan: Plan, *, store: Store | None = None,
                 path: Path | str = ":memory:", ranker: Ranker | None = None,
                 decide: ToolDecision | None = None, embed: Embed | None = None,
                 summarize: Summarize | None = None,
                 allow_later_same_day: bool = False):
        if plan.status == "planned":
            raise ValueError(f"{plan.id} has no implementation")
        self.cfg = dict(plan.strategies)
        if self.cfg["B3"] in ("lsa", "lsa_mixed"):
            from .semantic import lsa
            embed = lsa
        self.summarize = summarize
        if self.cfg["B2"] == "summary_tree" and summarize is None:
            raise ValueError("summary provider required")
        if self.cfg["D3"] in ("dense", "hybrid") and embed is None:
            raise ValueError("embedding provider required")
        if self.cfg["D1"] in ("tool", "skill", "hybrid") and decide is None:
            raise ValueError("tool decision required")
        self.decide = decide
        self.allow_later = allow_later_same_day
        if ranker is None:
            from .retrieval import rank
            def ranker(history, request, strategies):
                return rank(history, request, strategies, embed=embed)
        self.rank = ranker
        if store is not None:
            self.store = store
        elif self.cfg["B1"] == "sqlite":
            self.store = SQLiteStore(path)
        elif self.cfg["B1"] == "memory":
            self.store = MemoryStore()
        else:
            raise ValueError("unsupported storage")

    def ingest(self, session: Session):
        if not session.id or session.at.utcoffset() is None or (
                session.expires and session.expires.utcoffset() is None):
            raise ValueError("session ID and timezone-aware dates required")
        if not session.allowed or (session.source == "document" and self.cfg["A1"] != "documents"):
            return
        if self.cfg["A2"] == "explicit" and not session.pinned:
            return
        if self.cfg["A1"] == "user":
            session = replace(session, turns=tuple(t for t in session.turns if t.role == "user"))
            if not session.turns:
                return
        self.store.put(session)

    def forget(self, sid: str):
        self.store.delete(sid)

    def retrieve(self, request: Request) -> Result:
        if any(v is not None for v in (request.candidate_k, request.rerank_k,
                                        request.context_k, request.context_budget)):
            raise ValueError("stage limits require plugin experiments only")
        query, skill, decision = trigger(request, self.cfg, self.decide)
        trace = dict(decision=decision, skill_chars=len(skill))
        if query is None:
            return Result(Ranking(()), False, (), trace)
        rows = project(self.store.all(), request, self.cfg, self.allow_later)
        original = {s.id: s for s in rows}
        if self.cfg["A3"] == "structured":
            # Index explicit source keys together with their supporting text.
            rows = tuple(replace(s, turns=(Turn("fact", s.key), *s.turns)) if s.key else s
                         for s in rows)
        elif self.cfg["A3"] == "extract":
            rows = extract(rows)
        elif self.cfg["B2"] == "summary_tree":
            # Rebuild on demand from authorized evidence; no stale summary cache.
            rows = tuple(replace(s, turns=(Turn("summary", self.summarize(s)),)) for s in rows)
            trace["summary_count"] = len(rows)
            if self.cfg["C4"] == "skill":
                # Keep recurring procedures as proposals only. Never execute them.
                repeats = {}
                for s in rows:
                    if s.text.strip():
                        repeats.setdefault(s.text.strip(), []).append(s.id)
                trace["skill_candidate_sources"] = [ids for ids in repeats.values() if len(ids)>1]
        by_id = {s.id: s for s in rows}
        strategies = self.cfg
        if strategies["D3"] == "graph":
            strategies = dict(strategies, D3="boolean", B3="ngram")
        elif strategies["B3"] == "lsa_mixed":
            strategies = dict(strategies, B3="mixed")
        start = perf_counter_ns()
        ranking = self.rank(rows, replace(request, text=query), strategies)
        if self.cfg["C4"] in ("links", "entity"):
            candidates = rows
            since, until = ranking.details.get("since"), ranking.details.get("until")
            if since and until:
                from events import TZ
                candidates = tuple(s for s in rows if since <= s.at.astimezone(TZ).date().isoformat() <= until)
            trace["seeds"] = ranking.ids
            ranking = replace(ranking, ids=expand(candidates, ranking.ids, request.k))
        elapsed = (perf_counter_ns()-start)/1e6
        ids = ranking.ids
        if len(ids) > request.k or len(ids) != len(set(ids)) or not set(ids) <= by_id.keys():
            raise ValueError("invalid ranker output")
        view = original if self.cfg["A3"] == "sourced" else by_id
        mode = self.cfg["D5"]
        terms = ranking.details.get("terms", ())
        if mode in ("window", "weighted", "window_weighted"):
            from .windows import load_windows

            context, trace["spans"] = load_windows(view, ids, request.budget, mode, terms)
        else:
            context = render(view, ids, request.budget, mode, terms)
        trace.update(eligible=len(rows), rank_ms=elapsed, context_chars=sum(len(t) for _,t in context))
        return Result(ranking, True, context, trace)

    def close(self):
        self.store.close()

    def __exit__(self, *args):
        self.close()
