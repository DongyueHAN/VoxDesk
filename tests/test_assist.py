from dataclasses import asdict
from datetime import datetime, timedelta
import hashlib
import json
from unittest.mock import Mock

import pytest

from events import EventStore, TZ
from memory_lab.assist import assist, prefetch, terms
from memory_lab.holdout import followup, probes, receipt

NOW = datetime(2026, 12, 23, 12, tzinfo=TZ)


def test_followup_frozen_and_separate():
    items = followup()
    assert hashlib.sha256(json.dumps([asdict(p) for p in items], sort_keys=True).encode()).hexdigest() == (
        "ea0608a2ca51f1221f10947f4601306e77fd49831205d6ed0b6a2a92d81b26d0")
    assert not {p.question for p in items}.intersection(p.question for p in probes())
    assert len({p.id for p in items}) == 8


def test_dates_roles_future_and_multiple_keys():
    with EventStore(":memory:") as db:
        for i, (role, hours) in enumerate([("user", -24), ("assistant", -24),
                                           ("user", -72), ("user", 1)]):
            db.append_message(str(i), dict(role=role, text="松木书桌在西楼",
                              created_at=(NOW + timedelta(hours=hours)).isoformat()))
        rows = prefetch("昨天我的松木书桌在哪里？只答地点", db, now=NOW)
        assert [r["conversation_id"] for r in rows] == ["0"]
        assert all(r["conversation_id"] != "3" for r in prefetch("我的松木书桌在哪", db, now=NOW))


def test_no_unbounded_or_unwanted_lookups():
    store = Mock()
    for text in ("我的？", "别查我的历史", "不用检索我的松木书桌", "解释一下松木结构"):
        prefetch(text, store)
    store.search_messages.assert_not_called()
    assert len(terms("我的" + "".join(chr(0x5000+i) for i in range(60)))) <= 16


def test_original_probes_and_whole_evidence():
    for p in probes():
        with EventStore(":memory:") as db:
            for i, text in enumerate(p.history):
                db.append_message(str(i), dict(role="user", text=text))
            result = assist(p.question, db)
            if not p.needs_recall:
                assert result is None
            else:
                assert p.history[0] in result
                assert len(result) <= 800
    with EventStore(":memory:") as db:
        db.append_message("a", dict(role="user", text="松木书桌" + "长"*900 + "更正，取消"))
        assert "证据不足" in assist("我的松木书桌在哪", db)


def test_assisted_injection_never_counts_as_a_tool_call():
    rows = [dict(mode="tool", id=p.id, assisted=True, calls=1, toolRounds=0, ms=1,
                 frames=[dict(called=False, injected=p.needs_recall)], text=p.expected)
            for p in followup()]
    with pytest.raises(ValueError):
        receipt("tool", rows, second=True)
    report = receipt("tool", rows, assisted=True, second=True)["summary"]["followup"]
    assert report["called"] == 0 and report["injected"] == 5


def test_hint_is_not_a_lookup_and_cannot_mix_with_prefetch():
    from memory_lab.assist import tool_hint

    assert "recall" in tool_hint("我的松木书桌放在哪？")
    assert "时间范围" in tool_hint("昨天我的松木书桌放在哪？")
    assert not tool_hint("不要查我的松木书桌")
    assert not tool_hint("介绍一下松木书桌")
    with pytest.raises(ValueError):
        receipt("tool", [], hint=True, assisted=True)
    with pytest.raises(ValueError, match="hint"):
        receipt("tool", [dict(mode="tool", id="fu-01", hint=True)], second=True)


def test_overflow_does_not_hide_a_correction():
    with EventStore(":memory:") as db:
        for i in range(10):
            db.append_message(str(i), dict(role="user", text=f"松木书桌放在{i}楼"))
        assert "证据不足" in assist("我的松木书桌在哪里", db)
