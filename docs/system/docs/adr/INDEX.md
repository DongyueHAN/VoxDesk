# 统一 ADR 索引（两区）

| 字段 | 值 |
| --- | --- |
| 文档 | `docs/adr/INDEX.md` |
| 版本 | v1.0.3 |
| 状态 | 现行 |
| 更新 | 2026-12-07 15:52 +08:00 |
| 生效范围 | 登记规范区与实现区全部 ADR 的状态与取代链；只索引、不复述结论 |

> **位置**：组 C · 治理（决策索引，不随版本过期）

## 0. 为什么有这份索引

合仓后存在**两套独立的 ADR 编号**：规范区 `docs/system/docs/adr/ADR-0001…0011` 与实现区 `docs/impl/DECISIONS.md` 的 `ADR-0001…0011`。二者都叫 `ADR-000x`，但**不是同一份决策**（例如规范 `ADR-0011` = 单仓两区；实现 `ADR-0011` = 架构迭代走 A）。

本索引把两区 ADR 收进一张表，**不动任何 ID**（ID 永不复用、永不重排），靠"**区 + 编号**"消歧。结论以各 ADR 正文为准，这里只给一句 gist + 链接。

**引用规则**：写 `规范 ADR-0005` 或 `实现 ADR-0005`，不写裸 `ADR-0005`。两套编号**不合并**（合并需翻规范 `ADR-0011`，本轮已否决，见 `CHANGELOG` v2.3.0）。

**状态词汇两区不同**：规范区用 `提议 / 生效 / 已取代 / 已废弃`（`00-spec` §11.1）；实现区用 `Proposed / Accepted / Superseded by ADR-xxxx`（`DECISIONS.md` 约定）。

## 1. 规范区（`docs/system/docs/adr/`）

| 编号 | 标题 | 状态 | 一句结论 | 取代链 |
| --- | --- | --- | --- | --- |
| [ADR-0001](ADR-0001-cloud-model-access.md) | 云端模型接入 | 已取代 | cloud-first：推理走云端 | by ADR-0005（2026-10-26） |
| [ADR-0002](ADR-0002-tool-registry.md) | 工具注册表 | 生效 | 进程内 ToolSpec 注册表；MCP 仅经 adapter；read/write/danger 分级，danger 强制确认 | — |
| [ADR-0003](ADR-0003-scheduler.md) | 调度器 | 生效 | APScheduler + SQLite JobStore（同库） | — |
| [ADR-0004](ADR-0004-react-loop.md) | ReAct 循环 | 生效 | plan-then-execute + ReAct 纠正；≤8 步、30s/步、≤5min | — |
| [ADR-0005](ADR-0005-local-first.md) | 本地优先 | 生效 | 本地推理为默认；云仅可选网络工具；保留 LLM/ASR/TTSProvider 抽象 | 取代 ADR-0001 |
| [ADR-0006](ADR-0006-half-duplex.md) | 半双工 | 生效 | 单通道；Speaking 时麦克风 OFF；仅热键打断；全双工 P3 | — |
| [ADR-0007](ADR-0007-pipeline-and-runtime.md) | 管线与运行时 | 生效 | 自建 asyncio Frame/Stage 管线（拒 Pipecat/LiveKit 作骨架）；Ollama 运行时 | — |
| [ADR-0008](ADR-0008-delegate-harness.md) | 委托 harness | 生效 | 双轨：轻多步→CMP-05；重编码→委托外部 harness CLI；不确定优先委托 | — |
| [ADR-0009](ADR-0009-obsidian-access.md) | Obsidian 接入 | 生效 | 文件系统 + ripgrep 优先，向量混合后置；vault 白名单；引用需 path+line | — |
| [ADR-0010](ADR-0010-two-repo-boundary.md) | 两仓边界 | 已取代 | 系统仓与代码仓独立 | by ADR-0011（2026-11-12） |
| [ADR-0011](ADR-0011-single-repo.md) | 单仓两区 | 生效 | 单仓：`docs/system/` 规范 / `docs/impl/` 证据 | 取代 ADR-0010 |

## 2. 实现区（`docs/impl/DECISIONS.md`）

| 编号 | 状态 | 一句结论 |
| --- | --- | --- |
| 实现 ADR-0001 | Accepted | 浏览器 UI + Python 标准库单进程 |
| 实现 ADR-0002 | Accepted | 本地 ASR/TTS + 云端 LLM |
| 实现 ADR-0003 | Accepted | `deepseek-flash` + 函数工具；工具循环 ≤3 轮 |
| 实现 ADR-0004 | Accepted | 本地 JSON 存储 + 30/100/1MB + 原子写 |
| 实现 ADR-0005 | Accepted | 手动热键 F2/F3；VAD 不接主链路 |
| 实现 ADR-0006 | Accepted | 陪伴语气用 DeepSeek 分类，不引入 Qwen0.8B |
| 实现 ADR-0007 | Accepted | 像素表情提取白色像素 + 主题色 |
| 实现 ADR-0008 | Accepted（demo） | 单用户、无鉴权；生产化前须 supersede |
| 实现 ADR-0009 | Accepted（内核） | KB：JSON 索引 + CJK 双字 + BM25 |
| 实现 ADR-0010 | Accepted（内核） | 长期记忆：两层分离 + 时间衰减遗忘 |
| 实现 ADR-0011 | Accepted | 架构迭代走 A（原地加深），首个候选 Provider seam；不重开 |
| 实现 ADR-0012 | Accepted（已落地） | Provider seam hybrid；组合根注入，工具循环共享一次 |
| 实现 ADR-0013 | Accepted | 单轮自动输入；独立在线ASR会话接口；动作文本冻结（实现取舍见 DECISIONS） |
| 实现 ADR-0014 | Accepted | 连续半双工会话；本轮播完续听，取消隔离与错误暂停 |
| 实现 ADR-0015 | Accepted | 用户授权的可选耳机插话；独立开口检测、完整新请求与旧播报事实标记 |

> 实现区 ADR 正文与索引表在 [`docs/impl/DECISIONS.md`](../../../impl/DECISIONS.md)。

## 3. 取代链与待取代

- 规范：`ADR-0001 → ADR-0005`（cloud-first → local-first）；`ADR-0010 → ADR-0011`（两仓 → 单仓两区）。
- 实现：`ADR-0008`（无鉴权）标注"生产化前必须 supersede"，尚未取代。
- 本轮（v2.3.0 / 实现 ADR-0011）**未取代任何生效 ADR**：Provider seam 是规范 `ADR-0005` 已要求的落地。

## 4. 已知口径张力（不在本索引裁决）

- 规范 `ADR-0004`（≤8 步 / 30s/步 / ≤5min）与 `03-architecture` §4.6 `FLOW-03`（≤8 步 / ≤60s）时限口径不一致。
- `06-tech-stack` LLM 运行时仍待定（`DEC-004`），与 `ADR-0007`（Ollama）存在张力。
- 规范ADR-0006以半双工为默认；实现ADR-0015是在原模式之外新增用户明确授权的耳机插话入口。本索引登记差异，不将其改写成全场景全双工或取代原默认模式。
- 未决项唯一索引见 [`11-decisions.md`](docs/system/docs/decisions.md) §1；口径冲突以各 ADR / 文档正文为准。
