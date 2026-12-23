"""MEM-17 S1：宿主绑定授权 Recall 入口。逐片红绿，第一片 off 零查询。"""
from events import EventStore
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
