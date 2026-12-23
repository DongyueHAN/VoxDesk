"""MEM-17 S1：宿主绑定的授权 Recall 只读入口。

工具侧（RecallToolExecutor）与注入侧（VoiceApp）共用本 seam：宿主在构造时
固定身份、时点与预算，模型只能缩窄范围。off 不查询库。授权缺失或索引异常
显式返回证据不足，不回落旧索引（后续切片）。本模块不 import memory_lab。
"""

from recall import extract_keyword


class RecallGateway:
    def __init__(self, memory, *, mode, as_of=None):
        self._memory = memory
        self._mode = mode
        self._as_of = as_of

    def query(self, text, *, request_id, since=None, until=None):
        query = str(text or "").strip()
        if self._mode == "off":
            return {"query": query, "keyword": "", "since": None,
                    "until": None, "hits": [], "truncated": False, "status": "off"}
        keyword = extract_keyword(query)
        rows = (self._memory.search_facts(keyword, as_of=self._as_of) if keyword
                else self._memory.list_facts(as_of=self._as_of))
        return {"query": query, "keyword": keyword, "since": None, "until": None,
                "hits": [dict(row) for row in rows], "truncated": False, "status": "ok"}
