"""Public contracts. Only the evaluator sees Case and its annotations."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, NamedTuple, Protocol

from .provenance import Chunk, Evidence, Source


@dataclass(frozen=True)
class Turn:
    role: str
    text: str
    record_id: str = ""
    parent_id: str | None = None
    locator: str = ""


@dataclass(frozen=True)
class Session:
    id: str
    at: datetime
    turns: tuple[Turn, ...]
    scope: str = ""
    persona: str = ""
    key: str = ""  # explicit state slot within a scope/persona
    expires: datetime | None = None
    pinned: bool = False
    source: str = "dialogue"
    allowed: bool = True
    origin: Source | None = None

    @property
    def text(self) -> str:
        return " ".join(t.text for t in self.turns)


@dataclass(frozen=True)
class Limits:
    candidate_k: int
    rerank_k: int
    context_k: int
    context_budget: int

    def __post_init__(self):
        values = self.candidate_k, self.rerank_k, self.context_k, self.context_budget
        if any(type(v) is not int or v < 1 for v in values):
            raise ValueError("limits must be positive integers")
        if not self.candidate_k >= self.rerank_k >= self.context_k:
            raise ValueError("require candidate_k >= rerank_k >= context_k")

    @classmethod
    def resolve(cls, k, budget, candidate_k=None, rerank_k=None, context_k=None, context_budget=None):
        if any(type(v) is not int or v < 1 for v in (k, budget)):
            raise ValueError("k and budget must be positive integers")
        first = k if candidate_k is None else candidate_k
        if type(first) is not int:
            raise ValueError("candidate_k must be a positive integer")
        final = min(k, first) if rerank_k is None else rerank_k
        return cls(first, final, final if context_k is None else context_k,
                   budget if context_budget is None else context_budget)


@dataclass(frozen=True)
class Request:
    text: str
    now: datetime
    k: int = 5
    scope: str = ""
    persona: str = ""
    budget: int = 2000  # characters, not tokens
    as_of: datetime | None = None
    candidate_k: int | None = None
    rerank_k: int | None = None
    context_k: int | None = None
    context_budget: int | None = None

    @property
    def limits(self) -> Limits:
        return Limits.resolve(self.k, self.budget, self.candidate_k, self.rerank_k,
                              self.context_k, self.context_budget)

    def __post_init__(self):
        if self.now.utcoffset() is None:
            raise ValueError("positive k, budget and timezone-aware now required")
        _ = self.limits


@dataclass(frozen=True)
class Case:
    id: str
    category: str
    history: tuple[Session, ...]
    request: Request
    gold: frozenset[str]  # empty for a negative probe
    needs_recall: bool | None = None
    forbidden: frozenset[str] = frozenset()
    # Optional evaluator-only excerpts. Require at least one whole labelled
    # turn in every gold session for a positive text-coverage result.
    evidence: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class RouteScore:
    route: str
    rank: int
    score: float | None


@dataclass(frozen=True)
class Candidate:
    sid: str
    chunk: Chunk
    routes: tuple[RouteScore, ...]
    recall_rank: int
    rerank_rank: int | None = None
    original_spans: tuple[Evidence, ...] = ()

    @property
    def id(self):
        return self.chunk.id


class Excerpt(NamedTuple):
    sid: str
    text: str
    start: int
    end: int


@dataclass(frozen=True)
class Ranking:
    ids: tuple[str, ...]
    details: dict = field(default_factory=dict)


@dataclass(frozen=True)
class CandidateRanking(Ranking):
    candidates: tuple[Candidate, ...] = ()


@dataclass(frozen=True)
class Result:
    ranking: Ranking
    triggered: bool
    context: tuple[tuple[str, str], ...]  # ID and exact text delivered
    trace: dict
    recalled: tuple[Candidate, ...] = ()
    evidence: tuple[Evidence, ...] = ()


@dataclass(frozen=True)
class Plan:
    id: str
    name: str
    parent: str | None
    strategies: dict[str, str]
    status: str = "ready"  # ready, external (needs host), planned


class Store(Protocol):
    def put(self, session: Session) -> None: ...
    def all(self) -> tuple[Session, ...]: ...
    def delete(self, sid: str) -> None: ...
    def close(self) -> None: ...


class Ranker(Protocol):
    def __call__(self, history: tuple[Session, ...], request: Request,
                 strategies: dict[str, str]) -> Ranking: ...


class Engine(Protocol):
    def ingest(self, session: Session) -> None: ...
    def forget(self, sid: str) -> None: ...
    def retrieve(self, request: Request) -> Result: ...
    def close(self) -> None: ...


# The caller supplies a tool decision, not an answer key. Empty means skip.
ToolDecision = Callable[[Request, str], str | None]
Embed = Callable[[list[str]], list[list[float]]]
Summarize = Callable[[Session], str]
