"""Replay native application text limits in isolation, without session reloading."""
from events import EventStore
from recall import excerpt_span, format_hits, injection_preview, recall

from .contracts import Request, Session
from .engine import project
from .matrix import PLANS


def replay_delivery(history: tuple[Session, ...], request: Request) -> dict:
    """Use EXP-0012 visibility, then application limits (not lab k/budget).

    Text stays local. Event IDs are local to this replay. Turn indices and
    half-open character offsets address the supplied, untrimmed input.
    """
    rows = project(history, request, PLANS["EXP-0012"].strategies, False)
    origins = {}
    with EventStore(":memory:") as db:
        for row in rows:
            for index, turn in enumerate(row.turns):
                event = db.append_message(row.id, dict(
                    role=turn.role, text=turn.text, created_at=row.at.isoformat()
                ))
                origins[event] = (index, turn.text)
        result = recall(request.text, store=db, now=request.now)
    injection, count = injection_preview(result)
    hits = []
    for position, hit in enumerate(result["hits"]):
        index, text = origins[hit["event_id"]]
        offset = len(text) - len(text.lstrip())
        start, end = excerpt_span(text.strip(), result["keyword"])
        if text[offset + start:offset + end] != hit["text"]:
            raise ValueError("excerpt does not match source")
        hits.append(dict(event=hit["event_id"], session=hit["conversation_id"],
                         turn=index, start=offset + start, end=offset + end,
                         injected=position < count, truncated=end - start < len(text.strip())))
    return dict(tool=format_hits(result), inject=injection, hits=hits)
