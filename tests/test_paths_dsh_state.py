"""隔离 DSH 测试态：VOXDESK_DSH_TEST=1 时状态目录与密钥兜底都隔离。"""
import importlib

import paths


def test_dsh_test_state_is_isolated(monkeypatch):
    monkeypatch.setenv("VOXDESK_DSH_TEST", "1")
    reloaded = importlib.reload(paths)
    try:
        assert reloaded.DATA_DIR == reloaded.ROOT / ".scratch" / "dsh" / "data"
        assert reloaded.EVENTS_DB == reloaded.DATA_DIR / "events.db"
        assert reloaded.ENV_FILES == []
    finally:
        monkeypatch.delenv("VOXDESK_DSH_TEST")
        importlib.reload(paths)


def test_default_state_stays_in_repo(monkeypatch):
    monkeypatch.delenv("VOXDESK_DSH_TEST", raising=False)
    reloaded = importlib.reload(paths)
    assert reloaded.DATA_DIR == reloaded.ROOT / "data"
