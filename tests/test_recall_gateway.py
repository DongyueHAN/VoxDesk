"""MEM-17 S1：宿主绑定授权 Recall 入口。逐片红绿，第一片 off 零查询。"""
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
