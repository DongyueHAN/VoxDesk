# 票板

三条线并行开发，按票任务图逐票实现并合入集成分支；每张票一个干净窗口，交付前必须**既有测试保持绿**。M1（A/B/C/S 15 票）与 M2（D1–D3、F1–F3 6 票，受控演示）均已交付并合入 `main`（v3.4.0）；M2 范围重开讨论中（见「状态」节）。

票面详情、阻塞边与碰撞面是合并完成前的过程约定，已随交付失效，靠 git 追溯（v3.4.6 前的本文件）；契约与实现决策见各 spec 与 ADR。

**验收纪律（Q17 裁决）**：性能问题临场分析；不建开销台账，spec 不写性能指标，验收不强制附性能证据。

## 里程碑验收

- **M1**：验收故事见 `docs/spec/conditioning.md` User stories；端到端证据见下「M1 票状态」。
- **M2（受控演示）**：验收故事与契约见 `docs/spec/deployment-demo.md`；端到端证据见下「M2 票状态」。公网生产级（账号/备案/内容审查）不在 M2。

## 状态

2026-12-08：M1 全部 15 票已实现并合入 `main`，状态 `proposed → done`。代码评审（Standards/Spec 双轴）提出的问题已在收尾修复 `8a166fa` 处理（隐式信号入口、可执行规则文本、工具边界、就地重新生成、S2 重定向接线、规范清理）。同日 v3.3.0 完成变更记录治理（ADR-0005：单一 CHANGELOG、v 线续号）。

2026-12-08（v3.4.0）：M2 六票 D1–D3 / F1–F3（受控演示）实现并合入 `main`，状态 `proposed → done`。双轴代码评审提出的问题由收尾修复处理（见下「M2 票状态」）；未裁决项按 ADR-0006 取定默认值。

2026-12-09（v3.4.1）：**M2 范围重开**——受控演示已交付，但理想中的 M2 未完结。定制模块（本侧只做接口与机制，组员并行开发面板/豆包电话形态分支，已接 Qwen TTS）、数据架构（会话 / 个人知识 / 角色三类重分类）、音色扩展（预置音色 + 上传/现场录音、音色×模型自由组合、引导式定制）进入 grilling 讨论，**未开票**。可预知冲突登记：预置音色 wav 存 `data/`（gitignored）与"随仓库提供数个定制音色供用户选择"矛盾，分发形态待数据架构决策；相关前后端交互问题仅记录、暂不实施。

2026-12-09（v3.4.10）：**数据架构已开票**——G1 三种数据 CQRS 后端（ADR-0007/0008；grilling Q15/B3 裁决），分发形态矛盾由 ADR-0008 解除（发行音色入 `assets/timbre-packs/`）。定制面板与音色扩展仍在讨论，未开票。

## 记忆策略组合与语音接入

| ID | 分诊 | 进度 | 阻塞 | 可独立验收的交付 |
|---|---|---|---|---|
| MEM-01 | — | done | 无 | 长消息开头、末尾和后续独立消息三种更正都能从工具与注入回查，保留旧会话级基线 |
| MEM-02 | — | done | MEM-01 | 固定排名、交叉片段定位与分额，按预算和题型[复核退化](../memory_lab/results/paired-20261221.json)，冻结已测实验号 |
| MEM-03 | — | done | MEM-02 | [本地模型六组问答与触发诊断](../memory_lab/results/live-20261221.json)，含拒答、成本与 zh-088、zh-093。真实 DSH 另验 |
| MEM-04 | ready-for-agent | proposed | 无 | 临时更正本轮可见，换角色不带私有历史，调速不改变 Persona，覆盖失效和回退 |
| MEM-05 | ready-for-agent | proposed | 无 | 用户区分计划、执行和验证，可回查证据，只有计划时不宣称已完成。回归尚未执行、已测失败与未测试的区别 |
| MEM-06 | ready-for-agent | proposed | MEM-02 | 固定可见性和预算，对照词法、精确向量与混合检索，独立比较加速前后输出 |
| MEM-07 | ready-for-agent | proposed | MEM-03 | 在隔离 DSH 上复核主动漏查、无关注入和工具链，区分说要查与实际调用。按宿主报告答案与延迟，独立题验证后再选默认策略 |
| VOICE-01 | ready-for-human | proposed | 无 | 确认本地声线缺失时的降级策略，分别验收设备出声与文字可用性 |

### 记忆追加功能计划（离线）

沿用 18 个职责和原组合评测方式。先验证同一职责能水平选用，再扩展算法。旧 EXP 保留配置、执行口径和成绩。新路径另编号，注明旧方案中合并、替代或未独立执行的阶段。生产存储、权限与默认策略不随实验改变。

| ID | 分诊 | 进度 | 阻塞 | 可独立验收的交付 |
|---|---|---|---|---|
| MEM-08 | — | done | 无 | [组装与复核](spec/conditioning.md#水平选用与复核)。对照 18 轴登记可执行策略、依赖、显式直通与固定约束。新方案每轴选择一个实现，拒绝未实现、缺依赖及互相遮蔽的组合。记录实际调用链。替换单轴时用调用计数证明其他阶段仍按约执行，覆盖 A3×B2、D2–D5 和无效配置。权限、时点与预算不可被策略放宽。 |
| MEM-09 | — | done | MEM-08 | [统一来源与 Candidate 契约](spec/conditioning.md#候选与证据回查)。用会话消息→工具调用→结果及非会话文档版本两类样例，验证 Source、Record、Chunk 与 Evidence 可回查。候选携带稳定标识、原文位置、各路名次和分数。独立设置 candidate_k、rerank_k、context_k 和 context_budget，逐段核验数量。 |
| MEM-10 | needs-triage | proposed | MEM-09 | B2 Chunking 在索引前选用整会话、轮次、固定重叠窗口或结构分块。保留父记录、版本、偏移和邻接关系，验证边界处的更正及否定可回查。语义分块和 Late Chunking 单列可选对照。 |
| MEM-11 | needs-triage | proposed | MEM-10 | B3/D3 Embedding 用真实模型预计算并持久化语料向量，查询只编码问题。按模型版本、维度及内容版本校验，覆盖增改删、失效与重建。只在获准候选中精确召回，保留词法基线。 |
| MEM-12 | needs-triage | proposed | MEM-09 | D4 Reranker 独立接收固定候选，可选直通或真实 Cross-Encoder。替换精排不得重跑召回，用可控逆序验证交付顺序，另用真实模型比较相关性、退化和开销。 |
| MEM-13 | needs-triage | proposed | MEM-11 | D3 Hybrid Search 显式组合词法与向量，分别保留单路、RRF、加权融合对照。记录每路命中及去重依据，切换融合不改变 D4，结果供 MEM-06 评测。 |
| MEM-14 | needs-triage | proposed | MEM-09 | D2 Query Transformation 可选原问、时间与别名解析、指代改写、多查询。保存原问和各子查询，保留否定与时间限制。改写不得充当事实或扩大可见范围。 |
| MEM-15 | needs-triage | proposed | MEM-09 | D5 Post-Retrieval Processing 固定候选对比直通、去重、父级原文展开与压缩。复核权限、版本、来源定位、冲突和预算，保留更正与否定。证据不足显式返回，分别检查工具和注入文本。 |
| MEM-16 | needs-triage | proposed | MEM-10 至 MEM-15 | 用同一组授权语料跑通 Embedding 召回、独立精排、证据交付和模型回答。交叉开关混合检索、改写与后处理，分报召回、精排、证据、答案和成本，复算历史基线。 |

## G 线（数据架构 · M2 重开）

**G1 三种数据 CQRS 后端**（proposed）：按 ADR-0007/0008 实现会话 / 个人知识 / 角色的 CQRS——写侧事件只追加，读侧类型化知识投影 + 资产清单 + FTS5 检索；大文件原件放 `data/`，发行音色包放 `assets/timbre-packs/`。接口契约 = DB schema + 命令/查询接口（grilling B3 裁决），供组员分支消费；先 spec 后实现（I4）。验收：投影可从事件全量重建；事实知识会话边界抽取且可查看/纠错/删除；规范性改动走候选确认（ADR-0002/0004）。

### M1 票状态

| 票 | 状态 | 合入提交 | 验收证据摘要 |
|---|---|---|---|
| A1 | done | `30711bd` | 事件库/投影/中文检索/幂等回填；`tests/test_events.py` |
| A2 | done | `a497acb` | 六按钮/属性多选/额度显隐；headless Chrome CDP 12/12 检查 + 事件落库 |
| A3 | done | `127b46d` | 显式路由 + LLM 猜属性；真实 DeepSeek「别用列表」产 Policy 候选 |
| A4 | done | `9212023` | 边界晋升/快照 diff/单条停用/用户回滚；`tests/test_promote.py` |
| A5 | done | `7a97af8` | 编译进 system 稳定前缀 + mode→Persona；真实 DeepSeek golden 红绿双盲 |
| A6 | done | `9cd3064` | recall 工具 + 每轮注入开关；真实 DeepSeek 工具调用答对 |
| A7 | done | `28eae00` | 技能索引常驻 + read_skill 正文；真实 DeepSeek 取正文复述要点 |
| B1 | done | `f3b67bb` | HttpEngine 假 HTTP 契约/原子落盘/缓存键；采样率自报（`test_tts_seam.py` 断言按用户批准放宽） |
| B2 | done | `3441536` | 三后端配置切换/权重钉死 v5/组合根从配置读 |
| B3 | done | `27b6134` | GSV 托管/健康检查/崩溃重启/退出清理/预热失败回落；真机 GSV 26.2s 就绪、48kHz WAV、退出无残留 |
| C1 | done | `6f48144` | 五模板请求形状（假 HTTP）、DeepSeek 默认 payload 逐字不变、claude 独立 adapter |
| C2 | done | `53d6402` | usage 归一化/缓存字段可选/落库/响应；假厂商端到端 |
| S1 | done | `13bc17c` | 路径穿越反例（`..`/编码/反斜杠/绝对路径/junction）+ `_as_bool` |
| S2 | done | `d02908a` | 五条 SSRF 校验反例（DNS 全量/私网/重定向/DNS rebinding/响应体上限）；重定向链校验默认接入 |
| S3 | done | `2e4b28b` | 预算耗尽强制末轮 DSML 清洗 + 真机复现形态测试 |

收尾修复：`8a166fa`（代码评审修复，含隐式纠正信号与判断器边界，见 ADR-0004）。

最终端到端验收（2026-12-08，证据原件在会话临时目录，不入库）：M1 五条验收逐项 PASS——三次「别用列表」第三轮起生效，新进程同库重启后仍在；「太长」纠正后同类回答 1248.7 → 733.3 字符；问「上次说过要交什么」→ 工具被调用（`tool_rounds=1`）并答对；真实 `server.py` 1124ms 就绪，降级 SAPI 下真实 DeepSeek 对话可用；真机 GSV v5 22.95s 就绪、48kHz WAV，关掉后降级链路可用且文字不丢；UI（fixture + CDP）六按钮/属性纠正/额度两态/就地重新生成/降级提示通过。限制与未验证项见下。

### M2 票状态（受控演示，v3.4.0）

| 票 | 状态 | 合入提交 | 验收证据摘要 |
|---|---|---|---|
| D1 | done | `5aab55c` | `data/deploy.json` 口令会话（HttpOnly/SameSite/Lax、12h TTL、伪/过期 Cookie 401）、未登录 `/api/*` 401、默认关闭零变化、坏配置启动 fail-fast；`tests/test_deploy_auth.py` |
| D2 | done | `a072075` | 免费池按 usage 计 token、超限 402（预算/已用/重置时间）、BYOK 放行不扣池、仅 DeepSeek、key 不进响应/stdout/磁盘；`tests/test_deploy_quota.py`、`tests/test_byok.py` |
| D3 | done | `dacd6be` | 单 IP 固定窗口 429 + `Retry-After`、窗口恢复、JSONL 审计严格 7 字段（无正文/key）与 5 MiB 滚动；`tests/test_deploy_ratelimit.py`、`tests/test_deploy_audit.py` |
| F1 | done | `a0f78e0` | 登录遮罩（错口令/过期重登/原请求重试）、演示状态 chip（额度/限流剩余/今日被限流与 BYOK 次数）、402 BYOK 弹窗（模板不支持时不给输入）与自动重试、429 倒计时；key 只在页面内存（localStorage/sessionStorage/URL 扫描为空）。CDP 32 checks |
| F2 | done | `e8ba4f6` | 「版本与规约」面板：当前 Persona/Policy 开关、版本历史、回退到上一版/指定版本、版本详情（消费 `GET /api/versions/<id>`）；CDP 18 checks |
| F3 | done | `b7ef5dc` | 侧栏常驻状态行（TTS/ASR 三态）+ 服务状态面板（GSV state/pid/port/restarts/last_error、LLM、存储）；CDP 18 checks |

M2 收尾修复（代码评审双轴）：`62a69fd` BYOK 请求内所有模型调用共用同一用户 key provider；`09c12fb` 补 US4「今日被限流次数 / BYOK 使用次数」计数；`ccd08f8` 示例配置空口令 fail-fast、请求期配置异常 500、删死字段；`88f0fdc` 注释指向 spec、合并 Middle Man、审计去死参数；`b843bbb` 前端常驻状态行/版本详情/BYOK 与限流计数/文案纠正。

最终端到端验收（2026-12-08 v3.4.0）：全量测试 **940 passed / 4 skipped / 369 subtests**（`pytest tests audio/tests tts/tests -q -p no:cacheprovider`，v3.3.1 基线 812/4/290）；三套 headless Chrome CDP（fixture 后端）F1 32 / F2 18 / F3 18 checks 全绿、0 JS 异常；`node --check static/app.js` 与既有 node 测试全绿；演示模式关闭时既有端点行为逐字不变（`tests/test_deploy_auth.py` 锁定）。

### 已知偏差（ADR 之外的实现取舍；已被 ADR 覆盖的口径不复读）

- **A2 重新生成**：前端就地替换显示 + 存储层 `replace_turns` 就地替换（收尾修复实现）；Recall 的只追加事件流里旧/新 assistant 文本都保留（只追加原则的代价）。
- **A3/A4 隐式纠正**：机制与阈值见 ADR-0004；候选确认 UI 未做。
- **A4 路由**：`tts_config`（音色/语速）与 `fact_record`（内容错误）候选**不自动**改运行配置/写事实记录，按 `not_auto_applied` 记入版本 diff；自动落地留后续票。`regenerate`/隐式规则的近似文本去重按精确文本，可能产生近似重复 Policy。
- **A6/A7 工具边界**：`web=False` 时联网工具隐藏，但 `recall`/`read_skill` 仍可用（收尾修复）；工具循环 v1 仅保证 OpenAI 兼容族，claude 模板自动降级单轮无工具（不阻塞对话）。
- **B3 默认配置**：用户参考音频/逐字稿未提供时，默认 http 引擎初始即降级 SAPI；GSV 仅在引擎就绪时托管拉起。
- **S2 fake-ip 例外**：本机 FlClash fake-ip DNS（198.18.0.0/15）下严格拒绝会让 `web_fetch` 全挂；经 lead 批准，仅对「非字面量域名且全部解析地址都在 198.18.0.0/15」放行（字面量私网、混入私网仍拒绝），限制写进代码注释。
- **M2 常驻状态行口径**：「常驻」= 侧栏紧凑状态行（打开页面拉一次 `/api/health`、可点刷新），详情在面板；不做秒级轮询，避免把 demo 的 `/api/health` 打成风暴。
- **M2 验收边界**：前端三套 CDP 均基于 fixture 后端，未在真实桌面 Hands-on 复验（与 M1 一致）。

M2 额度口径、BYOK 驻留、内存态与失败策略的取舍已由 ADR-0006 决策 1/3/5 与后果节覆盖，见该 ADR。

### 未验证项（验收时如实登记）

- 用户真实参考音频与真实音色（用户未提供 wav + 逐字稿）；真 TTS 验证用临时合成参考音频。
- 真 SAPI 降级（本机无音频驱动；降级链路以 fake fallback + 真 HttpEngine 失败验证）。
- openai / qwen / glm / claude 真实厂商调用（无对应 key；假 HTTP 钉请求形状）。
- 强杀 TerminateProcess 时的 GSV 孤儿（atexit 不执行，Windows 已知限制）。
- 真实访客 DeepSeek BYOK（无真实访客 key；以假 HTTP 断言 `Authorization` 与请求形状，并扫描 key 不落响应/日志/磁盘）。
- 公网/反向代理部署（spec 明确 out of scope）：真实客户端 IP、HTTPS 与 Cookie `Secure`、备案/内容审查均未验证；当前限流取 `client_address[0]`，不信任 `X-Forwarded-For`。
- 真实流量下的跨日配额与审计滚动（仅假时钟 + 小阈值滚动验证）。
- 尾注六按钮的**及时正向反馈体验**未验收（2026-12-09 开发者标记）：CDP 验证了按钮功能与信号落库，未验证用户感知的反馈及时性与满足感。
- 分类器对 **Persona（性格）定制的效果**未验收（2026-12-09 开发者标记）：golden set 与 M1 验收验证的是 Policy 类纠正（「别用列表」「太长」）；性格类纠正的晋升效果无封存考题。

### 后续候选（M1/M2 之外，未开票）

候选确认 UI（猜出的属性供用户确认）、TTS/Recall 路由自动落地、`promote.py`/`server.prepare` 大函数拆分、`RecallToolExecutor`/`SkillsToolExecutor` 合并、`make_engine` 参数收敛、隐式规则按 facet 归一化去重、TTS/技能/recall 配置 UI、部署配额持久化、审计保留期可配/多进程安全、其他厂商 BYOK（待条款核实）、公网生产形态（账号/备案/内容审查）、部署编排/容器化、代码注释死指针清理（`providers.py:288/568` 引已删除的「AGENTS §3」「ADR-0012」，并入 Q6 小债批次；Q20 批C）、**用户配置模块完整 spec**（密钥管理/云账号登录/音色与模型选择 UI——现状：key 走 `.env`、演示口令走 `data/deploy.json`、TTS 配置走 `data/tts_config.json`，无面向用户的配置界面；云账号登录与云音色注册适配本轮明确不实现，2026-12-09 Q16 裁决）。
