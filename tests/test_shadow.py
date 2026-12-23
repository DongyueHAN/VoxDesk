"""MEM-17/P0-2 影子对照：现行词法路径 vs G1 授权入口，只读比较，不送模型。"""
from events import EventStore
from g1 import Host, Memory
from memory_lab import shadow
from recall_gateway import RecallGateway


def test_shadow_compares_both_paths_without_model(tmp_path):
    legacy = EventStore(tmp_path / "legacy.db")
    g1store = EventStore(tmp_path / "g1.db")
    try:
        legacy.append_message("c", dict(role="user", text="我住在上海市"))
        db = Memory(g1store, Host("u", "work", "a"))
        db.record_fact("profile", "我", "居住地", "上海市", request_id="1")
        gateway = RecallGateway(db, mode="tool", budget_chars=2000)
        report = shadow.compare_one("上海市", legacy_store=legacy, gateway=gateway,
                                    request_id="p1")
    finally:
        legacy.close()
        g1store.close()
    assert report["request_id"] == "p1"
    assert report["legacy"]["hits"] == 1
    assert report["gateway"]["facts"] == 1
    assert report["gateway"]["hits"] == 0
    assert report["gateway"]["status"] == "ok"
    assert report["budget_ok"] is True
    assert report["model_calls"] == 0


def test_shadow_exposes_authorization_divergence(tmp_path):
    legacy = EventStore(tmp_path / "legacy.db")
    g1store = EventStore(tmp_path / "g1.db")
    try:
        legacy.append_message("c", dict(role="user", text="我住在上海市"))
        db = Memory(g1store, Host("other", "work", "a"))
        gateway = RecallGateway(db, mode="tool", budget_chars=2000)
        report = shadow.compare_one("上海市", legacy_store=legacy, gateway=gateway,
                                    request_id="p2")
    finally:
        legacy.close()
        g1store.close()
    assert report["legacy"]["hits"] == 1
    assert report["gateway"]["hits"] == 0
    assert report["gateway"]["facts"] == 0
    assert report["gateway"]["status"] == "ok"
    assert report["model_calls"] == 0
