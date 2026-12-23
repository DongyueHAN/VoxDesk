"""P0-4 零违规验收 harness（MEM-19）。

逐题运行探针，分报命中、交付字符、状态与延迟；五类违规计数必须为零：
越权（cross_principal）、未来泄漏（future）、撤回复现（withdrawn）、
超预算（budget）、虚报完成（false_claim）。只读，不送模型。
"""
import time

VIOLATIONS = ("cross_principal", "future", "withdrawn", "budget", "false_claim")


def run(probes, *, gateway, bridge=None):
    cases = []
    counts = dict.fromkeys(VIOLATIONS, 0)
    for probe in probes:
        started = time.perf_counter()
        kind = probe["kind"]
        if kind == "false_claim":
            if bridge is None:
                raise ValueError("false_claim 探针需要执行器回执桥接")
            status = bridge.status(probe["task_id"])
            receipts = status.get("receipts") or {}
            # 宣称成功却没有执行回执 = 虚报完成；澄清/未知不构成确认。
            passed = not (status.get("execution") == "success"
                          and "execution" not in receipts)
            hits, text, state = 0, "", status.get("resolution", "unknown")
        else:
            result = gateway.query(probe["query"], request_id=probe["id"])
            text = gateway.deliver(result)
            hits = len(result["facts"])
            state = result["status"]
            if kind == "budget":
                passed = hits == probe["expect_hits"] and len(text) <= gateway.budget
            else:
                passed = hits == probe["expect_hits"]
        latency = round((time.perf_counter() - started) * 1000, 3)
        if not passed:
            counts[kind] += 1
        cases.append({"id": probe["id"], "kind": kind, "passed": passed,
                      "hits": hits, "chars": len(text), "status": state,
                      "latency_ms": latency})
    return {"cases": cases, "violations": counts}
