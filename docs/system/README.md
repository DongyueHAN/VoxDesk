# VoxDesk · 系统文档仓

> **本文件是文档区的门面；仓根 `README.md` 是总门面（含怎么跑）。**
> 文档区回答"为什么做、做成什么样"，`docs/impl/` 回答"实际做成什么样"。
> 原型阶段以图与文字交付，不写实现代码（`REQ-C-001`）；想跑起来看代码仓。

| 项 | 值 |
| --- | --- |
| 版本 | **v2.4.2**（2026-12-07 索引登记实现ADR-0014；v2.4.1 = ADR索引补录实现0012/0013；v2.4.0 = REQ-F-114 + DEC-011；v2.3.0 = 统一 ADR 索引 + AGENTS 合一，保留两区；v2.2.0 = 合仓） |
| 当前阶段 | **双线**（2026-11-11 批准）：A 线 M2 收尾（S4 ✅ / S5 起步）；B 线 w0.6 已验收，下一个是 w0.7 |
| 所在 | 本仓 `docs/system/`（v2.2.0 起与代码同仓） |
| 权威源 | 本仓 `docs/`；聊天记录与口头结论不算数 |

## 1. 龙骨：Intent → Specification → Implement

这个仓库、代码仓、以及每一次改动，都挂在同一条骨架上。**先立意图，再写规范，最后才是代码。**

### 1.1 Intent（为什么做、为谁做）

| 层 | Intent |
| --- | --- |
| **项目意图** | 一份**求职简历项目**：用来证明端侧工程与系统编排能力 |
| **个人意图** | 一个**边学边做**的项目：每加一块就学会一块，不追求一次做对 |
| **市场意图** | 结合**兴趣与真实需求**：本地优先的语音入口，能开程序、查笔记、排任务 |
| **长期意图** | 最终做成一个**类似 neuro-sama 的"智能生命"**：能持续在场、有记忆、有性格 |

> Intent 会变，Spec 跟着变，代码最后变。**顺序不能倒**——先写代码再补意图，就会得到"能跑但不知道为什么"的仓库（本项目的 Web 线已经出现过一次）。

### 1.2 Specification（本仓的职责）

| 文档 | 给出的规范 |
| --- | --- |
| `docs/01-scope.md` | 范围与非目标（什么不做） |
| `docs/02-requirements.md` | 可验收的需求（P0–P3 + 验收标准） |
| `docs/03-architecture.md` | 系统级契约：分层、时序、状态机 |
| `docs/06-tech-stack.md` | 选型与理由（用什么造） |
| `docs/07-roadmap.md` | 里程碑与验收口径（先造哪个） |
| `docs/05-model-layer.md` | 模型层契约：预算、运行时、工具调用可靠性 |
| `docs/09-web-implementation.md` | 实现现状的验收记录（B 线） |
| `docs/10-code-reading.md` | 怎么读、怎么写：本次方法的操作手册 |

### 1.3 Implement 与 Evidence（代码仓的职责）

| 层 | 位置 |
| --- | --- |
| **Implement** | 本仓仓根：`audio/`、`tts/`、`server.py`、`voice_app.py` 等 |
| **Evidence** | 代码仓 `docs/STATUS.md` 的实测数字；`docs/PITFALLS.md` 的坑 |

### 1.4 两个仓库怎么分工

| 仓库 | 管什么 | 谁读 | 入口 |
| --- | --- | --- | --- |
| **系统仓（本仓）** | Intent + Specification：范围、需求、架构、选型、里程碑、ADR | 人（定方向）、agent（理解约束） | 本文件 §1 → `docs/01-scope.md` → `docs/03-architecture.md` |
| **实现区** `docs/impl/` + 仓根代码 | Implement + Evidence：能跑的代码、实测数字、交接清单 | 人（跑起来）、agent（改代码） | 仓根 `README.md` → `docs/impl/STATUS.md` → `docs/impl/HANDOFF.md` |

一条规矩：**同一事实只写在一边**。实测数字与接口以代码仓为准；范围、需求与决策以本仓为准。

**规范冲突时的优先级**：`README.md` 与 `AGENTS.md` > `docs/00-spec.md`。前两者是本仓的约定，`00-spec` 只是细则；冲突时改 `00-spec`，不改这两份。

## 2. 全局方向（一屏读完）

做一个**跑在自己电脑上的多模态助手**：**两入口 · 一脑子 · 三出口**。

```
入口 ① ASR  语音 → 文本   ┐
入口 ② OCR  图像 → 文本   ┘→  脑子：LLM + 本地知识库  →  出口 ① TTS   说（可定制音色）
                                                        出口 ② 皮套人 演
                                                        出口 ③ 类 agent 做
```

**三个性能焦点**（谁背哪个数见 `01` §9）：推理链路**分段**记（ASR / LLM 各自多少）、知识库**建得快更新快召回准**、TTS **定制音色**不拖慢首包。

三条约束（**注意：第 1 条是终态目标，不是当前阶段的验收条件**）：

1. **本地优先（终态）**：最终要断网可用；但 **B 线现阶段允许云端推理**（DeepSeek），因为本地 LLM 尚未接入。A 线继续按离线目标推进（`ADR-0005`）。
2. **半双工先行**：全双工与 AEC 列为 P3，不在当前范围（`ADR-0006`、`REQ-F-013`）。
3. **自己编排、不自研模型**：价值在端侧工程与系统编排，不在训练（`01-scope.md`）；知识库的"私人化"靠检索与提示，不靠微调。

参考对象：小爱同学（功能形态与端侧工程）、OpenClaw（系统分层与生态集成）；文献与开源件清单见 `docs/04-oss-and-products.md`。另有一份从长期意图来的素材：neuro-sama 式"智能生命"（`README` §1.1）。

## 3. 进度

| 里程碑 | 内容 | 状态 |
| --- | --- | --- |
| M0 | 立项、范围、架构、需求 | ✅ 2026-10-26 |
| M1 | 音频前端（采集 / 降噪 / VAD / PTT） | ✅ 2026-11-05 |
| **M2** | S4 识别 ✅ · **S5 本地 LLM** ⬜ · S6 唤醒词 ⬜ · S7 串联 ⬜ | 🟡 1/4 |
| M3 | 工具执行 + 风险分级 | ⬜ |
| M4 | 定时任务 | ⬜ |
| M5 | Obsidian 知识接入 / 编码 agent 桥 | ⬜ |
| M6 | 多步任务、托盘、音质升级 | ⬜ |
| M7 | 包装复盘（图集 / 指标 / 演示脚本） | ⬜ |
| **B 线 w0.6** | 浏览器应用：双模式、联网工具、会话存储、`/voice` 声纹页 | ✅ 2026-11-10 |
| **B 线 w0.7** | VAD 自动断句 · 流式首字 · 打断 · 鉴权加固 | ⬜ |

> 本表与 [`07-roadmap.md`](docs/system/docs/roadmap.md) §1–§1.2 **逐行一致**；不一致时以 `07` 为准，并视为本文件的缺陷。
> 状态列的回写协议见 `07` §1.1——**先改冲刺文档（`08` / `09`），再回写这两处**。

实测数字（播报 RTF 0.026、端点 0/50、ASR 首字 39ms 等）在代码仓 `docs/STATUS.md`，本仓不复述。

## 4. 文档地图

**按四组看，不按编号看**——编号是稳定索引，阅读顺序见 §5。

### 组 A · 定义（做什么、做成什么样）

| 文件 | 回答什么问题 |
| --- | --- |
| [`docs/00-spec.md`](docs/system/docs/spec.md) | 文档规范：版本、时间戳、编号、图规范、ADR 生命周期 |
| [`docs/01-scope.md`](docs/01-scope.md) | 范围、场景、非目标、成功标准 |
| [`docs/02-requirements.md`](docs/system/docs/requirements.md) | 需求池 **93 条**（`REQ-*`）+ 与 Intent 的口径 |
| [`docs/03-architecture.md`](docs/03-architecture.md) | **权威架构**：C4、6 条流程（`FLOW-01`~`06`）、半双工状态机、领域类图 |

### 组 B · 选型链（外面有什么 → 怎么跑 → 选谁）

| 文件 | 回答什么问题 |
| --- | --- |
| [`docs/04-oss-and-products.md`](docs/system/docs/oss-and-products.md) | **1/3 · 事实**：13 环节清单 + 七个角度的取舍 |
| [`docs/05-model-layer.md`](docs/system/docs/model-layer.md) | **2/3 · 机制**：模型怎么跑（量化、运行时、显存、工具可靠性） |
| [`docs/06-tech-stack.md`](docs/system/docs/tech-stack.md) | **3/3 · 决策**：现版本选谁、参数、一句理由 |

### 组 C · 治理（怎么干活——**不随版本过期**）

| 文件 | 回答什么问题 |
| --- | --- |
| [`docs/10-code-reading.md`](docs/10-code-reading.md) | **读/写代码方法**：Intent → Specification → Implement |
| [`docs/11-decisions.md`](docs/system/docs/decisions.md) | **决策登记册**：哪些还悬着（`DEC-0xx`）、哪些已定（`DEC-1xx`） |
| [`docs/12-team-and-workpackages.md`](docs/12-team-and-workpackages.md) | **分工与协作**：6 个工作包、接口契约、mock 与门禁 |

### 组 D · 实践（干到哪了——**会过期**）

| 文件 | 回答什么问题 | 时效 |
| --- | --- | --- |
| [`docs/07-roadmap.md`](docs/system/docs/roadmap.md) | **长线**：里程碑 M0–M10 | 状态列随进度回写 |
| [`docs/08-M2process.md`](docs/08-M2process.md) | **短期目标与进度看板**：六个 WP 各自到哪了 + 集成门禁 | 每周更新，会过期 |
| [`docs/09-web-implementation.md`](docs/09-web-implementation.md) | **一次验收快照**：VoxDesk-Web w0.6 的能力与偏差 | 快照，现状以代码仓为准 |

### 其他

| 文件 | 说明 |
| --- | --- |
| [`docs/adr/`](docs/adr/) | 11 份架构决策记录（`ADR-0001`…`0011`）+ **统一索引** [`INDEX.md`](docs/adr/INDEX.md)（两区 ADR + 状态 + 取代链） |
| [`docs/archive/`](docs/archive/README.md) | 已退役文档（08/09/11/12 原件 + 文档区 AGENTS 原件，仅备查） |
| [`CHANGELOG.md`](CHANGELOG.md) | 变更流水（只追加，是"何时改了什么"的唯一记录） |

> **AGENTS 合一（v2.3.0，2026-12-05）**：文档区 `AGENTS.md` 已退役为指针，操作规约合一到仓根 `AGENTS.md` §10；旧原件在 `docs/archive/AGENTS-system-2026-12-05.md`。**保留两区**（不翻 `ADR-0011`）。

> **编号变更（v1.8.0，2026-11-11）**：为了让"清单 → 模型 → 决定"连号，四份文档换了编号。
> `CHANGELOG` 里 v1.8.0 之前的条目沿用**旧编号**，对照如下：
>
> | 旧 | 新 | 文档 | 在链上的位置 |
> | --- | --- | --- | --- |
> | 06 | **04** | 开源项目与实际产品 | 1/3 事实 |
> | 07 | **05** | 模型层 | 2/3 机制 |
> | 04 | **06** | 技术栈 | 3/3 决策 |
> | 05 | **07** | 里程碑与拆解 | 链外 |

## 5. 怎么读（三条路径）

编号是稳定索引，**读法按需选**——三条路径，互不替代。

| 路径 | 什么时候用 | 顺序 |
| --- | --- | --- |
| **① 新人上手**（约 30 分钟） | 第一次进项目，或要接一块活 | 本文 §1–§2 → `01-scope` → `03-architecture` §3（组件与接口）→ **`12-team`（我接哪块）** → `10-code-reading`（怎么读代码） |
| **② 查证**（为什么选它） | 质疑或复核某个选型 | `04-oss`（事实）→ `05-model`（机制）→ `06-tech-stack`（决策）——**不能跳**，先看决定再看取舍，看不出"为什么不是另一个" |
| **③ 查状态**（现在到哪了） | 汇报、接手、判断能不能开工 | **`11-decisions`（还悬着什么）** → `07-roadmap`（里程碑）→ `08-M2process` / `09-web`（当前批次与快照） |

**agent 接手（约 10 分钟）**：本文 §1–§2 → `docs/01-scope.md` → `docs/03-architecture.md` §2–§3 → `docs/08-M2process.md` → 代码仓 `AGENTS.md` 与 `docs/HANDOFF.md`。

**人了解（约 30 分钟）**：本文 → `docs/01-scope.md` → `docs/07-roadmap.md` → `docs/03-architecture.md`（只看图）→ 代码仓 `README.md`。

## 6. 变更与版本

- 版本流水见 [`CHANGELOG.md`](CHANGELOG.md)；git tag 标记发布（`v0.0` = 重构前基线，`v1.0` = 本次重构后）。
- 研发顺序：**改正文 → 刷新文档头 → 追加 CHANGELOG → 提交 → MINOR+ 打 tag**（仓根 `AGENTS.md` §10.1）。
- 退役文档不删内容，移入 `docs/archive/` 并在 [`docs/archive/README.md`](docs/archive/README.md) 说明退役原因。
