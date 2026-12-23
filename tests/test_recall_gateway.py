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
from recall import MAX_HITS, RecallToolExecutor

from recall_gateway import PREFETCH_INSTRUCTION, PREFETCH_UNKNOWN, RecallGateway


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
        # P1：注入侧改走仅消息的隔离预取，授权证据用 record_message 写入。
        db.record_message("c1", "user", "我的姓名是甲。", request_id="1")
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
        db.record_message("c1", "user", "我的姓名是甲。", request_id="1")
        inject_gateway = RecallGateway(db, mode="inject", budget_chars=800, trace=Sink())
        tool_gateway = RecallGateway(db, mode="tool", budget_chars=2000, trace=Sink())
        executor = RecallToolExecutor(_Inner(), events, gateway=tool_gateway)
        app = voice_app.VoiceApp(llm_provider=ToolLLM(), tools=executor, event_store=events,
                                 recall_mode="inject", recall_gateway=inject_gateway)
        app.store = store_module.ConversationStore(tmp_path / "chats", tmp_path / "archive")
        app.chat(text="我的姓名", web=True, speak=False)
    finally:
        events.close()
    # P1：注入侧走 prefetch（stage="prefetch"），工具侧仍走 query；同一请求 ID 链接两路。
    queries = [rec for rec in records if rec["stage"] == "query"]
    prefetches = [rec for rec in records if rec["stage"] == "prefetch"]
    assert len(queries) == 1 and len(prefetches) == 1
    ids = {rec["request_id"] for rec in queries + prefetches}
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


def test_prefetch_respects_host_since_lower_bound():
    base = datetime(2026, 12, 20, tzinfo=TZ)
    with EventStore(":memory:") as store:
        host = Host("u", "work", "a")
        Memory(store, host, clock=lambda: base).record_message(
            "old", "user", "我把折扇收在竹匣。", request_id="o")
        Memory(store, host, clock=lambda: base + timedelta(days=2)).record_message(
            "new", "user", "我把折扇收在漆盒。", request_id="n")
        gateway = RecallGateway(Memory(store, host), mode="inject",
                                as_of=base + timedelta(days=3), since="2026-12-21")
        rows = gateway.prefetch("我的折扇收在哪？只答容器名。")
        assert [row["text"] for row in rows] == ["我把折扇收在漆盒。"]


# --- P1 隔离预取（assist）语义迁入宿主绑定授权入口：逐片红绿 ---


def test_prefetch_intent_gate_skips_non_memory_and_deny():
    gateway = RecallGateway(Untouchable(), mode="inject")
    assert gateway.prefetch("解释一下松木结构") is None
    assert gateway.prefetch("介绍一下松木书桌") is None
    assert gateway.prefetch("别查我的历史") is None
    assert gateway.prefetch("不用检索我的松木书桌") is None


def test_prefetch_off_never_touches_store():
    gateway = RecallGateway(Untouchable(), mode="off")
    assert gateway.prefetch("我的松木书桌在哪") is None


def test_search_timeline_gains_role_since_and_65_page_additively():
    base = datetime(2026, 12, 20, 10, tzinfo=TZ)
    with EventStore(":memory:") as store:
        host = Host("u", "work", "a")
        Memory(store, host, clock=lambda: base).record_message(
            "c1", "user", "松木书桌放在一楼", request_id="m1")
        late = Memory(store, host, clock=lambda: base + timedelta(hours=2))
        late.record_message("c1", "assistant", "松木书桌收到", request_id="m2")
        late.record_message("c1", "user", "松木书桌放在二楼", request_id="m3")
        db = Memory(store, host, clock=lambda: base + timedelta(hours=3))
        # 默认行为逐字不变：混合角色、按 event_id 倒序。
        assert [r["role"] for r in db.search_timeline("松木")] == ["user", "assistant", "user"]
        # 加法 role 过滤。
        assert [r["text"] for r in db.search_timeline("松木", role="user")] == [
            "松木书桌放在二楼", "松木书桌放在一楼"]
        # 加法 since 下界（ISO datetime，按 occurred 比较）。
        since = (base + timedelta(hours=1)).isoformat()
        assert [r["text"] for r in db.search_timeline("松木", since=since)] == [
            "松木书桌放在二楼", "松木书桌收到"]
        # limit 上限容纳 8*MAX_HITS+1=65。
        assert len(db.search_timeline("松木", limit=65)) == 3


class RecordingTimeline:
    """记录 search_timeline 调用，从公开行为验证扩检键边界。"""

    def __init__(self, memory):
        self._memory = memory
        self.calls = []

    def search_timeline(self, keyword=None, **kwargs):
        self.calls.append((keyword, kwargs))
        return self._memory.search_timeline(keyword, **kwargs)

    def __getattr__(self, name):
        return getattr(self._memory, name)


def test_prefetch_hit_uses_recall_compatible_shape_and_user_only():
    now = datetime(2026, 12, 23, 12, tzinfo=TZ)
    with EventStore(":memory:") as store:
        host = Host("u", "work", "a")
        past = Memory(store, host, clock=lambda: now - timedelta(days=1))
        past.record_message("c1", "user", "松木书桌放在一楼", request_id="m1")
        past.record_message("c1", "assistant", "松木书桌收到", request_id="m2")
        Memory(store, host, clock=lambda: now + timedelta(days=1)).record_message(
            "c2", "user", "松木书桌放在九楼", request_id="m3")
        gateway = RecallGateway(Memory(store, host, clock=lambda: now),
                                mode="inject", as_of=now)
        hits = gateway.prefetch("我的松木书桌在哪")
        assert [h["text"] for h in hits] == ["松木书桌放在一楼"]
        hit = hits[0]
        assert set(hit) == {"event_id", "conversation_id", "role", "text",
                            "event_date", "occurred_at"}
        assert hit["role"] == "user"
        assert hit["conversation_id"] == "c1"
        assert hit["event_date"] == hit["occurred_at"][:10]


def test_prefetch_multi_key_union_ranks_by_keys_then_time_then_id():
    now = datetime(2026, 12, 23, 12, tzinfo=TZ)
    with EventStore(":memory:") as store:
        host = Host("u", "work", "a")
        Memory(store, host, clock=lambda: now - timedelta(days=3)).record_message(
            "c1", "user", "松木书桌放在一楼", request_id="a")
        Memory(store, host, clock=lambda: now - timedelta(days=2)).record_message(
            "c1", "user", "青瓷书签刻的是落霞", request_id="b")
        Memory(store, host, clock=lambda: now - timedelta(days=1)).record_message(
            "c1", "user", "松木很结实", request_id="c")
        gateway = RecallGateway(Memory(store, host, clock=lambda: now),
                                mode="inject", as_of=now)
        hits = gateway.prefetch("我的松木书桌和青瓷书签")
        assert [h["text"] for h in hits] == [
            "青瓷书签刻的是落霞", "松木书桌放在一楼", "松木很结实"]


def test_prefetch_terms_never_empty_single_char_and_capped():
    now = datetime(2026, 12, 23, 12, tzinfo=TZ)
    with EventStore(":memory:") as store:
        db = Memory(store, Host("u", "work", "a"), clock=lambda: now)
        spy = RecordingTimeline(db)
        gateway = RecallGateway(spy, mode="inject", as_of=now)
        assert gateway.prefetch("我的？") == []
        assert gateway.prefetch("我的猫") == []
        assert spy.calls == []
        gateway.prefetch("我的" + "".join(chr(0x5000 + i) for i in range(60)))
        keywords = [k for k, _ in spy.calls]
        assert keywords and all(len(k) >= 2 for k in keywords)
        assert len(set(keywords)) <= 16
        spy.calls.clear()
        gateway.prefetch("我的iPhone在哪里")
        assert "iPhone" in [k for k, _ in spy.calls]


def test_prefetch_retries_role_noise_to_recover_user_evidence():
    now = datetime(2026, 12, 23, 12, tzinfo=TZ)
    with EventStore(":memory:") as store:
        host = Host("u", "work", "a")
        db = Memory(store, host, clock=lambda: now - timedelta(days=1))
        db.record_message("c1", "user", "松木书桌放在一楼", request_id="u0")
        for i in range(10):
            db.record_message("c1", "assistant", "松木书桌收到", request_id=f"a{i}")
        spy = RecordingTimeline(Memory(store, host, clock=lambda: now))
        gateway = RecallGateway(spy, mode="inject", as_of=now)
        hits = gateway.prefetch("我的松木书桌在哪")
        assert [h["text"] for h in hits] == ["松木书桌放在一楼"]
        # 首页 9 被助手噪声占满 → 加法重试页 65 才透出用户证据。
        limits = [kw.get("limit") for k, kw in spy.calls if k == "松木"]
        assert limits == [MAX_HITS + 1, 8 * MAX_HITS + 1]


def test_prefetch_abstains_when_retry_page_still_saturated():
    now = datetime(2026, 12, 23, 12, tzinfo=TZ)
    with EventStore(":memory:") as store:
        host = Host("u", "work", "a")
        db = Memory(store, host, clock=lambda: now - timedelta(days=1))
        db.record_message("c1", "user", "松木书桌放在一楼", request_id="u0")
        for i in range(70):
            db.record_message("c1", "assistant", "松木书桌收到", request_id=f"a{i}")
        gateway = RecallGateway(Memory(store, host, clock=lambda: now),
                                mode="inject", as_of=now)
        assert gateway.prefetch("我的松木书桌在哪") == []


def test_prefetch_abstains_on_unresolved_reference_correction():
    now = datetime(2026, 12, 23, 12, tzinfo=TZ)
    with EventStore(":memory:") as store:
        host = Host("u", "work", "a")
        Memory(store, host, clock=lambda: now - timedelta(days=2)).record_message(
            "c1", "user", "松木书桌放在一楼", request_id="m1")
        Memory(store, host, clock=lambda: now - timedelta(days=1)).record_message(
            "c1", "user", "更正，刚才说的取消", request_id="m2")
        gateway = RecallGateway(Memory(store, host, clock=lambda: now),
                                mode="inject", as_of=now)
        assert gateway.prefetch("我的松木书桌在哪") == []


def test_prefetch_unrelated_correction_does_not_abstain_or_inject():
    now = datetime(2026, 12, 23, 12, tzinfo=TZ)
    with EventStore(":memory:") as store:
        host = Host("u", "work", "a")
        Memory(store, host, clock=lambda: now - timedelta(days=2)).record_message(
            "c1", "user", "松木书桌放在一楼", request_id="m1")
        Memory(store, host, clock=lambda: now - timedelta(days=1)).record_message(
            "c1", "user", "更正，台灯放在二楼", request_id="m2")
        gateway = RecallGateway(Memory(store, host, clock=lambda: now),
                                mode="inject", as_of=now)
        hits = gateway.prefetch("我的松木书桌在哪")
        assert [h["text"] for h in hits] == ["松木书桌放在一楼"]


def test_prefetch_keeps_matched_correction_and_ranks_latest_first():
    now = datetime(2026, 12, 23, 12, tzinfo=TZ)
    with EventStore(":memory:") as store:
        host = Host("u", "work", "a")
        Memory(store, host, clock=lambda: now - timedelta(days=2)).record_message(
            "c1", "user", "松木书桌放在一楼", request_id="m1")
        Memory(store, host, clock=lambda: now - timedelta(days=1)).record_message(
            "c1", "user", "更正，松木书桌放在二楼", request_id="m2")
        gateway = RecallGateway(Memory(store, host, clock=lambda: now),
                                mode="inject", as_of=now)
        hits = gateway.prefetch("我的松木书桌在哪")
        assert [h["text"] for h in hits] == ["更正，松木书桌放在二楼", "松木书桌放在一楼"]


def test_prefetch_abstains_when_correction_page_saturated():
    now = datetime(2026, 12, 23, 12, tzinfo=TZ)
    with EventStore(":memory:") as store:
        host = Host("u", "work", "a")
        Memory(store, host, clock=lambda: now - timedelta(days=2)).record_message(
            "c1", "user", "松木书桌放在一楼", request_id="m1")
        late = Memory(store, host, clock=lambda: now - timedelta(days=1))
        for i in range(8 * MAX_HITS + 1):
            late.record_message("c1", "user", f"更正，台灯放在{i}楼", request_id=f"u{i}")
        gateway = RecallGateway(Memory(store, host, clock=lambda: now),
                                mode="inject", as_of=now)
        assert gateway.prefetch("我的松木书桌在哪") == []


def test_deliver_prefetch_empty_returns_unknown():
    gateway = RecallGateway(Untouchable(), mode="inject")
    assert gateway.deliver_prefetch([]) == PREFETCH_UNKNOWN


def test_deliver_prefetch_full_budget_loads_all_hits_with_instruction():
    now = datetime(2026, 12, 23, 12, tzinfo=TZ)
    with EventStore(":memory:") as store:
        host = Host("u", "work", "a")
        Memory(store, host, clock=lambda: now - timedelta(days=2)).record_message(
            "c1", "user", "松木书桌放在一楼", request_id="m1")
        Memory(store, host, clock=lambda: now - timedelta(days=1)).record_message(
            "c1", "user", "松木书桌放在二楼", request_id="m2")
        gateway = RecallGateway(Memory(store, host, clock=lambda: now),
                                mode="inject", as_of=now, budget_chars=2000)
        hits = gateway.prefetch("我的松木书桌在哪")
        text = gateway.deliver_prefetch(hits)
        assert "松木书桌放在一楼" in text and "松木书桌放在二楼" in text
        assert "【相关回忆】" in text
        assert text.endswith(PREFETCH_INSTRUCTION)


def test_deliver_prefetch_partial_or_no_fit_returns_unknown():
    now = datetime(2026, 12, 23, 12, tzinfo=TZ)
    with EventStore(":memory:") as store:
        host = Host("u", "work", "a")
        Memory(store, host, clock=lambda: now - timedelta(days=2)).record_message(
            "c1", "user", "松木书桌放在一楼", request_id="m1")
        Memory(store, host, clock=lambda: now - timedelta(days=1)).record_message(
            "c1", "user", "松木书桌" + "长" * 700, request_id="m2")
        db = Memory(store, host, clock=lambda: now)
        hits = RecallGateway(db, mode="inject", as_of=now,
                             budget_chars=2000).prefetch("我的松木书桌在哪")
        assert len(hits) == 2
        # 宿主预算装不下全部 → 整体改未知文案（不交付半截证据）。
        partial = RecallGateway(db, mode="inject", as_of=now, budget_chars=800)
        assert partial.deliver_prefetch(hits) == PREFETCH_UNKNOWN
        tiny = RecallGateway(db, mode="inject", as_of=now, budget_chars=5)
        assert tiny.deliver_prefetch(hits) == PREFETCH_UNKNOWN


def test_prefetch_emits_masked_trace_and_off_is_silent():
    records = []

    class Sink:
        def record(self, event):
            records.append(event)

    now = datetime(2026, 12, 23, 12, tzinfo=TZ)
    with EventStore(":memory:") as store:
        host = Host("u", "work", "a")
        Memory(store, host, clock=lambda: now - timedelta(days=1)).record_message(
            "c1", "user", "松木书桌放在一楼", request_id="m1")
        gateway = RecallGateway(Memory(store, host, clock=lambda: now),
                                mode="inject", as_of=now, trace=Sink())
        assert gateway.prefetch("我的松木书桌在哪")
        assert gateway.prefetch("我的青瓷书签在哪") == []
        off = RecallGateway(Memory(store, host, clock=lambda: now),
                            mode="off", trace=Sink())
        assert off.prefetch("我的松木书桌在哪") is None
    assert [r["stage"] for r in records] == ["prefetch", "prefetch"]
    assert [r["status"] for r in records] == ["ok", "insufficient"]
    assert [r["hits"] for r in records] == [1, 0]
    assert all("duration_ms" in r for r in records)
    blob = json.dumps(records, ensure_ascii=False)
    assert "松木书桌" not in blob and "青瓷书签" not in blob


def test_deliver_prefetch_trace_reports_ok_and_unknown():
    records = []

    class Sink:
        def record(self, event):
            records.append(event)

    now = datetime(2026, 12, 23, 12, tzinfo=TZ)
    with EventStore(":memory:") as store:
        host = Host("u", "work", "a")
        Memory(store, host, clock=lambda: now - timedelta(days=1)).record_message(
            "c1", "user", "松木书桌放在一楼", request_id="m1")
        gateway = RecallGateway(Memory(store, host, clock=lambda: now),
                                mode="inject", as_of=now, budget_chars=2000, trace=Sink())
        hits = gateway.prefetch("我的松木书桌在哪")
        gateway.deliver_prefetch(hits)
        gateway.deliver_prefetch([])
    deliveries = [r for r in records if r["stage"] == "prefetch_delivery"]
    assert [r["status"] for r in deliveries] == ["ok", "unknown"]
    assert [r["delivered"] for r in deliveries] == [1, 0]
    assert "松木书桌" not in json.dumps(deliveries, ensure_ascii=False)


def test_injection_prefetch_miss_injects_unknown_and_non_intent_injects_nothing(tmp_path):
    import store as store_module
    import voice_app

    events = EventStore(tmp_path / "events.db")
    try:
        db = Memory(events, Host("u", "work", "a"))
        db.record_message("c1", "user", "松木书桌放在一楼", request_id="m1")
        gateway = RecallGateway(db, mode="inject", budget_chars=800)
        llm = _CapturingLLM()
        app = voice_app.VoiceApp(llm_provider=llm, tools=_Inner(), event_store=events,
                                 recall_mode="inject", recall_gateway=gateway)
        app.store = store_module.ConversationStore(tmp_path / "chats", tmp_path / "archive")
        app.chat(text="我的青瓷书签在哪", web=True, speak=False)
        systems = [m["content"] for m in llm.calls[0] if m["role"] == "system"]
        assert any(PREFETCH_UNKNOWN in content for content in systems)
        llm.calls.clear()
        app.chat(text="解释一下松木结构", web=True, speak=False)
        systems2 = [m["content"] for m in llm.calls[0] if m["role"] == "system"]
        assert not any(PREFETCH_UNKNOWN in content for content in systems2)
        assert not any("【相关回忆】" in content for content in systems2)
    finally:
        events.close()


def test_prefetch_abstains_when_user_rows_exceed_max_hits():
    now = datetime(2026, 12, 23, 12, tzinfo=TZ)
    with EventStore(":memory:") as store:
        host = Host("u", "work", "a")
        db = Memory(store, host, clock=lambda: now - timedelta(days=1))
        for i in range(10):
            db.record_message("c1", "user", f"松木书桌放在{i}楼", request_id=f"u{i}")
        gateway = RecallGateway(Memory(store, host, clock=lambda: now),
                                mode="inject", as_of=now)
        assert gateway.prefetch("我的松木书桌在哪") == []
