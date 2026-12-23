"""Each axis lists its first (default) strategy and its direct prerequisites.
Alternatives are the design space, not a claim that all are implemented.
"""
from dataclasses import asdict
import json
from .contracts import Plan

# Codes are stable; order is a topological order. C3 always enforces persona
# and scope before search. C2 must resolve within an authorized namespace.
AXES = {
    "A1": ("采集", "", "dialogue user tools import documents multimodal"),
    "A2": ("写入", "A1", "all explicit rules frequency classifier llm confirm typed"),
    "A3": ("提炼", "A2", "raw pattern structured ner llm_fact llm_summary verified sourced extract"),
    "A4": ("分类", "A3", "pool coala domain entity labels clusters hierarchy"),
    "B1": ("存储", "A4", "memory jsonl markdown sqlite sqlite_vec vector graph multiple"),
    "B2": ("组织", "B1", "session timeline chunk tree facts graph links event summary_tree turn window structure"),
    "B3": ("索引", "B2", "scan btree fts ngram flat hnsw ivf adjacency mixed lsa lsa_mixed persistent"),
    "C4": ("关联", "B2", "none exact near entity cluster links periodic skill reflection"),
    "E2": ("角色", "", "shared fixed dynamic bound independent isolated split adaptive"),
    "C3": ("作用域", "B1 E2", "scoped user project persona task inherit split permissions"),
    "C1": ("生命周期", "C3", "permanent expiry typed decay frequency importance promote forget"),
    "C2": ("冲突", "C1 C4", "coexist latest overwrite priority versions bitemporal evidence ask rebuild"),
    "E1": ("技能加载", "E2", "none full index explicit model rules dense layered feedback"),
    "D1": ("检索触发", "E1", "always off tool skill rules hybrid oracle"),
    "D2": ("查询理解", "D1", "raw clean tokens aliases time reference local llm decompose oracle multi"),
    "D3": ("召回", "D2 B3 C2", "recent literal boolean bm25 tfidf dense sql graph links hybrid legacy lexical exact rrf weighted"),
    "D4": ("排序", "D3", "recent score time importance rrf weighted mmr cross llm cross_encoder"),
    "D5": ("上下文加载", "D4", "budget full recent top snippet adjacent layered expand adaptive investigate matched fair weighted window window_weighted passthrough dedup compress"),
}


PLUGIN_DEFAULTS = dict(
    A1="dialogue", A2="all", A3="raw", A4="pool",
    B1="memory", B2="session", B3="ngram",
    C1="expiry", C2="coexist", C3="scoped", C4="none",
    D1="always", D2="raw", D3="boolean", D4="score", D5="fair",
    E1="none", E2="shared",
)


def build():
    plans = {}
    defaults = {axis: choices.split()[0] for axis, (_, _, choices) in AXES.items()}

    def add(n, name, parent=None, status="ready", **changes):
        eid = f"EXP-{n:04d}"
        pid = f"EXP-{parent:04d}" if parent else None
        config = (plans[pid].strategies if pid else defaults) | changes
        if eid in plans or any(v not in AXES[k][2].split() for k, v in config.items()):
            raise ValueError(eid)
        plans[eid] = Plan(eid, name, pid, config, status)

    add(1, "最近会话")
    add(2, "生产 Recall 原问句直查", 1, B3="ngram", D2="clean", D3="legacy")
    add(3, "英文分词按时间", 1, B3="fts", D2="tokens", D3="boolean")
    add(4, "英文 BM25", 3, D4="score")
    add(5, "中文字符二元组 BM25", 4, B3="ngram")
    add(6, "中文相对时间过滤", 5, D2="time")
    add(7, "SQLite 持久化", 6, B1="sqlite")
    add(8, "只保存用户消息", 6, A1="user")
    add(9, "显式固定记录", 6, A2="explicit")
    add(10, "有效期", 6, C1="expiry")
    add(11, "按作用域保留最新状态", 10, C2="latest")
    add(12, "角色私有与共享", 11, E2="split", C3="split")
    add(13, "精确去重", 6, C4="exact")
    add(14, "原文片段", 6, D5="snippet")
    add(15, "分层摘录再展开", 6, D5="layered")
    add(16, "关闭长期记忆", 6, D1="off")
    add(17, "规则触发", 6, D1="rules")
    add(18, "宿主工具决策", 6, "external", D1="tool")
    add(19, "技能引导工具", 18, "external", D1="skill", E1="full")
    add(20, "规则与宿主混合", 18, "external", D1="hybrid")
    add(21, "按规则加载技能", 19, "external", E1="rules")
    add(22, "技能索引常驻", 19, "external", E1="index")
    add(23, "本地向量精确搜索", 1, "external", B3="flat", D3="dense", D4="score")
    add(24, "词法与向量 RRF", 6, "external", B3="mixed", D3="hybrid", D4="rrf")
    add(25, "结构化事实投影", 11, A3="structured", A4="entity", B2="facts")
    add(26, "关联图谱扩展", 25, B2="graph", B3="adjacency", D3="graph", C4="entity")
    add(27, "自动摘要与演化", 6, "external", A3="llm_summary", B2="summary_tree", C4="periodic")
    add(28, "多来源知识管理", 25, A1="documents", C2="evidence", C3="permissions")
    add(29, "可追溯摘要树", 27, "external", A3="sourced", D5="layered")
    add(30, "程序记忆演化", 27, "external", C4="skill", E1="model")
    add(31, "语料内 LSA", 23, B3="lsa")
    add(32, "中英文词法与 LSA 融合", 24, B3="lsa_mixed")
    add(33, "保留限定条件的原句提炼", 6, A3="extract")
    add(34, "一跳链接扩展", 6, C4="links")
    add(35, "英文 BM25 首段截取", 4, D5="snippet")
    add(36, "英文 BM25 分层预算", 4, D5="layered")
    add(37, "英文 BM25 命中轮次优先", 4, D5="matched")
    add(38, "英文 BM25 会话均分预算", 4, D5="fair")
    add(39, "英文 BM25 开头动态分额", 38, D5="weighted")
    add(40, "英文 BM25 命中窗口均分", 38, D5="window")
    add(41, "英文 BM25 命中窗口动态分额", 40, D5="window_weighted")
    # Freeze the ranges. New grids append new IDs, never reorder old cells.
    for offset, mode in enumerate(("fair", "weighted", "window", "window_weighted")):
        for base, content in ((42, "raw"), (46, "extract")):
            n = base + offset
            parent = 12 if content == "raw" else n - 4
            add(n, f"中文 {content} {mode}", parent, A3=content, D5=mode)
            for delta, trigger, skill in ((8, "tool", "none"), (16, "rules", "none"),
                                          (24, "hybrid", "none"), (32, "skill", "index")):
                status = "ready" if trigger == "rules" else "external"
                add(n + delta, f"中文 {content} {mode} {trigger}", n, status,
                    D1=trigger, E1=skill)
    add(82, "中文角色隔离关闭召回", 42, D1="off")
    add(83, "插件组装基线", **PLUGIN_DEFAULTS)
    add(84, "插件按时间重排", 83, D4="recent")
    add(85, "插件命中窗口", 83, D5="window")
    add(86, "插件提炼后摘要", 83, "external", A3="extract", B2="summary_tree")
    add(87, "候选与证据回查", 85, A1="documents")
    return dict(sorted(plans.items()))


PLANS = build()
# Only the frozen definitions may enter the legacy conditional engine.
LEGACY = {f"EXP-{n:04d}": PLANS[f"EXP-{n:04d}"].strategies.copy() for n in range(1, 83)}
SUITES = {
    "plugins": ("EXP-0083", "EXP-0084", "EXP-0085"),
    "en-grid": tuple(f"EXP-{i:04d}" for i in (37, 38, 39, 40, 41)),
    "zh-grid": tuple(f"EXP-{i:04d}" for i in range(42, 50)),
    "zh-host": tuple(f"EXP-{i:04d}" for i in range(42, 83)),
}

if __name__ == "__main__":
    print(json.dumps({"modules": AXES, "plans": [asdict(p) for p in PLANS.values()]},
                     ensure_ascii=False, indent=2))
