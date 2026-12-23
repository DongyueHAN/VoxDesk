"""MEM-17 S1：宿主绑定授权 Recall 入口。逐片红绿，第一片 off 零查询。"""
from datetime import datetime, timedelta

from events import EventStore
from events import TZ
from g1 import Host, Memory

from recall_gateway import RecallGateway


class Untouchable:
    """任何属性访问都算查询动作；off 模式不允许发生。"""

    def __getattr__(self, name):
        raise AssertionError(f"off 模式触碰了库: {name}")


def test_off_returns_empty_without_touching_the_store():
    gateway = RecallGateway(Untouchable(), mode="off")
    result = gateway.query("我上次说过要交什么？", request_id="req-1")
    assert result["hits"] == []
    assert result["truncated"] is False


def test_query_returns_only_the_bound_principals_facts():
    with EventStore(":memory:") as store:
        mine = Memory(store, Host("u1", "work", "a"))
        other = Memory(store, Host("u2", "work", "a"))
        other.record_fact("profile", "我", "姓名", "乙", request_id="other-1")
        mine.record_fact("profile", "我", "姓名", "甲", request_id="mine-1")
        gateway = RecallGateway(mine, mode="tool")
        result = gateway.query("姓名", request_id="r1")
        assert [hit["value"] for hit in result["hits"]] == ["甲"]


def test_query_never_crosses_scope_or_character():
    with EventStore(":memory:") as store:
        mine = Memory(store, Host("u", "work", "a"))
        for key in (("u", "home", "a"), ("u", "work", "b")):
            other = Memory(store, Host(*key))
            other.record_fact("entity", "猫", "名字", "汤圆", request_id=str(key))
        mine.record_fact("entity", "猫", "名字", "毛球", request_id="m")
        gateway = RecallGateway(mine, mode="tool")
        result = gateway.query("猫", request_id="r1")
        assert [hit["value"] for hit in result["hits"]] == ["毛球"]


def test_legacy_messages_without_attribution_are_invisible():
    with EventStore(":memory:") as store:
        db = Memory(store, Host("u", "work", "a"))
        db.store.append_message("legacy", dict(role="user", text="我住在杭州市"))
        gateway = RecallGateway(db, mode="tool")
        assert gateway.query("杭州市", request_id="r1")["hits"] == []


def test_host_fixed_as_of_hides_facts_recorded_later():
    start = datetime(2026, 12, 20, tzinfo=TZ)
    with EventStore(":memory:") as store:
        host = Host("u", "work", "a")
        writer = Memory(store, host, clock=lambda: start)
        writer.record_fact("profile", "我", "居住地", "上海市", request_id="1")
        later = Memory(store, host, clock=lambda: start + timedelta(days=2))
        later.record_fact("entity", "猫", "名字", "汤圆", request_id="2")
        gateway = RecallGateway(writer, mode="tool", as_of=start)
        assert gateway.query("汤圆", request_id="r1")["hits"] == []
        result = gateway.query("上海市", request_id="r2")
        assert [hit["value"] for hit in result["hits"]] == ["上海市"]


def test_model_can_only_narrow_the_host_window():
    base = datetime(2026, 12, 20, tzinfo=TZ)
    with EventStore(":memory:") as store:
        host = Host("u", "work", "a")
        Memory(store, host, clock=lambda: base).record_fact(
            "profile", "我", "居住地", "上海市", request_id="1")
        Memory(store, host, clock=lambda: base + timedelta(days=2)).record_fact(
            "entity", "猫", "名字", "汤圆", request_id="2")
        writer = Memory(store, host, clock=lambda: base + timedelta(days=5))
        writer.record_fact("entity", "猫", "昵称", "雪球", request_id="3")
        gateway = RecallGateway(writer, mode="tool",
                                as_of=base + timedelta(days=3), since="2026-12-21")
        widened = gateway.query("猫", request_id="r1",
                                since="2026-12-01", until="2026-12-30")
        assert [hit["value"] for hit in widened["hits"]] == ["汤圆"]
        assert (widened["since"], widened["until"]) == ("2026-12-21", "2026-12-23")
        assert gateway.query("上海市", request_id="r2", since="2026-12-01")["hits"] == []
        narrowed = gateway.query("猫", request_id="r3",
                                 since="2026-12-22", until="2026-12-22")
        assert [hit["value"] for hit in narrowed["hits"]] == ["汤圆"]
