"""MEM-17 S1：宿主绑定的授权 Recall 只读入口。

工具侧（RecallToolExecutor）与注入侧（VoiceApp）共用本 seam：宿主在构造时
固定身份、时点与预算，模型只能缩窄范围。off 不查询库。授权缺失或索引异常
显式返回证据不足，不回落旧索引（后续切片）。本模块不 import memory_lab。
"""


class RecallGateway:
    def __init__(self, memory, *, mode):
        self._memory = memory
        self._mode = mode

    def query(self, text, *, request_id, since=None, until=None):
        if self._mode == "off":
            return {"query": str(text or "").strip(), "keyword": "", "since": None,
                    "until": None, "hits": [], "truncated": False, "status": "off"}
        raise NotImplementedError("授权视图按切片逐片落地")
