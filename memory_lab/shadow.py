"""P0-2 影子对照：现行词法路径 vs G1 授权入口（MEM-17）。

只读比较，候选结果不送入模型；报告只含脱敏标识、数量、状态、版本与耗时。
实验侧可 import 生产模块；生产代码不得依赖本库（spec 生产 Recall 接入方案 3）。
"""
import time

from recall import format_hits, recall


def compare_one(query, *, legacy_store, gateway, request_id):
    """同一查询分别走旧词法路径与授权入口，返回逐路计数与预算核验。"""
    started = time.perf_counter()
    legacy_result = recall(query, store=legacy_store)
    legacy_text = format_hits(legacy_result)
    legacy_ms = round((time.perf_counter() - started) * 1000, 3)
    started = time.perf_counter()
    result = gateway.query(query, request_id=request_id)
    text = gateway.deliver(result)
    gateway_ms = round((time.perf_counter() - started) * 1000, 3)
    return {
        "request_id": request_id,
        "legacy": {"hits": len(legacy_result["hits"]), "chars": len(legacy_text),
                   "truncated": legacy_result["truncated"], "duration_ms": legacy_ms},
        "gateway": {"hits": len(result["hits"]), "chars": len(text),
                    "facts": len(result["facts"]),
                    "status": result["status"],
                    "version": max([hit["event_id"] for hit in result["hits"]]
                                   + [fact["event_id"] for fact in result["facts"]],
                                   default=None),
                    "duration_ms": gateway_ms},
        "budget_ok": len(text) <= gateway.budget,
        "model_calls": 0,
    }
