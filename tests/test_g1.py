from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import sqlite3

import pytest

from events import EventStore, TZ
from g1 import Host, Memory
import g1_facts


START = datetime(2026, 12, 23, tzinfo=TZ)
HOST = Host("user", "work", "a")


@pytest.fixture
def db():
    with EventStore(":memory:") as store:
        yield Memory(store, HOST, clock=lambda: START)


def test_boundary_only_cutoff_and_exact_evidence(db, monkeypatch):
    db.store.append_message("x", dict(role="user", text="我叫旧用户"))
    for i, (role, text) in enumerate([
        ("assistant", "我叫助手"), ("user", "我最喜欢的饮料是以后请你简短回答"),
        ("user", "我叫小江。"), ("user", "我住在上海市"), ("user", "我的猫叫汤圆")
    ]):
        db.record_message("x", role, text, request_id=str(i))
    cutoff = db.record_message("x", "user", "我住在上海市", request_id="3")
    assert not db.list_facts()
    first = db.close_session("x", cutoff)
    assert db.close_session("x", cutoff) == first
    assert len(db.list_facts()) == 2
    hit, = db.search_facts("上海市")
    assert (hit["quote"], hit["start"], hit["end"], hit["message_id"]) == ("上海市", 3, 6, cutoff)
    assert db.search_facts("小江") == db.list_facts(limit=1, offset=1)
    assert db.store.search_messages("上海市") == []
    db.close_session("x", cutoff+1)
    before = db.list_facts()
    assert len(before) == 3
    monkeypatch.setattr(g1_facts, "_extract", lambda _: pytest.fail("re-extracted"))
    assert db.rebuild() == 10
    assert db.rebuild() == 10
    assert before == db.list_facts()
    assert db.search_facts("上海市") == [hit]


def test_correction_then_forget_blocks_even_historical_evidence(db):
    first = db.record_message("x", "user", "我叫小明", request_id="old")
    db.close_session("x", first)
    row, = db.list_facts()
    obj = row["object_id"]
    later = Memory(db.store, HOST, clock=lambda: START+timedelta(seconds=10))
    args = dict(request_id="fix", previous_event_id=row["event_id"])
    corrected = later.correct_fact(obj, "李小明", **args)
    assert corrected == later.correct_fact(obj, "李小明", **args)
    with pytest.raises(ValueError):
        later.correct_fact(obj, "新值", **args)
    with pytest.raises(ValueError):
        later.correct_fact(obj, "旧值", request_id="race", previous_event_id=row["event_id"])
    assert later.get_fact(obj, as_of=START) == row
    for i in (1, 2):
        msg = later.record_message("x", "user", "我叫小明", request_id=f"repeat{i}")
        later.close_session("x", msg)
        if i == 1:
            # Q3 裁决：这是严格更新的新话语（新事件），可 supersede 更正；
            # 旧消息重放不在此列（见 test_delayed_close_cannot_undo_user_correction）。
            assert later.get_fact(obj)["value"] == "小明"
            later.forget_fact(obj, request_id="forget",
                              previous_event_id=later.get_fact(obj)["event_id"])
    later.rebuild()
    assert later.get_fact(obj, as_of=START) is None
    assert not later.search_facts("小明")
    assert not later.search_facts("李小明")


def test_expiry_and_literal_fts(db):
    expiry = START+timedelta(seconds=60)
    first = db.record_fact("entity", "小猫", "昵称", "毛球", request_id="1")
    obj = db.list_facts()[0]["object_id"]
    db.correct_fact(obj, 'A"BC%_', request_id="2", previous_event_id=first, valid_to=expiry)
    assert db.search_facts('A"BC') == db.search_facts('%_') == db.list_facts()
    assert not db.search_facts("毛球")
    assert not db.list_facts(as_of=expiry)
    assert not db.get_fact(obj, as_of=START-timedelta(seconds=1))
    with pytest.raises(ValueError):
        db.record_fact("policy", "助手", "语气", "简短", request_id="bad")


def test_scope_and_malformed_commands_are_atomic(db):
    cut = db.record_message("x", "user", "我住在杭州市", request_id="one")
    db.close_session("x", cut)
    row, = db.list_facts()
    for key in (("u", "work", "a"), ("user", "s", "a"), ("user", "work", "b")):
        other = Memory(db.store, Host(*key))
        assert not other.search_facts("杭州市")
        with pytest.raises(ValueError):
            other.close_session("x", cut)
        with pytest.raises(ValueError):
            other.forget_fact(row["object_id"], previous_event_id=row["event_id"], request_id="x")
    with pytest.raises(ValueError):
        db.close_session("other", cut)
    with pytest.raises(ValueError):
        db.record_message("x", "user", "不同", request_id="one")
    assert len(db.store.list_events()) == 3


def test_replay_and_close_failures_restore_every_projection(db, monkeypatch):
    cut = db.record_message("x", "user", "我住在苏州市", request_id="one")
    with monkeypatch.context() as patch:
        patch.setattr(g1_facts, "_extract", lambda _: 1/0)
        with pytest.raises(ZeroDivisionError):
            db.close_session("x", cut)
    assert len(db.store.list_events()) == 1
    db.close_session("x", cut)
    before = db.list_facts()
    with db.store.transaction(write=True) as conn:
        conn.execute("""CREATE TRIGGER fail BEFORE INSERT ON knowledge
                        BEGIN SELECT RAISE(ABORT,'fail'); END""")
    with pytest.raises(sqlite3.IntegrityError):
        db.rebuild()
    assert db.search_facts("苏州市") == before


def test_separate_writers_and_reopen(tmp_path):
    path = tmp_path / "events.db"
    with EventStore(path) as store:
        db = Memory(store, HOST)
        initial = db.record_fact("profile", "我", "姓名", "甲", request_id="first")
        obj = db.list_facts()[0]["object_id"]

    def correct(value):
        with EventStore(path) as store:
            db = Memory(store, HOST)
            try:
                return db.correct_fact(obj, value, request_id=value, previous_event_id=initial)
            except ValueError as e:
                assert "revision conflict" in str(e)
                return None

    with ThreadPoolExecutor(2) as pool:
        assert list(pool.map(correct, ["乙", "丙"])).count(None) == 1
    with EventStore(path) as store:
        db = Memory(store, HOST)
        assert db.rebuild() == 2
        assert db.get_fact(obj)["revision"] == 2


def test_delayed_close_and_long_history(db):
    old = db.record_message("old", "user", "我住在上海市", request_id="old")
    for i in range(500):
        db.record_message("new", "user", f"我住在杭州市的第{i}条路？", request_id=str(i))
    new = db.record_message("new", "user", "我住在杭州市", request_id="new")
    db.close_session("new", new)
    db.close_session("old", old)
    assert not db.search_facts("上海市")
    assert db.search_facts("杭州市")[0]["message_id"] == new
    assert db.rebuild() == 505

def test_host_grants_cannot_expand_by_mutation(tmp_path):
    with pytest.raises(TypeError):
        Host("u", "s", "c", personas="v11")
    with pytest.raises(ValueError):
        Host("u", "s", "c", roots={"data": "relative"})
    roots = {"data": tmp_path}
    host = Host("u", "s", "c", roots=roots)
    roots["timbre-packs"] = tmp_path
    assert "timbre-packs" not in host.roots


def test_strictly_newer_message_supersedes_user_correction(db):
    first = db.record_message("x", "user", "我叫小明", request_id="m1")
    db.close_session("x", first)
    row, = db.list_facts()
    obj = row["object_id"]
    db.correct_fact(obj, "李小明", request_id="fix", previous_event_id=row["event_id"])
    newer = db.record_message("x", "user", "我叫王小明", request_id="m2")
    db.close_session("x", newer)
    assert db.get_fact(obj)["value"] == "王小明"
    assert db.get_fact(obj)["origin"] == "boundary"


def test_delayed_close_cannot_undo_user_correction(db):
    old = db.record_message("old", "user", "我叫小明", request_id="o1")
    newer = db.record_message("new", "user", "我叫王小明", request_id="n1")
    db.close_session("new", newer)
    obj = db.list_facts()[0]["object_id"]
    db.correct_fact(obj, "李小明", request_id="fix",
                    previous_event_id=db.get_fact(obj)["event_id"])
    db.close_session("old", old)
    assert db.get_fact(obj)["value"] == "李小明"


def test_timeline_term_index_keeps_literal_search_and_rebuilds(db):
    first = db.record_message("c", "user", "青瓷书签放在石榴柜ABC", request_id="m1")
    db.record_message("c", "user", "青瓷摆件在二楼", request_id="m2")
    assert [row["event_id"] for row in db.search_timeline("书签")] == [first]
    assert [row["event_id"] for row in db.search_timeline("青瓷书签")] == [first]
    assert db.search_timeline("青瓷书签ABC") == []
    assert [row["event_id"] for row in db.search_timeline("abc")] == [first]
    count = db.rebuild()
    assert count == 2
    assert [row["event_id"] for row in db.search_timeline("书签")] == [first]


def test_legacy_message_import_preserves_time_and_closes_latest(tmp_path):
    with EventStore(tmp_path / "events.db") as store:
        store.append_message(
            "old-chat", {"role": "user", "text": "我住在杭州市",
                         "created_at": START.isoformat()},
            source="migration", external_key="legacy:m1",
        )
        db = Memory(store, HOST, clock=lambda: START + timedelta(hours=1))
        assert db.import_legacy_messages() == 1
        assert db.import_legacy_messages() == 0
        row, = db.search_timeline("杭州市", as_of=START + timedelta(hours=1))
        assert row["at"] == START.isoformat(timespec="seconds")
        db.close_latest("old-chat")
        assert db.search_facts("杭州市", as_of=START + timedelta(hours=1))[0]["value"] == "杭州市"
