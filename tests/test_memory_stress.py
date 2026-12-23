from unittest.mock import Mock, patch

from events import EventStore
from memory_lab.assist import assist, prefetch
from memory_lab.stress import NOW, OLD, QUESTION, UPDATE, evaluate
from recall import INJECT_CHARS, MAX_HITS


def test_stress_injected_evidence_and_abstention():
    report = evaluate()
    assert report["passed"] == report["total"] == 16, [
        r for r in report["cases"] if not r["passed"]]
    assert max(r["messages"] for r in report["cases"]) == 258
    assert sum(r["abstained"] for r in report["cases"]) == 7


def test_exact_injection_boundary_includes_format_and_instruction():
    with EventStore(":memory:") as store:
        for i, body in enumerate((OLD, UPDATE)):
            store.append_message(str(i), dict(role="user", text=body, created_at=NOW.isoformat()))
        full = assist(QUESTION, store, now=NOW)
        assert OLD in full and UPDATE in full and len(full) <= INJECT_CHARS
        with patch("memory_lab.assist.INJECT_CHARS", len(full)):
            assert assist(QUESTION, store, now=NOW) == full
        with patch("memory_lab.assist.INJECT_CHARS", len(full) - 1):
            partial = assist(QUESTION, store, now=NOW)
            assert OLD not in partial and UPDATE not in partial and "证据不足" in partial


def test_role_saturation_is_bounded_and_fails_closed():
    store = Mock()
    store.search_messages.side_effect = lambda key, **kw: [{"role": "assistant"}] * kw["limit"]
    assert prefetch(QUESTION, store, now=NOW) == []
    calls = store.search_messages.call_args_list
    assert [c.kwargs["limit"] for c in calls] == [MAX_HITS + 1, 8 * MAX_HITS + 1]
    assert all(c.kwargs["until"] == NOW for c in calls)


def test_indirect_correction_blocks_stale_answer_but_not_older_or_future_noise():
    from datetime import timedelta

    with EventStore(":memory:") as db:
        def add(role, offset, text):
            db.append_message(str(offset), dict(role=role, text=text,
                              created_at=(NOW + timedelta(seconds=offset)).isoformat()))

        update = "更正，那个杯子改放在南楼。"
        add("user", -4, update)
        add("user", -3, OLD)
        add("assistant", -2, update)
        add("user", 1, update)
        assert OLD in assist(QUESTION, db, now=NOW)
        add("user", -1, update)
        assert "证据不足" in assist(QUESTION, db, now=NOW)


def test_frozen_long_history():
    from dataclasses import asdict
    import hashlib
    import json
    from memory_lab.holdout import long_history

    encoded = json.dumps([asdict(p) for p in long_history()], sort_keys=True).encode()
    assert hashlib.sha256(encoded).hexdigest() == (
        "878096d8215a0c4b02cc9d4e8f92990460461c3430194bd9217d0f47879fe849")
