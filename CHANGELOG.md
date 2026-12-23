# Changelog

本项目自 2026-12-08 起只有一份变更记录（ADR-0005）：根 `CHANGELOG.md`。
版本线统一为 `vX.Y.Z`（v3.3.0 起续号）；历史线已冻结：`w0.1–w0.9` 为 VoxDesk-Web 应用线，`v0.1.0–v2.4.3` 为合并前旧文档仓规范线（仅存 git 历史/tag）。
历史条目永不改写；2026-12-08 一次性删除重复/失效条目作为该规则的具名例外（ADR-0005）。

## [v3.5.19] - 2026-12-23T12:55:51+08:00

- MEM-07 固定留出题、旧回归及独立通路对照，记录两路漏查。补充 G1 数据契约与生产 Recall 接入草案，保持默认策略。

## [v3.5.18] - 2026-12-23T12:55:34+08:00

- MEM-05 用可信快照区分执行、验证、未运行和未知。隔离 SQLite 回查验证通过，尚未绑定生产工具。

## [v3.5.17] - 2026-12-22T19:33:49+08:00

- 精简重复的实验说明、厂商配置、用户信号路由和历史票面，保留验收入口。新增文档地图、相对链接、标题与 ADR 编号检查。

## [v3.5.16] - 2026-12-22T14:03:53+08:00

- 完成 MEM-06 和 MEM-16。记录中文开发题的检索与精排退化、16 种组合的本机问答和历史基线复核。样本仅用于诊断，不更改生产 Recall。

## [v3.5.15] - 2026-12-22T14:03:47+08:00

- 完成 MEM-10 至 MEM-15 的离线检索管线。按块保存来源与邻接关系，按父会话计分。支持授权范围内的精确向量和混合召回、多查询、交叉编码器及原文交付，保留既有默认值。

## [v3.5.14] - 2026-12-22T13:27:13+08:00

- 完成 MEM-09。插件检索候选保留来源版本、原文位置与各路排名和分数。分开限制召回、重排、交付数量和字符预算，证据回查复核可见范围和时点。保留旧实验口径。

## [v3.5.13] - 2026-12-21T20:43:45+08:00

- 完成 MEM-08。保留 EXP-0001 至 0082 的回放路径，新增 EXP-0083 至 0086，支持按轴注册和单选策略，检查实际调用、可见范围与上下文预算。

## [v3.5.12] - 2026-12-21T20:31:41+08:00

- 在既有票板登记 MEM-08 至 MEM-16，先核验 18 轴的执行与替换，再接入来源、候选和两阶段检索。

## [v3.5.11] - 2026-12-21T20:06:05+08:00

- 删除 conditioning 末尾的范围排除清单。

## [v3.5.10] - 2026-12-21T19:44:15+08:00

- 完成 MEM-03 本地模型对照，记录两轮各 192 份回答的独立评分与成本。保留零调用、无关注入及给定证据仍答错的结果，隔离 DSH 验收单列 MEM-07。

## [v3.5.9] - 2026-12-21T19:42:31+08:00

- 新增显式查询提示对照，只替换主动组首次请求的系统提示。保留无调用结果，工具返回后的回答仍使用原模板。

## [v3.5.8] - 2026-12-21T19:39:39+08:00

- 沿用实验矩阵的窗口和分额策略，隔离合成数据与评分标注，限制一次工具查询，分别统计误查、漏查、证据、问答、拒答、用量与文本延迟。

## [v3.5.7] - 2026-12-21T19:30:16+08:00

- 完成 MEM-02，固定 EXP-0039 至 0049 的配置。用 python -m memory_lab.paired <本地实验根目录> 复算配对结果，用 python -m memory_lab.zh_stress 复查合成中文长历史。保留无关记忆误注入反例，未调整产品默认值。

## [v3.5.6] - 2026-12-21T19:27:58+08:00

- 区分索引切块与交付窗口、榜单融合与独立精排，保留组合实验和既有权限、存储决策。

## [v3.5.5] - 2026-12-21T19:26:11+08:00

- 保留前 38 个实验定义，追加 EXP-0039 至 0082 的组合与回放入口。窗口位置以投影文本为准，宿主配置登记不代表实际运行。

## [v3.5.4] - 2026-12-21T15:37:07+08:00

- 工具和自动注入保留关键词附近原话，独立回放核对消息位置与注入截断，保留 EXP-0002 会话排名口径。

## [v3.5.3] - 2026-12-21T15:35:22+08:00

- 将组合效果与稳定性纳入选型，区分 Web 和小紫契约，按行为分票。

## [v3.5.2] - 2026-12-21T15:34:30+08:00

- 沿用单一自定义票板，分开记录分诊与进度，保留单一术语和决策入口。

## [v3.5.1] - 2026-12-20T17:07:28+08:00

- Windows DSH 开发插件通过本机进程调用 VoxDesk 对话核心，由宿主访问所选模型。记忆、工具执行和落库仍由 VoxDesk 负责。原 Web 入口保留为显式选项。
- 增加宿主契约、工具调用及合成音频回环测试。本地整合基线，真实宿主和原生语音尚待验证。

## [v3.5.0] - 2026-12-20T06:27:38+08:00

首个离线记忆实验里程碑。约定十八个模块的依赖、实验号与运行号、公开集评分边界和本地复现入口。生产对话与语音链路不变。

## [v3.4.25] - 2026-12-20T06:26:17+08:00

冻结 EXP-0001 至 EXP-0038 的有效配置指纹。保留七次 RUN 的成绩、代码提交和压缩包校验信息，宿主脚本验证独立标识。

## [v3.4.24] - 2026-12-20T06:25:09+08:00

按 RUN 编号校验和压缩逐题结果，导出不含题目文本的精简成绩，拒绝覆盖已有档案。

## [v3.4.23] - 2026-12-20T06:24:38+08:00

评测运行器单测固定 Git 标识，避免其他测试改写进程环境后影响元数据采集。正式运行仍读取实际提交。

## [v3.4.22] - 2026-12-20T06:23:31+08:00

新增 EXP-0035 至 EXP-0038，固定英文会话 BM25 排名，对照截取与展开方式。单列有完整轮次标注的题，避免仅凭会话 ID 高估证据可见性。

## [v3.4.21] - 2026-12-20T06:20:21+08:00

统一离线评测入口，逐题隔离状态，校验数据版本，记录完整配置、检索与注入分数、运行耗时和不覆盖的结果清单。

## [v3.4.20] - 2026-12-20T06:19:14+08:00

接入 EXP-0026 至 EXP-0034 的可见证据投影。模型摘要与向量使用显式提供器，离线 LSA、原句摘录和一跳扩展单列实验。

## [v3.4.19] - 2026-12-20T02:21:56+08:00

支持 EXP-0018 至 EXP-0022 离线回放宿主检索决策，脚本替身仅验证流程，不计入真实宿主结果。

## [v3.4.18] - 2026-12-20T02:22:00+08:00

新增 EXP-0033、EXP-0034 对照，分别验证完整原句摘录和基于显式链接、状态键、实体的一跳扩展。

## [v3.4.17] - 2026-12-20T02:21:54+08:00

为 EXP-0031 与 EXP-0032 提供离线 TF-IDF 与截断 LSA 向量。每次只用当前可见会话拟合词表、词权重和投影，查询不参与拟合。

## [v3.4.16] - 2026-12-20T02:21:01+08:00

在独立实验引擎中按时间、角色、有效期和版本筛选证据，支持切换存储、触发与上下文预算。

## [v3.4.15] - 2026-12-20T02:20:29+08:00

加入 100 道合成中文记忆开发题和标注校验，区分无需检索和检索后无证据。遗忘题以到期模拟失效。

## [v3.4.14] - 2026-12-20T02:20:00+08:00

支持校验并读取 LongMemEval S、LoCoMo10，分开评估会话检索、证据注入、触发与禁用记录泄漏。

## [v3.4.13] - 2026-12-20T02:19:52+08:00

新增会话检索对照实验，覆盖最近会话、生产 Recall、英文词法排序、中文二元组与时间过滤，以及可注入的向量余弦检索和 RRF 融合。

## [v3.4.12] - 2026-12-20T02:16:23+08:00

登记 EXP-0001 至 EXP-0030，分离评测标注、检索输入和运行结果。

## [v3.4.11] - 2026-12-19T15:53:20+08:00

将本地开发笔记与测试草稿目录 `docs/scripts/` 加入 Git 忽略规则。

## [v3.4.10] - 2026-12-09T18:58+08:00

**票板（PATCH）**：Q17 验收纪律 + G1 三种数据 CQRS 票 + 代码死指针清理登记（grilling R6 裁决）；无代码改动。

### Added

- 票板 G 线 G1（proposed）：三种数据 CQRS 后端（ADR-0007/0008；Q15/B3 裁决）——写侧事件、读侧类型化投影 + 资产清单 + FTS5；接口契约 = DB schema + 命令/查询接口，供组员分支消费；先 spec 后实现。
- 票板验收纪律（Q17 最终裁决）：性能临场分析，不建开销台账，spec 不写性能指标，验收不强制附性能证据。
- 票板后续候选：代码注释死指针清理（providers.py:288/568 引已删除文档），并入 Q6 小债批次（Q20 批C）。

### Changed

- 票板状态：追加数据架构开票记录；分发形态矛盾由 ADR-0008 解除（发行音色入 assets/timbre-packs/）。

## [v3.4.9] - 2026-12-09T18:57+08:00

**隐私决策（PATCH）**：ADR-0009 登记（grilling Q19 裁决）；无代码改动。

### Added

- ADR-0009：音频默认不出本机、不存音频；显式 opt-in 例外仅限音色注册/云语音档/电话形态，逐次告知；文字出机规则不变；知识原件云解析须独立 opt-in（本地转换为默认路径）。

### Changed

- README 隐私承诺行按 ADR-0009 细化；文档地图新增行 9（后续行顺延）；AGENTS.md、docs/agents/domain.md ADR 指针：范围 0001–0009，续号 0010。

## [v3.4.8] - 2026-12-09T18:58+08:00

**数据载体（PATCH）**：ADR-0008 登记（grilling Q15 裁决）；无代码改动。

### Added

- ADR-0008：三类数据载体总方案=单文件 events.db（原始事件 + 类型化知识投影 + 资产清单 + FTS5）+ `data/` 大文件原件 + `assets/timbre-packs/` 发行音色包；三道闸：事实知识会话边界自动抽取（可查看/纠错/删除）、规范性改动走候选确认、知识层可从事件全量重建；向量检索须 sqlite-vec + 新 ADR；入仓音色须权利清理。

### Changed

- README 文档地图（新增行 8，后续行顺延）、AGENTS.md、docs/agents/domain.md ADR 指针：范围 0001–0008，续号 0009。

## [v3.4.7] - 2026-12-09T18:55+08:00

**文档收缩 + 合并（PATCH）**：Q20 批B（称重审计，开发者批准）；无代码改动；规定 0 原文未动。

### Changed

- GLOSSARY：8 词条（Implicit Signal / Template / 受控演示 / 演示口令 / 免费额度 / BYOK / 审计 / 差距优先）去数值与实现细节，留词义 + Avoid + 指针；数值权威归 ADR-0004/0006，契约归 spec。
- user-signals：删被代码证伪的现状段与按钮表「现状」列；分类器边界、候选晋升、显式/隐式阈值分工指针化 ADR-0002/0004。
- conditioning / llm-providers / tts-gsv：问题节标「立项时点」；conditioning Recall 时间字段指回 ADR-0003；llm-providers usage 显示规则指回 user-signals。
- deployment-demo：数值默认 / fail-fast / 日界 / 审计白名单 / BYOK 合规理由以 ADR-0006 为唯一权威，默认值表指针化；状态面板删现状句。
- tickets：删票面详情、各线详情与碰撞面（过程沉积，git 可追溯）；里程碑验收指针化 spec；已知偏差去重（额度口径 / BYOK 驻留 / 内存态 / 失败策略归 ADR-0006）。
- AGENTS：文档地图、变更记录、历史版本线三处复述指针化；票板指针改指 domain.md。
- domain.md：ADR 枚举改范围式；版本线复述指针化；治理重抄句合并，保留独有增量（需求方批准、票 ID 永不重排）。
- README：地图票板 / CHANGELOG 描述同步；脚注合并。

### Removed

- docs/agents/issue-tracker.md：独有内容（.scratch 不承载 durable 决策）并入 domain.md 票板行。

## [v3.4.6] - 2026-12-09T18:53+08:00

**文档事实修正（PATCH）**：Q20 批A（称重审计 .scratch/docs-weighing-20261209.md，开发者批准）；无代码改动。

### Fixed

- README 文档地图与票板首行：「M2 均已完成」改「已交付；M2 范围重开讨论中」，与票板 v3.4.1 重开登记对齐。
- 密钥管理界面「接管」断链修正：llm-providers Out of scope 改「无人接管，缺口见票板后续候选」；deployment-demo 删「本 spec 接管该范围」声明，改「只提供 BYOK 单次输入，不接管密钥管理」。与 ADR-0006（v1 明确 out of scope）、票板 v3.4.2 缺口登记四方对齐。

## [v3.4.5] - 2026-12-09T19:05+08:00

**术语（PATCH）**：Character/形象/资产清单入 GLOSSARY（开发者接收提案）；无代码改动。

### Added

- GLOSSARY「Character（角色）」：形象×音色×性格变体包，Persona=其性格变体的文本投影；「形象」：Character 的视觉呈现（"模型"保留给 LLM/TTS）；「资产清单」：大文件登记表（DB 存行、文件系统存文件）。

### Changed

- GLOSSARY Mode 词条 _Avoid_ 移除"角色"（该词归 Character）；Persona 词条补 Character 投影关系。

## [v3.4.4] - 2026-12-09T18:35+08:00

**文档（PATCH）**：ADR-0007 登记（数据架构借 OpenViking 范式自实现）；无代码改动。

### Added

- ADR-0007：借 OpenViking 分类语义与管道形状自实现；载体保持单文件 SQLite，不引常驻服务、不拷代码；注入升级分层（L0 常驻/L1L2 检索），Compile/Recall 双读路径保留；知识层为可重建投影。

### Changed

- README 文档地图、docs/agents/domain.md、AGENTS.md ADR 指针：范围更新为 0001–0007，续号 0008。

## [v3.4.3] - 2026-12-09T15:35+08:00

**票板（PATCH）**：登记开发者标记的两项未验收；无代码改动。

### Changed

- 票板未验证项：尾注六按钮的及时正向反馈体验；分类器对 Persona（性格）定制的效果（golden set 已验证的是 Policy 类纠正）。

## [v3.4.2] - 2026-12-09T13:55+08:00

**票板（PATCH）**：登记用户配置模块 spec 缺口；无代码改动。

### Changed

- 票板后续候选：用户配置模块（密钥管理/云账号登录/音色与模型选择 UI）尚未形成完整 spec；云账号登录与云音色注册适配本轮不实现（grilling Q16 裁决）。

## [v3.4.1] - 2026-12-09T01:35+08:00

**治理原则 + M2 范围重开（PATCH）**：写入两条同等重要的治理原则；票板重开 M2 范围；无代码改动。

### Added

- AGENTS.md「原则：Mind the gap（差距优先）」：现状皆可改（从 intent 出发、依据事实判断）；优先级 = 理想与现实差距的降序；agent 供料（grilling 讨论理想、可视化现状、复述 intent 以明确不变量）；差距的直观感受与排序权在开发者。
- GLOSSARY「差距优先（mind the gap）」词条。

### Changed

- AGENTS.md「文档取舍原则」节更名为「原则：Less is more（文档取舍）」，三条 bullet 原文保留；ADR 指针行修正为 0001–0006、续号 0007。规定 0 原文未动。
- 票板：M2 范围重开（受控演示已交付，理想 M2 未完结；定制/数据架构/音色扩展 grilling 讨论中，未开票）；登记可预知冲突：预置音色资产在 `data/`（gitignored）与随仓分发矛盾，分发形态待数据架构决策。

## [v3.4.0] - 2026-12-08T18:45+08:00

**受控演示（MINOR）**：M2 六票（D1–D3 / F1–F3）实现并合入 `main`——口令会话、单 IP
限流、部署者 key 的全局日 token 预算、超额 BYOK（服务器按请求中转、不落盘）、
JSONL 审计；前端补登录/额度/BYOK 入口、版本回滚面板与常驻服务状态。受控演示
**不是**公网生产形态（账号/备案/内容审查仍 out of scope）。

### Added

- `deploy.py`：`data/deploy.json` 配置（缺失 = 演示模式关闭；坏配置/空口令启动期
  `DeployConfigError` fail-fast）、口令会话（HttpOnly + SameSite=Lax Cookie，12h TTL，
  `hmac.compare_digest`）、单 IP 固定窗口限流（默认 60 次/分钟）、按日 token 免费额度
  （默认 200000，日界 00:00 Asia/Shanghai）、BYOK 可用模板判断、JSONL 审计
  （7 字段白名单、5 MiB 滚动保留一份 `.1`）、状态快照（用量/剩余/限流窗口/今日被限流
  与 BYOK 次数/可用模板/审计开关）。
- HTTP：`POST /api/deploy/login`、`POST /api/deploy/logout`、`GET /api/deploy/status`；
  演示模式开启时除登录外的 `/api/*` 未登录即 401 `DeployAuthRequired`（静态页仍可开）。
- 免费额度：超预算 402 `DeployQuotaExceeded`（含预算/已用/重置时间）；BYOK 放行且不扣
  免费池。限流：超限 429 `DeployRateLimited` + `Retry-After`。审计：每个过门 `/api/*`
  请求一行 `ts/ip/template/model/usage/byok/duration_ms`，不记正文/key。
- BYOK：`POST /api/chat` 可选 `byok_key`（仅 DeepSeek）；本请求内所有模型调用（回答、
  情绪分类、晋升/隐式分类）共用同一用户 key provider，用后即弃；不落盘、不缓存、不进
  日志/审计/响应；非 DeepSeek 模板 → 400 `DeployBYOKUnsupported`。
- 前端（`static/`）：登录遮罩（错口令提示、过期重登、原请求自动重试）、演示状态 chip
  （额度百分比/自带 key/限流剩余/今日被限流与 BYOK 次数）、402 BYOK 弹窗（模板不支持时
  不给输入）与自动重试、429 倒计时；「版本与规约」面板（Persona 摘要、Policy 单条开关、
  版本历史、回退到上一版/指定版本、`GET /api/versions/<id>` 详情）；侧栏常驻状态行 +
  服务状态面板（TTS running/degraded/disabled 三态、GSV 状态、ASR、LLM、存储）。
- 文档：`deploy.example.json`（空口令模板，原样复制即启动报错）；ADR-0006（受控演示
  默认值与 BYOK 透传形态）；GLOSSARY 新增「受控演示 / 演示口令 / 免费额度 / BYOK / 审计」；
  `docs/spec/deployment-demo.md` 补「默认值（M2 落地）」表与状态字段。
- 测试：`tests/test_deploy_auth.py`、`test_deploy_quota.py`、`test_byok.py`、
  `test_deploy_ratelimit.py`、`test_deploy_audit.py`（+128 passed / +79 subtests）。

### Changed

- `server.py`：`/api/*` 鉴权/限流门（`_deploy_gate`）、部署三路由、`_chat_post` 的
  BYOK/额度/审计接线、`_json`/`_file` 审计落行；`main()` 部署配置 fail-fast。
- `voice_app.py`：`chat(byok_key=)` / `_regenerate_turn(byok_key=)`，`_llm_for` 让一个
  请求内共用同一 provider；组合根注入 `byok_llm_factory`（请求结束即丢）。
- `providers.py`：新增 `build_byok_llm()`（薄工厂，仅 DeepSeek，不进全局 getter）。
- `paths.py`：新增 `DEPLOY_CONFIG`。
- 票板：M2 六票标 done 并登记验收证据、已知偏差、未验证项与后续候选。

### Fixed

- 代码评审（Standards/Spec 双轴）修复：补 US4「今日被限流次数 / BYOK 使用次数」；
  BYOK 请求的分类调用改用同一用户 key（不再耗部署者 key）；示例配置空口令 fail-fast；
  请求期配置异常返回 500 而非断连；去掉 `.scratch` 契约引用与死参数/死字段；F1 BYOK
  文案与 402 模板判断；F2 消费版本详情接口；F3「常驻」补侧栏状态行；F 线重复 helper 收敛。

### 校验

- 全量测试：**940 passed / 4 skipped / 369 subtests**（`v3.3.1` 基线 812/4/290；
  `pytest tests audio/tests tts/tests -q -p no:cacheprovider`）。
- 前端：三套 headless Chrome CDP（fixture 后端）F1 32 / F2 18 / F3 18 checks 全绿，
  0 JS 异常；`node --check static/app.js` 与既有 node 测试通过。
- 演示模式关闭（无 `data/deploy.json`）时既有端点行为逐字不变，由 `test_deploy_auth.py`
  锁定；真实模型/真实 BYOK/公网形态未验证，见 `docs/tickets.md`「未验证项」。

## [v3.3.1] - 2026-12-08T13:52+08:00

**事件迁移幂等修复（PATCH）**：修复「重启后迁移回填把已 live 落盘的消息重复计入事件流」的缺陷——表现为 timeline/Recall 里同一条消息出现两次、事件计数虚高。

### Fixed

- `events.migrate_legacy_store()` 去重升级：先按「新稳定键 `msg:<会话>:<下标>` / 旧版 `migrate:<会话>:<下标>`」跳过，再按 `(role, text, occurred_at)` 内容匹配已有事件；旧库里没有 external_key 的 live 事件不再被重复回填。
- live 消息写入带稳定幂等键：`voice_app._persist` 在 `store.append_turns` 后用消息下标写 `msg:<会话>:<下标>`（与迁移回填同形状，重启不再重复）；重新生成被替换的消息**不写键**（该下标已被原消息键占用，迁移遇到已存在键会跳过；旧/新回答都保留在只追加事件流里，属已登记限制）。
- 新增回归测试：`tests/test_events.py::MigrationLiveDedupTests`（4 项：有键 live 不重复、旧库无键 live 按内容去重、部分缺失只补缺、旧 `migrate:` 键仍幂等）+ VoiceApp「聊天 → 模拟重启迁移不重复」1 项。

### 校验

- 全量测试：**812 passed / 4 skipped / 290 subtests**（v3.3.0 基线 807，+5 回归测试）。
- 本地库修复（部署动作）：删除 `data/events.db` 后由迁移从 JSON 重建（2 会话 × 6 消息 = 12 事件），连续两次重启验证 `appended=0`、timeline 不重复；旧库中的 2 条 signal / 1 条 candidate 按既定取舍丢弃（JSON 会话是事实源，学习数据可再产生）。

## [v3.3.0] - 2026-12-08T12:55:04+08:00

**单一变更记录与受控演示立项（MINOR）**：仓库收敛为一份变更记录并统一续用 `v` 版本线（ADR-0005）；旧声纹页退役；M2「受控演示」spec 与第一批 D/F 票立项（本轮只立不做）。

### Added

- `docs/spec/deployment-demo.md`（M2）：受控演示部署——口令会话、单 IP 限流、全局日 token 预算（部署者 key 免费池）、超额 BYOK（服务器中转、不落盘）、JSONL 审计、非公网生产声明；接管 `llm-providers.md` 的「密钥管理界面」v2 范围。
- 票板 M2 里程碑与第一批票：`D1` 口令鉴权、`D2` 免费额度与 BYOK、`D3` 限流与审计、`F1` 登录/BYOK/额度前端、`F2` 版本/回滚 UI、`F3` 服务状态面板（均 `proposed`）。

### Changed

- 变更记录收敛：`docs/CHANGELOG.md` 退役删除，其 v3.x 正式条目原样搬入本文件历史区；旧文档区 48 版历史随文件删除（git subtree 与 `v0.1.0–v2.4.3` tag 可追溯）。版本线统一并续号：v3.3.0 起为唯一发布线；`w0.x` 降为 Web 应用历史线（冻结）；提交标记统一 `[vX.Y.Z]`。
- 历史区清理：删除两个 `## [Unreleased]` 区块（ADR-0013/14/15 与 w0.8 工作）、删除与 v3.2.0 重复的 `w0.9`、删除指向已删文档的引用；w0.8 保留一行缺口说明（无 tag，变更以 git log 为准）。
- 文档指针同步：AGENTS「两条版本线不合并」改为「单一变更记录与统一版本线」；README 文档地图合并两份 CHANGELOG 并加入 ADR-0005 / deployment-demo；`docs/agents/domain.md` 增加变更记录行、ADR 续号改为 0006。

### Removed

- `/voice` 与 `/voice.html` 退役：302 到主应用；删除 `static/voice.html`（w0.4 遗留，页脚/说明与现状脱节）；新增 `tests/test_legacy_routes.py` 锁定重定向与文件删除。
- 指向已删文档的死链引用（`docs/impl/*`、`docs/system/*`、`00-spec` 等）与未归档的 `## [Unreleased]` 区块。

### 校验

- 全量测试 `pytest tests audio/tests tts/tests`：**807 passed / 4 skipped / 290 subtests**（v3.2.1 基线 804，+3 新增路由测试）。
- 文档链接检查：README/AGENTS/domain 无指向 `docs/CHANGELOG.md` 的活链接；下一 ADR 号为 0006。

---

**历史区（已冻结）· v 线（规范线，2026-12-07–2026-12-08；原样搬自已退役的 `docs/CHANGELOG.md`）**

## [v3.2.1] - 2026-12-08T12:10+08:00

**定制音色方法文档归位（PATCH）**：把「GPT-SoVITS 参考音频 → 定制音色」的操作方法写进现有 `tts/README.md`（不新建事实区），spec 只保留契约并指向它；同时更新「真 GSV 音色未验收」的过期表述（真机链路已验收，音色相似度仍取决于素材）。

| 类型 | 变更点 | 关联 ID |
| --- | --- | --- |
| docs/tts | `tts/README.md` 新增「定制音色（GPT-SoVITS 参考音频）」：素材要求、逐字稿、存放位置、配置、生效与验证、无参考音频时的临时方案；更新已知限制与验收状态 | B2、B3 |
| docs/spec | `docs/spec/tts-gsv.md` 参考音频条目加操作文档指针（契约不变） | B2 |

校验：纯文档改动，代码与配置未动。

## [v3.2.0] - 2026-12-08T02:40+08:00

**M1 实现落地（MINOR）**：15 票（A1–A7、B1–B3、C1–C2、S1–S3）按任务图逐票实现并合入集成分支 `m1-integration`，票板状态全部 `proposed → done`；代码评审（Standards/Spec 双轴）后的收尾修复（`8a166fa`）合入。本次新增 ADR-0003、ADR-0004 记录实现期形成的新决策；spec 正文与既有 ADR 结论不改。

| 类型 | 变更点 | 关联 ID |
| --- | --- | --- |
| docs/adr | 新增 0003：单文件 SQLite 事件库承载 CQRS 写侧与投影，旧 JSON 会话保留为迁移源与展示存储；事件追加失败不阻断对话、不做自动对账 | ADR-0003 |
| docs/adr | 新增 0004：对话文本的纠正语句记为隐式信号；同一 facet ≥2 次独立信号后，在下一轮开始前作为「判断器认定」边界晋升；规则文本必须是可执行祈使句 | ADR-0004 |
| docs/tickets | 15 票 `proposed → done`，登记逐票合入提交、验收证据、已知偏差、未验证项与后续候选 | A1–A7、B1–B3、C1–C2、S1–S3 |

校验：全量测试 804 passed / 4 skipped / 290 subtests（两遍一致）；`node --check static/app.js` 通过。最终端到端验收（2026-12-08，真实 DeepSeek + 真实 Web 服务 + 真机 GSV + headless Chrome）：
- 学习回路：连说「别用列表」→ 轮 3 起前缀出现新 Policy、回复无列表；无纠正短语的纯提问仍无列表（证明来自编译前缀）；新进程同库重启后规则仍在。长度纠正：基线 1248.7 → 733.3 字符（0.587）。
- Recall：问「我上次说过要交什么」→ 回答含「周报」，`tool_rounds=1`。
- 真实 `server.py`：1124ms 就绪，`/api/health` 显示降级（SAPI/GSV disabled），真实 DeepSeek 一轮对话 200；退出无残留。
- 真机 GSV v5：外部服务 22.95s 就绪、48kHz/mono/16bit 合法 WAV；关掉后降级链路 + 文字不丢。
- UI（fixture + CDP）：六按钮/属性纠正弹窗/额度两态/就地重新生成（刷新后不重复）/降级提示。
未验证：用户真实参考音频与音色（未提供）、真 SAPI 出声（本机音频驱动不可用，仅验降级链路）、openai/qwen/glm/claude 真实厂商（无 key）、强杀 TerminateProcess 的 GSV 孤儿（Windows 已知限制）、GSV supervisor 在本会话沙箱内的 spawn（沙箱伪影，B3 实现期真机已验证 26.2s 就绪）。细节与逐项证据见 `docs/tickets.md`。

## [v3.1.0] - 2026-12-07T23:59+08:00

**开源记忆系统调研采纳（MINOR）**：13 个开源记忆/上下文/蒸馏项目对照调研（证据与勘误在 `.scratch/oss-memory-survey-20261207/`，gitignored）后，scoped grill 7 问全票通过：采纳三项不改既有决策的强化 + 一处载体事实修正。向量检索（含 sqlite-vec 路线）/自动进化/Correction 即时生效停放 v2，未开新 ADR；外部验证不引证进 ADR/spec。

| 类型 | 变更点 | 关联 ID |
| --- | --- | --- |
| docs/tickets | A1 增 day-zero 回填：迁移时把 store.py 既有 JSON 会话历史一次性全量回填为事件（source=migration，不过滤），投影整表重建，验收含取回迁移前旧消息；A3 增前缀缓存软目标：消息排布尽量复用稳定前缀（system + Persona/Policy 快照），命中非契约、以 C2 归一化字段为准 | A1、A3 |
| docs/spec | conditioning.md 测试决策新增一行：golden set 含封存的用户真实纠正，晋升验收做带/不带注入双盲对比、结果如实登记；封存考题存 data/（gitignored），不进 git | — |
| docs/readme | 许可理由改挂依赖链：piper-tts>=1.8.0 解析到 GPL-3.0-or-later（PyPI 官方元数据，2026-12-07 核实）+ engine.py 实际 import + 打包分发即衍生作品；替换原「上游采用 GPL-3.0」循环引证，其余许可声明不动 | — |

校验：纯文档改动，代码未动；ADR-0001/0002 与 conditioning out-of-scope 条款未变。

---

## [v3.0.0] - 2026-12-07T20:42+08:00

**文档体系换代（MAJOR）**：旧两区体系（`docs/impl/` + `docs/system/`）整体退役，`docs/` 统一到 handoff（2026-12-07）新体系。本次规范化的内容权威为该 handoff 与用户逐条审批裁决；旧文档删除经用户批准（默认删除政策：含中等偏下有用文档；现状以代码为唯一事实依据）。

| 类型 | 变更点 | 关联 ID |
| --- | --- | --- |
| docs/meta | AGENTS.md 换血：规定 1（不读本地其他仓库，路径 D:\VoxDesk）+ 文档取舍原则 + 文档地图指针；零注释规定抛弃，代码注释不碰 | — |
| docs/ref | 根 GLOSSARY.md 为唯一术语表：标题修正，16 产品术语原样，扩容 7 个实际使用的工程词（ASR/TTS/WAV/LLM/seam/adapter/内部 seam） | — |
| docs/adr | docs/adr/0001、0002 为唯一活线，续号 0003；旧两套 ADR（规范区 ADR-0001…0011、实现区 ADR-0001…0015）与 INDEX.md 删除，高价值理由提取入 spec | ADR-0001、ADR-0002 |
| docs/spec | 选择性合并：原实现 ADR-0012 循环否决表 → llm-providers.md；原实现 ADR-0010 偏好检索实测 + date=事件日 + 无命中诚实性 → conditioning.md；隐私边界/非目标/许可要点/四层 Intent → README.md | — |
| docs/spec | 载体事实修正：三处"197 条"门槛改"既有测试保持绿"（197 为 D:\voxdesk-codebase 基线，本仓无实测支撑）；四处漂移行号删除留位置名；tts-gsv.md 删"Piper 模型文件在仓里不存在"错误分句 | — |
| docs/tickets | G1 票与共享门节删除，docs/design/comment-free-merges.md 整份删除（零注释前提在本仓不成立）；新登记 S1 路径穿越+bool 强转（高优先）/S2 SSRF/S3 DSML 泄漏，均 proposed、不阻塞 A/B/C | S1、S2、S3 |
| docs/meta | 统一规范版本线建立（本文件）；旧 docs/system/CHANGELOG.md 的 48 版本/237 CHG 历史原样迁于下方（含索引表 L15 坏行，证据不改写） | CHG-0001…CHG-0237 |
| chore | .gitattributes 定死行尾 LF + 二进制例外；根 .gitignore 补 7 条未覆盖条目（*.db/*.sqlite3/venv//logs//recordings//两个调研目录） | — |
| docs | 27 份旧文档删除（impl 14 + system 13）；docs/agents/domain.md、issue-tracker.md 改写为指针 | — |

校验：纯文档改动；renormalize 零内容 diff（git diff --ignore-cr-at-eol 仅 .gitattributes）；代码内容未动（仅行尾）；新体系链接扫描无悬空。已知问题：沙箱完整性标签伪影（.git/data 缺低完整性标签）曾阻塞 git 写入与测试，已按诊断脚本修复 .git 权限并切完全权限会话；本仓全量测试基线未验证（audio/tests 15 绿，2026-12-07）。

---

**历史区（已冻结）· w 线（VoxDesk-Web 应用线，2026-10–2026-11；原样保留）**

> 说明：`w0.8`（2026-11-19–12-06）工作未建立独立区块且无 tag，变更以 git log 为准；`w0.9`（M1 代码线）与 v3.2.0 重复，已按 ADR-0005 删除。
> 失效引用清理（2026-12-08）：删除 3 行指向已删文档/ADR 的引用（`docs/system/...ADR-0011`、`docs/impl` 迁移说明、`00-spec` 目录树），并去掉 2 行中的失效路径；其余原文未改写。

## [w0.7] - 2026-11-12

### Added

- **系统文档并入本仓**：文档区以 `git subtree` 引入（保留文档历史），形成「一个仓两个区」
- 根 `README.md` 增加 Intent 段（两入口 · 一脑子 · 三出口）与两区说明

### Changed

- 根 `AGENTS.md` 改为「一个仓两个区」：代码行为以根文件为准，文档格式以文档区规约为准
- `REQ-C-001` 由"只交付架构与图"改为"**文档区**只交付架构与图"

### Removed

- `demo.mp4`（33MB 演示视频）从工作区与索引移除；历史仍在，需要时从历史取

## [w0.6] - 2026-11-06

### Added

- 浏览器语音对话：文字 / F2 麦克风 / F3 桌面音频
- Paraformer ASR、DeepSeek `deepseek-flash`、Piper TTS
- 多轮会话、JSON 存储、30/100/1MB 上限与归档
- `web_search` / `web_fetch` 工具与来源
- 通用 / 陪伴模式
- 陪伴像素表情：默认 / 合作愉快 / ??? / 对不起
- 表情改为提取白色像素、主题色点阵
- 陪伴语气分类（DeepSeek，positive/neutral/negative）
- `/voice` 声纹可视化

### Changed

- F3 从“按住”改为“按一下开始、再按一下停止”
- README 增加文档顺序、Agent 规则、正常开发说明

### Known issues

- 时间问题约 18s；无流式/打断
- 桌面音频兼容性未全矩阵验证
- 单用户、无鉴权
- `web_fetch` SSRF 防护不完整
- 无自动化测试 / CI / 依赖锁文件

## 更早版本

- w0.5：合并语音链路、通用/陪伴、存储、联网
- w0.4：希尔伯特阶数扩展 + 伪残影
- w0.3：声纹可视化
- w0.2：并发/预热与文档体系
- w0.1：文字 → DeepSeek → Piper → 浏览器播放

