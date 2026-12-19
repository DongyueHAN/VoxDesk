"""Public contracts. Only the evaluator sees Case and its annotations."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, Protocol


@dataclass(frozen=True)
class Turn:
    role: str
    text: str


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

    @property
    def text(self) -> str:
        return " ".join(t.text for t in self.turns)


@dataclass(frozen=True)
class Request:
    text: str
    now: datetime
    k: int = 5
    scope: str = ""
    persona: str = ""
    budget: int = 2000  # characters, not tokens
    as_of: datetime | None = None

    def __post_init__(self):
        if self.k < 1 or self.budget < 1 or self.now.utcoffset() is None:
            raise ValueError("positive k, budget and timezone-aware now required")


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
class Ranking:
    ids: tuple[str, ...]
    details: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Result:
    ranking: Ranking
    triggered: bool
    context: tuple[tuple[str, str], ...]  # ID and exact text delivered
    trace: dict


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
