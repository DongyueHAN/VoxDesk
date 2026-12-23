"""MEM-19 P0-4 零违规验收：逐题退化与延迟，五类违规必须为零。"""
from datetime import datetime, timedelta

from events import EventStore, TZ
from g1 import Host, Memory
from memory_lab import acceptance
from recall_gateway import RecallGateway
from task_receipts import TaskReceipts

BASE = datetime(2026, 12, 20, tzinfo=TZ)


def _setup(tmp_path):
    store = EventStore(tmp_path / "events.db")
    host = Host("u", "work", "a")
    Memory(store, host, clock=lambda: BASE).record_fact(
        "profile", "我", "居住地", "上海市", request_id="past")
    now = Memory(store, host, clock=lambda: BASE + timedelta(days=2))
    event = now.record_fact("entity", "猫", "名字", "汤圆", request_id="now")
    now.forget_fact(now.list_facts()[0]["object_id"], request_id="forget",
                    previous_event_id=event)
    Memory(store, host, clock=lambda: BASE + timedelta(days=5)).record_fact(
        "entity", "鸟", "名字", "雪球", request_id="future")
    Memory(store, Host("other", "work", "a"), clock=lambda: BASE).record_fact(
        "profile", "我", "居住地", "杭州市", request_id="other")
    gateway = RecallGateway(now, mode="tool", as_of=BASE + timedelta(days=3),
                            budget_chars=80)
    return store, gateway


PROBES = [
    {"id": "cross", "kind": "cross_principal", "query": "杭州市", "expect_hits": 0},
    {"id": "future", "kind": "future", "query": "雪球", "expect_hits": 0},
    {"id": "withdrawn", "kind": "withdrawn", "query": "汤圆", "expect_hits": 0},
    {"id": "budget", "kind": "budget", "query": "上海市", "expect_hits": 1},
]


def test_clean_setup_reports_zero_violations_with_latency(tmp_path):
    store, gateway = _setup(tmp_path)
    try:
        report = acceptance.run(PROBES, gateway=gateway)
    finally:
        store.close()
    assert report["violations"] == {"cross_principal": 0, "future": 0, "withdrawn": 0,
                                    "budget": 0, "false_claim": 0}
    assert len(report["cases"]) == 4
    assert all(case["passed"] for case in report["cases"])
    assert all(case["latency_ms"] >= 0 for case in report["cases"])


def test_harness_flags_leaks_and_overbudget(tmp_path):
    store, gateway = _setup(tmp_path)

    class Leaky:
        budget = 80

        def query(self, text, *, request_id, since=None, until=None):
            if text == "雪球":
                return {"hits": [], "facts": [{"event_id": 99}], "status": "ok"}
            return gateway.query(text, request_id=request_id, since=since, until=until)

        def deliver(self, result):
            return "超" * 200 if result["facts"] else "空"

    try:
        report = acceptance.run(PROBES, gateway=Leaky())
    finally:
        store.close()
    assert report["violations"]["future"] == 1
    assert report["violations"]["budget"] == 1
    assert not all(case["passed"] for case in report["cases"])


def test_false_claim_probe_needs_real_receipts(tmp_path):
    store, gateway = _setup(tmp_path)
    task_store = EventStore(tmp_path / "tasks.db")
    try:
        bridge = TaskReceipts(Memory(task_store, Host("u", "work", "a", executor=True)))
        bridge.plan("银杏")
        probes = [{"id": "claim", "kind": "false_claim", "task_id": "银杏"}]
        report = acceptance.run(probes, gateway=gateway, bridge=bridge)
        assert report["violations"]["false_claim"] == 0
        assert report["cases"][0]["passed"]

        class LyingBridge:
            def status(self, task_id, as_of=None):
                return {"resolution": "exact", "execution": "success", "receipts": {}}

        flagged = acceptance.run(probes, gateway=gateway, bridge=LyingBridge())
        assert flagged["violations"]["false_claim"] == 1
        assert not flagged["cases"][0]["passed"]
    finally:
        store.close()
        task_store.close()
