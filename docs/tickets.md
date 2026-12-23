# 票板

每票使用干净窗口，交付前须通过既有测试。历史票面与阻塞关系见 v3.4.6 前的 Git 记录，版本流水见 [CHANGELOG](../CHANGELOG.md)。

**验收纪律（Q17 裁决）**：性能问题临场分析；不建开销台账，spec 不写性能指标，验收不强制附性能证据。

## 里程碑验收

- **M1**：验收故事见 `docs/spec/conditioning.md` User stories；端到端证据见下「M1 票状态」。
- **M2（受控演示）**：验收故事与契约见 `docs/spec/deployment-demo.md`；端到端证据见下「M2 票状态」。公网生产级（账号/备案/内容审查）不在 M2。

## 状态

M1 与受控演示已交付。M2 重开后，数据架构见 G1，发行音色的分发冲突按 ADR-0008 处理。定制面板和音色扩展仍待讨论，暂不实施。

## 记忆策略组合与语音接入

| ID | 分诊 | 进度 | 阻塞 | 可独立验收的交付 |
|---|---|---|---|---|
| MEM-01 | — | done | 无 | 长消息开头、末尾和后续独立消息三种更正都能从工具与注入回查，保留旧会话级基线 |
| MEM-02 | — | done | MEM-01 | 固定排名、交叉片段定位与分额，按预算和题型[复核退化](../memory_lab/results/paired-20261221.json)，冻结已测实验号 |
| MEM-03 | — | done | MEM-02 | [本地模型六组问答与触发诊断](../memory_lab/results/live-20261221.json)，含拒答、成本与 zh-088、zh-093。真实 DSH 另验 |
| MEM-04 | ready-for-agent | proposed | 无 | 临时更正本轮可见，换角色不带私有历史，调速不改变 Persona，覆盖失效和回退 |
| MEM-05 | — | done | 无 | [结构化执行与验证回执](../memory_lab/execution.py)，[独立操作与版本回查](../tests/test_execution.py)。限离线，真实执行器接入随 G1 验收。 |
| MEM-06 | — | done | MEM-02 | 固定可见性和预算，对照词法、精确向量与混合检索，独立比较加速前后输出 |
| MEM-07 | — | done | MEM-03 | [隔离 DSH Web 文本实测](../memory_lab/results/dsh-20261223.json)。两路均漏掉必要历史，维持默认值。 |
| VOICE-01 | ready-for-human | proposed | 无 | 确认本地声线缺失时的降级策略，分别验收设备出声与文字可用性 |

### 记忆追加功能计划（离线）

| ID | 分诊 | 进度 | 阻塞 | 可独立验收的交付 |
|---|---|---|---|---|
| MEM-08 | — | done | 无 | [逐轴组装与依赖校验](../tests/test_plugin_assembly.py) |
| MEM-09 | — | done | MEM-08 | [候选、预算与来源回查](../tests/test_evidence_pipeline.py) |
| MEM-10 | — | done | MEM-09 | [索引前分块与边界更正](../tests/test_chunking.py)。语义分块与 Late Chunking 仍为可选对照。 |
| MEM-11 | — | done | MEM-10 | [持久向量索引、失效和重建](../tests/test_vector_index.py) |
| MEM-12 | — | done | MEM-09 | [固定候选精排与退化](../tests/test_rerank.py) |
| MEM-13 | — | done | MEM-11 | [单路、融合与加速对照](../tests/test_hybrid.py) |
| MEM-14 | — | done | MEM-09 | [查询改写与权限边界](../tests/test_query_transform.py) |
| MEM-15 | — | done | MEM-09 | [交付、冲突与预算](../tests/test_postprocess.py) |
| MEM-16 | — | done | MEM-10 至 MEM-15 | [交叉评测与历史回放](../memory_lab/results/retrieval-20261222.json) |

[生产 Recall 接入方案](spec/conditioning.md#生产-recall-接入方案)已评审（2026-12-23，P0-1）：G1 后端契约与九类边界测试基本齐备，缺口在宿主绑定查询入口、执行器接线与脱敏验收，拆票 MEM-17 至 MEM-19。[隔离预取与提示对照](../memory_lab/results/assist-20261223.json)完成。上线前仍需验证多角色授权、长历史误召回、模型输出格式与真实延迟。

## G 线（数据架构 · M2 重开）

**G1 三种数据 CQRS 后端**（[契约草案](spec/conditioning.md#g1-数据契约草案)已评审（2026-12-23 P0-1，Q3 更正优先级待裁决见 MEM-20），[后端](../g1.py)已实现，宿主接线已验收（MEM-17/18/19，隔离副本默认关闭））：按 ADR-0007/0008 实现会话 / 个人知识 / 角色的 CQRS——写侧事件只追加，读侧类型化知识投影 + 资产清单 + FTS5 检索；大文件原件放 `data/`，发行音色包放 `assets/timbre-packs/`。接口契约 = DB schema + 命令/查询接口（grilling B3 裁决），供组员分支消费；先 spec 后实现（I4）。验收：投影可从事件全量重建；事实知识会话边界抽取且可查看/纠错/删除；规范性改动走候选确认（ADR-0002/0004）。

### 生产 Recall 隔离接入（P0，2026-12-23 评审拆票）

| ID | 分诊 | 进度 | 阻塞 | 可独立验收的交付 |
|---|---|---|---|---|
| MEM-17 | — | done | 无 | [宿主绑定只读查询入口](../recall_gateway.py)：off 零查询、模型只能缩窄时点、宿主固定预算、授权缺失/索引异常显式证据不足且不回落旧库、影子候选不送模型、生产不依赖 memory_lab。双轨视图（授权时间线 hits + 类型化事实 facts），工具/注入 opt-in 绑定，请求 ID 贯穿，[影子比较器](../memory_lab/shadow.py)。[21 项入口测试](../tests/test_recall_gateway.py)覆盖九类边界；隔离 DSH 控制组答对石榴柜，长历史与旧路径持平（[报告](../memory_lab/results/g1-long-20261223.json)）。Q3 语义裁决转 MEM-20 |
| MEM-18 | — | done | 无 | [真实执行器回执接线](../task_receipts.py)：opt-in 门禁（executor 宿主 + 结构化 last_outcome，不伪造 outcome），真实 run_tool_loop 驱动，执行/验证独立回执，封口不继承上次验证，歧义一律澄清（唯一相似匹配也不推断），模型自述无证据入口。[16 测试](../tests/test_task_receipts.py)覆盖仅计划/失败/未验证/重试未封口/同名/异常/二次调用。遗留：歧义登记表 per-coordinator，跨实例模糊歧义待 G1 列任务读 API |
| MEM-19 | — | done | MEM-17, MEM-18 | 脱敏请求 ID 全链路 trace：查询/交付落盘（JsonlTraceSink），隔离 runner 逐题串联命中→交付→回答，核验版本与字符预算；[五类违规 harness](../memory_lab/acceptance.py) 离线全零（[证据](../memory_lab/results/p0-acceptance-20261223.json)），牙齿测试验证泄漏/超预算/虚报必被标记；长历史逐题退化与延迟入[报告](../memory_lab/results/g1-long-20261223.json)；默认关闭 |
| MEM-20 | — | done | 无 | Q3 裁决落地（2026-12-23 用户 yes）：严格更新的新消息可 supersede 用户更正，旧消息重放永远 blocked，撤回后新抽取不复活。[语义与守卫测试](../tests/test_g1.py)（supersede / 延迟关会话 / 撤回不复活），契约文档同步 |
| MEM-21 | — | done | 无 | P1 效果对照完成：[冻结八题六类](../memory_lab/holdout.py)（指纹 6f487a7f…），assist 扩检与更正保护迁入授权入口（含宿主 since 下界强制），三臂同条件对照（旧注入/assist/G1）：G1 与 assist 逐题回答逐字一致（迁移忠实），内容 5/8 vs 旧注入 2/8，严格 1/8 为模型格式边界，p1-07 指代误拒两臂同；[报告](../memory_lab/results/p1-comparison-20261223.json)含内容评审附层（lead 非盲）与逐题延迟。灰度与发布待用户裁决 |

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

M2 收尾提交见 `62a69fd`、`09c12fb`、`ccd08f8`、`88f0fdc`、`b843bbb`。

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
