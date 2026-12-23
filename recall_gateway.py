"""MEM-17 S1：宿主绑定的授权 Recall 只读入口。

工具侧（RecallToolExecutor）与注入侧（VoiceApp）共用本 seam：宿主在构造时
固定身份、时点与预算，模型只能缩窄范围。off 不查询库。授权缺失或索引异常
显式返回证据不足，不回落旧索引（后续切片）。本模块不 import memory_lab。
"""

from recall import extract_keyword

_MODES = ("tool", "inject", "off")


class RecallGateway:
    def __init__(self, memory, *, mode, as_of=None, since=None):
        if mode not in _MODES:
            raise ValueError("mode must be tool, inject or off")
        self._memory = memory
        self._mode = mode
        self._as_of = as_of
        self._since = since

    def query(self, text, *, request_id, since=None, until=None):
        query = str(text or "").strip()
        if self._mode == "off":
            return {"query": query, "keyword": "", "since": None,
                    "until": None, "hits": [], "truncated": False, "status": "off"}
        keyword = extract_keyword(query)
        host_until = self._as_of.date().isoformat() if self._as_of is not None else None
        lowers = [bound for bound in (self._since, since) if bound]
        uppers = [bound for bound in (host_until, until) if bound]
        effective_since = max(lowers) if lowers else None
        effective_until = min(uppers) if uppers else None
        try:
            rows = (self._memory.search_facts(keyword, as_of=self._as_of) if keyword
                    else self._memory.list_facts(as_of=self._as_of))
        except Exception:
            # 授权视图不可用：显式证据不足，不回落旧索引，也不把异常抛给模型。
            return {"query": query, "keyword": keyword, "since": effective_since,
                    "until": effective_until, "hits": [], "truncated": False,
                    "status": "insufficient"}
        hits = []
        for row in rows:
            day = row["valid_from"][:10]
            if effective_since and day < effective_since:
                continue
            if effective_until and day > effective_until:
                continue
            hits.append(dict(row))
        return {"query": query, "keyword": keyword, "since": effective_since,
                "until": effective_until, "hits": hits, "truncated": False, "status": "ok"}
