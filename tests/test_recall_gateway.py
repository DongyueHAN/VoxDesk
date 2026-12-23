"""MEM-17 S1：宿主绑定授权 Recall 入口。逐片红绿，第一片 off 零查询。"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import json
import sqlite3
import threading

import pytest

from events import EventStore
from events import TZ
from g1 import Host, Memory
from recall import RecallToolExecutor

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
        assert [fact["value"] for fact in result["facts"]] == ["甲"]


def test_query_never_crosses_scope_or_character():
    with EventStore(":memory:") as store:
        mine = Memory(store, Host("u", "work", "a"))
        for key in (("u", "home", "a"), ("u", "work", "b")):
            other = Memory(store, Host(*key))
            other.record_fact("entity", "猫", "名字", "汤圆", request_id=str(key))
        mine.record_fact("entity", "猫", "名字", "毛球", request_id="m")
        gateway = RecallGateway(mine, mode="tool")
        result = gateway.query("猫", request_id="r1")
        assert [fact["value"] for fact in result["facts"]] == ["毛球"]


def test_legacy_messages_without_attribution_are_invisible():
    with EventStore(":memory:") as store:
        db = Memory(store, Host("u", "work", "a"))
        db.store.append_message("legacy", dict(role="user", text="我住在杭州市"))
        gateway = RecallGateway(db, mode="tool")
        assert gateway.query("杭州市", request_id="r1")["hits"] == []
        assert gateway.query("杭州市", request_id="r1")["facts"] == []


def test_host_fixed_as_of_hides_facts_recorded_later():
    start = datetime(2026, 12, 20, tzinfo=TZ)
    with EventStore(":memory:") as store:
        host = Host("u", "work", "a")
        writer = Memory(store, host, clock=lambda: start)
        writer.record_fact("profile", "我", "居住地", "上海市", request_id="1")
        later = Memory(store, host, clock=lambda: start + timedelta(days=2))
        later.record_fact("entity", "猫", "名字", "汤圆", request_id="2")
        gateway = RecallGateway(writer, mode="tool", as_of=start)
        assert gateway.query("汤圆", request_id="r1")["facts"] == []
        result = gateway.query("上海市", request_id="r2")
        assert [fact["value"] for fact in result["facts"]] == ["上海市"]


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
        assert [fact["value"] for fact in widened["facts"]] == ["汤圆"]
        assert (widened["since"], widened["until"]) == ("2026-12-21", "2026-12-23")
        assert gateway.query("上海市", request_id="r2", since="2026-12-01")["facts"] == []
        narrowed = gateway.query("猫", request_id="r3",
                                 since="2026-12-22", until="2026-12-22")
        assert [fact["value"] for fact in narrowed["facts"]] == ["汤圆"]


def test_withdrawn_fact_is_invisible_even_at_historical_as_of():
    start = datetime(2026, 12, 20, tzinfo=TZ)
    with EventStore(":memory:") as store:
        db = Memory(store, Host("u", "work", "a"), clock=lambda: start)
        event = db.record_fact("entity", "猫", "名字", "汤圆", request_id="1")
        obj = db.list_facts()[0]["object_id"]
        db.forget_fact(obj, request_id="f", previous_event_id=event)
        gateway = RecallGateway(db, mode="tool")
        assert gateway.query("汤圆", request_id="r1")["facts"] == []
        assert gateway.query("猫", request_id="r2")["facts"] == []
        past = RecallGateway(db, mode="tool", as_of=start)
        assert past.query("汤圆", request_id="r3")["facts"] == []


def test_expired_fact_disappears_after_valid_to():
    start = datetime(2026, 12, 20, tzinfo=TZ)
    expiry = start + timedelta(days=2)
    with EventStore(":memory:") as store:
        db = Memory(store, Host("u", "work", "a"), clock=lambda: start)
        db.record_fact("entity", "猫", "名字", "汤圆", request_id="1", valid_to=expiry)
        before = RecallGateway(db, mode="tool", as_of=start + timedelta(days=1))
        assert [fact["value"] for fact in before.query("汤圆", request_id="r1")["facts"]] == ["汤圆"]
        after = RecallGateway(db, mode="tool", as_of=expiry)
        assert after.query("汤圆", request_id="r2")["facts"] == []


def test_correction_replaces_value_and_old_value_is_not_returned():
    with EventStore(":memory:") as store:
        db = Memory(store, Host("u", "work", "a"))
        event = db.record_fact("profile", "我", "姓名", "甲", request_id="1")
        obj = db.list_facts()[0]["object_id"]
        db.correct_fact(obj, "乙", request_id="2", previous_event_id=event)
        gateway = RecallGateway(db, mode="tool")
        assert [fact["value"] for fact in gateway.query("姓名", request_id="r1")["facts"]] == ["乙"]
        assert gateway.query("甲", request_id="r2")["facts"] == []


def test_concurrent_reads_never_see_partial_state(tmp_path):
    path = tmp_path / "events.db"
    host = Host("u", "work", "a")
    with EventStore(path) as store:
        db = Memory(store, host)
        event = db.record_fact("profile", "我", "姓名", "甲", request_id="1")
        obj = db.list_facts()[0]["object_id"]
    stop = threading.Event()
    problems = []

    def reader():
        with EventStore(path) as store:
            gateway = RecallGateway(Memory(store, host), mode="tool")
            while not stop.is_set():
                try:
                    facts = gateway.query("姓名", request_id="r")["facts"]
                    if [fact["value"] for fact in facts] not in (["甲"], ["乙"]):
                        problems.append(facts)
                except Exception as exc:
                    problems.append(exc)

    def writer():
        with EventStore(path) as store:
            db = Memory(store, host)
            previous = event
            for i in range(20):
                value = "乙" if i % 2 else "甲"
                previous = db.correct_fact(obj, value, request_id=f"c{i}",
                                           previous_event_id=previous)
                db.rebuild()

    with ThreadPoolExecutor(2) as pool:
        reading = pool.submit(reader)
        pool.submit(writer).result()
        stop.set()
        reading.result()
    assert problems == []


class BrokenView:
    """索引异常的授权视图；同时暴露旧库接口，调用即算回落。"""

    def __init__(self):
        self.legacy_calls = []

    def search_facts(self, *args, **kwargs):
        raise sqlite3.DatabaseError("knowledge index broken")

    def list_facts(self, *args, **kwargs):
        raise sqlite3.DatabaseError("knowledge index broken")

    def search_timeline(self, *args, **kwargs):
        raise sqlite3.DatabaseError("knowledge index broken")

    def search_messages(self, *args, **kwargs):
        self.legacy_calls.append((args, kwargs))
        return [{"id": 1, "conversation_id": "legacy", "role": "user",
                 "text": "旧库内容", "event_date": "2026-12-01",
                 "occurred_at": "2026-12-01T00:00:00+08:00"}]


def test_index_failure_is_insufficient_and_never_falls_back_to_legacy():
    view = BrokenView()
    gateway = RecallGateway(view, mode="tool")
    result = gateway.query("姓名", request_id="r1")
    assert result["status"] == "insufficient"
    assert result["hits"] == []
    assert result["facts"] == []
    assert view.legacy_calls == []


def test_unknown_mode_is_rejected_at_construction():
    with pytest.raises(ValueError):
        RecallGateway(Untouchable(), mode="bogus")


def test_delivery_stays_within_host_budget():
    with EventStore(":memory:") as store:
        db = Memory(store, Host("u", "work", "a"))
        db.record_fact("profile", "我", "简介", "长" * 150, request_id="1")
        tight = RecallGateway(db, mode="tool", budget_chars=80)
        text = tight.deliver(tight.query("简介", request_id="r1"))
        assert len(text) <= 80
        generous = RecallGateway(db, mode="tool", budget_chars=2000)
        full = generous.deliver(generous.query("简介", request_id="r2"))
        assert "长" * 150 in full


class _Inner:
    schemas = []

    def execute(self, name, arguments):
        return "inner", []


def test_tool_executor_delivers_gateway_result_without_touching_legacy_store():
    with EventStore(":memory:") as store:
        db = Memory(store, Host("u1", "work", "a"))
        db.record_fact("profile", "我", "姓名", "甲", request_id="1")
        gateway = RecallGateway(db, mode="tool")
        executor = RecallToolExecutor(_Inner(), Untouchable(), gateway=gateway)
        content, extra = executor.execute("recall", {"query": "姓名"})
        assert "甲" in content
        assert extra == []


class _CapturingLLM:
    def __init__(self):
        self.calls = []

    def complete(self, messages, tools=None, max_rounds=3):
        from providers import Reply

        self.calls.append(messages)
        return Reply(text="答", model="fake")


def test_injection_uses_gateway_when_bound(tmp_path):
    import store as store_module
    import voice_app

    events = EventStore(tmp_path / "events.db")
    try:
        db = Memory(events, Host("u", "work", "a"))
        db.record_fact("profile", "我", "姓名", "甲", request_id="1")
        events.append_message("legacy", dict(role="user", text="我叫乙"))
        gateway = RecallGateway(db, mode="inject", budget_chars=800)
        llm = _CapturingLLM()
        app = voice_app.VoiceApp(llm_provider=llm, tools=_Inner(), event_store=events,
                                 recall_mode="inject", recall_gateway=gateway)
        app.store = store_module.ConversationStore(tmp_path / "chats", tmp_path / "archive")
        app.chat(text="我的姓名", web=True, speak=False)
        systems = [msg["content"] for msg in llm.calls[0] if msg["role"] == "system"]
        assert any("甲" in content for content in systems)
        assert not any("乙" in content for content in systems)
    finally:
        events.close()


def test_query_emits_masked_trace_record():
    records = []

    class Sink:
        def record(self, event):
            records.append(event)

    with EventStore(":memory:") as store:
        db = Memory(store, Host("u", "work", "a"))
        db.record_fact("profile", "我", "姓名", "甲", request_id="1")
        gateway = RecallGateway(db, mode="tool", trace=Sink())
        gateway.query("姓名", request_id="req-42")
    assert len(records) == 1
    rec = records[0]
    assert rec["request_id"] == "req-42"
    assert rec["facts"] == 1
    assert rec["hits"] == 0
    assert rec["status"] == "ok"
    assert rec["duration_ms"] >= 0
    serialized = json.dumps(rec, ensure_ascii=False)
    assert "甲" not in serialized
    assert "姓名" not in serialized


def test_delivery_emits_masked_trace_record():
    records = []

    class Sink:
        def record(self, event):
            records.append(event)

    with EventStore(":memory:") as store:
        db = Memory(store, Host("u", "work", "a"))
        db.record_fact("profile", "我", "姓名", "甲", request_id="1")
        gateway = RecallGateway(db, mode="tool", budget_chars=2000, trace=Sink())
        result = gateway.query("姓名", request_id="req-7")
        text = gateway.deliver(result)
    deliveries = [rec for rec in records if rec["stage"] == "delivery"]
    assert len(deliveries) == 1
    delivery = deliveries[0]
    assert delivery["request_id"] == "req-7"
    assert delivery["chars"] == len(text)
    assert delivery["budget"] == 2000
    assert delivery["delivered"] == 1
    assert "甲" not in json.dumps(delivery, ensure_ascii=False)


def test_one_chat_links_injection_and_tool_trace(tmp_path):
    import store as store_module
    import voice_app
    from providers import Reply

    records = []

    class Sink:
        def record(self, event):
            records.append(event)

    class ToolLLM:
        def complete(self, messages, tools=None, max_rounds=3):
            tools.execute("recall", {"query": "姓名"})
            return Reply(text="答", model="fake")

    events = EventStore(tmp_path / "events.db")
    try:
        db = Memory(events, Host("u", "work", "a"))
        db.record_fact("profile", "我", "姓名", "甲", request_id="1")
        inject_gateway = RecallGateway(db, mode="inject", budget_chars=800, trace=Sink())
        tool_gateway = RecallGateway(db, mode="tool", budget_chars=2000, trace=Sink())
        executor = RecallToolExecutor(_Inner(), events, gateway=tool_gateway)
        app = voice_app.VoiceApp(llm_provider=ToolLLM(), tools=executor, event_store=events,
                                 recall_mode="inject", recall_gateway=inject_gateway)
        app.store = store_module.ConversationStore(tmp_path / "chats", tmp_path / "archive")
        app.chat(text="我的姓名", web=True, speak=False)
    finally:
        events.close()
    queries = [rec for rec in records if rec["stage"] == "query"]
    assert len(queries) == 2
    ids = {rec["request_id"] for rec in queries}
    assert len(ids) == 1
    assert next(iter(ids))


def test_query_returns_authorized_timeline_messages():
    with EventStore(":memory:") as store:
        db = Memory(store, Host("u", "work", "a"))
        db.record_message("c1", "user", "青瓷书签刻的是落霞。", request_id="m1")
        db.record_message("c1", "assistant", "好的。", request_id="m2")
        other = Memory(store, Host("other", "work", "a"))
        other.record_message("c2", "user", "青瓷书签刻的是孤鹜。", request_id="m3")
        gateway = RecallGateway(db, mode="tool")
        result = gateway.query("青瓷书签", request_id="r1")
        assert [hit["text"] for hit in result["hits"]] == ["青瓷书签刻的是落霞。"]
        assert result["hits"][0]["conversation_id"] == "c1"
        assert result["hits"][0]["role"] == "user"
        assert result["hits"][0]["event_date"]
        assert result["facts"] == []


def test_inject_delivery_keeps_marker_and_empty_inserts_nothing():
    with EventStore(":memory:") as store:
        db = Memory(store, Host("u", "work", "a"))
        db.record_fact("profile", "我", "姓名", "甲", request_id="1")
        gateway = RecallGateway(db, mode="inject", budget_chars=800)
        text = gateway.deliver(gateway.query("姓名", request_id="r1"))
        assert "【相关回忆】" in text
        empty = gateway.deliver(gateway.query("毫无关联的词", request_id="r2"))
        assert empty == ""
        tool = RecallGateway(db, mode="tool", budget_chars=800)
        assert "没有找到相关记录" in tool.deliver(tool.query("毫无关联的词", request_id="r3"))


def test_jsonl_trace_sink_appends_masked_records(tmp_path):
    from recall_gateway import JsonlTraceSink

    path = tmp_path / "recall-trace.jsonl"
    with EventStore(":memory:") as store:
        db = Memory(store, Host("u", "work", "a"))
        db.record_fact("profile", "我", "姓名", "甲", request_id="1")
        gateway = RecallGateway(db, mode="tool", trace=JsonlTraceSink(path))
        result = gateway.query("姓名", request_id="req-9")
        gateway.deliver(result)
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    records = [json.loads(line) for line in lines]
    assert [rec["stage"] for rec in records] == ["query", "delivery"]
    assert {rec["request_id"] for rec in records} == {"req-9"}
    assert "甲" not in path.read_text(encoding="utf-8")
