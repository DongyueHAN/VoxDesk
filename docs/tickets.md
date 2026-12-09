# 票板

三条线并行开发，按票任务图逐票实现并合入集成分支；每张票一个干净窗口，交付前必须**既有测试保持绿**。M1（A/B/C/S 15 票）与 M2（D1–D3、F1–F3 6 票，受控演示）均已交付并合入 `main`（v3.4.0）；M2 范围重开讨论中（见「状态」节）。

## M1 里程碑验收

对它连说三次"别用列表"，第三轮起回答不再用列表；重启进程后规矩仍在；对一条回答点「不喜欢」并选"太长"，同类问题的回答变短；问它"我上次说过什么"，它调用回忆工具并答对。同期 TTS 默认走 GPT-SoVITS 的参考音色，**把它关掉之后对话仍然可用**（回落系统音色）。

## M2 里程碑验收（受控演示）

按 `docs/spec/deployment-demo.md`：未登录访客调 `/api/*` 被拒；凭演示口令登录后可用；免费额度（部署者 key）耗尽时页面提示填写自己的 API key，填写后对话恢复且 key 不落盘/不进浏览器存储/不进日志；部署者可见今日用量、剩余额度与被限流次数；版本列表/一键回退/编规约停用可在界面操作；TTS 引擎与降级状态在界面可见。公网生产级（账号/备案/内容审查）不在 M2。

## 票面

| ID | 标题 | 线 | 阻塞边 | 主要触碰 |
|---|---|---|---|---|
| A1 | 事件日志与投影 | A | — | 新 events 模块、`voice_app.py` 落事件 |
| A2 | 尾注信号面 | A | A1、C2（软） | `static/app.js`、`static/app.css`、`server.py` 路由、新 signals 模块 |
| A3 | 分类器 | A | A2 | 新 classifier 模块、`llm.py` 窄调用 |
| A4 | 晋升与版本 | A | A3 | 新 promote 模块、`server.py` 路由、`voice_app.py` 边界钩子 |
| A5 | 编译注入 | A | A4（软） | `prompts.py`、`voice_app._build_messages` |
| A6 | 回忆工具 | A | A1 | `prompts.py` 工具声明、新 recall 模块 |
| A7 | 技能库 | A | A5 | 新 skills 模块、`prompts.py` 索引 |
| B1 | HttpEngine 适配器 | B | — | 新 `tts/.../http_engine.py`、`tts/.../__init__.py`、`tests/test_tts_seam.py` |
| B2 | 引擎选择与配置 | B | B1 | 新 config 模块、`server.py` 引擎构造行 |
| B3 | 托管与降级 | B | B2 | 新 supervisor 模块、`server.py main()`、`voice_app.warmup` |
| C1 | 模板注册与密钥解析 | C | — | `llm.py` 工厂区、新 templates 数据、`providers.py` 工厂 |
| C2 | usage 归一化与落库 | C | C1 | `llm.py` 响应解析、`voice_app.py` 落库字段、`store.py` 字段 |
| S1 | 路径穿越与 bool 强转修复 | S | — | `server.py` 静态路由与参数解析 |
| S2 | SSRF 校验补全 | S | — | `search.py` fetch 校验 |
| S3 | DSML 标记泄漏健壮性 | S | — | `providers.py` 工具循环、`llm.py` 响应解析 |
| D1 | 部署口令鉴权与会话 | D | — | 新 deploy 模块、`server.py` 鉴权层 |
| D2 | 免费额度与超限 BYOK | D | D1 | deploy 模块、`providers.py` 请求路径、新 BYOK 弹窗接口 |
| D3 | 限流与 JSONL 审计 | D | D1 | deploy 模块、`server.py` 分发层 |
| F1 | 登录 / BYOK / 额度前端 | F | D1、D2 | `static/app.js`、`static/app.html`、`static/app.css` |
| F2 | 版本 / 回滚 / 当前状态 UI | F | — | `static/app.js`、`static/app.css`（复用 A4 已有 API） |
| F3 | 服务状态面板 | F | — | `static/app.js`（复用 `/api/health` B3 字段） |

## A 线

**A1 事件日志与投影**：每轮对话消息追加为事件，投影出时间线与全文索引；迁移时把 `store.py` 既有 JSON 会话历史一次性全量回填为事件（标记 `source=migration`，不过滤），投影从事件整表重建。验收：能按关键词与时间取回指定消息，含迁移前的旧消息。这是 A6 的数据基础，也是第一张不依赖任何 UI 的票。

**A2 尾注信号面**：把现有 `msg-tools` 从「复制 / 重播」扩展到六个按钮，删掉分享；「不喜欢」弹出属性纠正窗口，属性**多选**，一个都没选但有文本时由分类器猜一个或多个属性；点击写入信号事件；额度按钮显示 tokens，缓存命中仅在归一化字段存在时显示（软依赖 C2，可先只显 tokens）。验收：点一次「不喜欢」并选属性，能在库里查到一条带属性的事件。

**A3 分类器**：信号事件 → 候选（属性、目标子系统、建议文本、置信度）。它只做分类，不做评审。消息排布尽量复用稳定前缀（system + Persona/Policy 快照），信号事件与分类指令放尾部，以命中厂商前缀缓存；命中是软目标不是契约，以 C2 归一化字段为准。验收：一条"别用列表"的事件产出目标为 Policy 的候选。

**A4 晋升与版本**：在会话边界晋升，产出可回退的快照与 diff，每条 Policy 可单独停用，回退只能由用户发起。验收：晋升后注入文本含新规则，回退后不含。

**A5 编译注入**：把 `current` 拼成 system 前缀并真正接进聊天路径；`mode` 映射到 Persona 卡。验收：golden set 里"别用列表"那条断言由红转绿。

**A6 回忆工具**：把检索做成 `recall(query)` 工具，另提供每轮注入的开关。验收：问"我上次说过什么"时工具被调用且答对。

**A7 技能库**：技能索引常驻、正文按需取用。验收：新增一个技能文件后，模型能按需取到它的正文。

## B 线

**B1 HttpEngine 适配器**：实现 `synth(text, out_path)`，调用 `POST /tts` 取回 wav；采样率由引擎自报，同步放宽 22050 的断言。验收：假 HTTP 服务下产出有效 wav，且调用方未 import 具体引擎。

**B2 引擎选择与配置**：`make_engine` 增 `http` 分支与配置项（地址、参考音频、提示文本、超时），权重钉死 v5 三个绝对路径（见 spec），`server.py` 引擎构造行从配置读，SAPI 与 Piper 保留。验收：改配置即可在三后端间切换。

**B3 托管与降级**：主程序拉起独立运行时、健康检查、崩溃重启、退出清理；预热失败不阻塞启动并回落 SAPI。验收：把外部服务关掉，Web 仍能启动并完成一轮对话。

## C 线

**C1 模板注册与密钥解析**：五个模板（openai / claude / qwen / deepseek / glm）作为数据注册；OpenAI 兼容族共用一套实现，claude 独立 adapter；key 走 `.env`，当前选择走配置。验收：假 HTTP 下五个模板各完成一轮对话且请求形状正确；DeepSeek 默认路径逐字不变。

**C2 usage 归一化与落库**：响应 usage 归一化为 tokens 三键加可选 `cache_hit_tokens`，字段缺失不产出该键；归一化结果落进会话消息字段。验收：带缓存字段的假响应落库后可读到 `cache_hit_tokens`，不带的读不到；A2 的额度按钮据此显隐。

## S 安全票

登记来源：旧 `docs/impl/API.md` §8 与 `SECURITY.md` §4 的实测缺口（2026-12-07 审计；原件已随本次规范化删除，证据见 git 历史基线 `4f8c632`）。全部 `proposed`，不阻塞 A/B/C 线。

**S1 路径穿越与 bool 强转修复（高优先）**：`/static/*` 路径穿越实测可利用，能经 HTTP 读到 `.env` 与 `data/`；查询参数 `bool("false")` 判真。验收：穿越请求被拒且读不到静态目录外文件；`"false"` 解析为假。触碰 `server.py` 路由分发区，与 A 线碰撞，后开工的线 rebase。

**S2 SSRF 校验补全**：`web_fetch` 现有校验仅 scheme/@/长度；须补五条——解析后校验全部 A/AAAA 记录、禁私网/回环/链路本地、重定向重新校验、限响应体与超时、只允许公网 http/https。验收：五条各有反例测试（私网 IP、重定向到私网、DNS rebinding 形状）。

**S3 DSML 标记泄漏健壮性**：3 轮工具预算耗尽强制无工具末轮时，DeepSeek 输出的 DSML 标记泄漏进 content（旧 PITFALLS #55 登记的已知缺陷）。验收：预算耗尽形状下 content 不再出现标记。触碰 `providers.py` 循环区，与 C 线碰撞，后开工的线 rebase。

## 碰撞面

两条线都会碰 `server.py` 与 `voice_app.py`。分工约定：

- A 线只改 `server.py` 的**路由分发区**、`voice_app.py` 的 `_build_messages` 与消息落库处。
- B 线只改 `server.py` 的**引擎构造区**（`make_engine` 那一行）与 `voice_app.warmup`。
- C 线只改 `llm.py` 与 `providers.py` 的**工厂区**；A3 分类器经 `providers.get_llm` 取客户端，不碰 `llm.py` 内部。
- D 线只改 `server.py` 的**鉴权/限流中间层**与 `providers.py` 的请求路径；新增模块优先（`deploy.py`），不动 A/B/C 既有注入。
- F 线只改 `static/`；不复用 `voice.html`（已退役）。
- 冲突时后开工的线 rebase；同一文件的两处改动不得交叉。

## D 线（受控演示 · 部署）

**D1 部署口令鉴权与会话**：`data/deploy.json` 配置访问口令；`POST /api/deploy/login` 换 HttpOnly Cookie 会话；未登录 `/api/*` 401。默认配置缺失时保持现状（本地单用户不鉴权）。验收：无/错口令 401，登录后 200，伪造/过期 Cookie 401。

**D2 免费额度与超限 BYOK**：免费池=部署者 key，按 C2 usage 本地累计 token；日预算耗尽 → 402 并允许用户提交自己的 key；BYOK 经服务器按请求中转、不落盘、不缓存、不进日志；v1 仅支持 DeepSeek 模板（条款允许中转），Anthropic/OpenAI 明确不支持。验收：超限 402、BYOK 放行且不扣免费池、key 不出现在响应/日志/磁盘。

**D3 限流与 JSONL 审计**：单 IP 固定窗口 429 + `Retry-After`；JSONL 审计字段白名单（时间/IP/模板/模型/usage/是否 BYOK/耗时），不记正文与 key，滚动上限。验收：窗口/恢复/审计字段/无敏感内容。

## F 线（受控演示 · 前端）

**F1 登录 / BYOK / 额度前端**：登录框（口令）、演示状态条（剩余额度/限流提示）、402 时弹出 BYOK 输入框；key 只提交给服务端，禁止写 localStorage/sessionStorage/URL。验收：浏览器 CDP 走通未登录→登录→超限→填 key→继续对话。

**F2 版本 / 回滚 / 当前状态 UI**：消费 A4 已有 `GET /api/versions`、`GET /api/versions/<id>`、`GET /api/current`、`POST /api/versions/rollback`、`POST /api/policies/<id>/toggle`（后端已全有、前端零调用）；侧栏或设置面板展示当前 Persona/Policy、版本列表、一键回退、单条规约停用。验收：CDP 点一遍回退后编译文本变化、单条停用生效。

**F3 服务状态面板**：把 `/api/health` 的 `tts_engine`/`tts_degraded`/`tts_service`/`asr_loaded` 从 toast 升级为常驻状态面板（GSV 运行中/降级原因/模型加载）。验收：CDP 可见三态（running/degraded/disabled）。

## 状态

2026-12-08：M1 全部 15 票已实现并合入 `main`，状态 `proposed → done`。代码评审（Standards/Spec 双轴）提出的问题已在收尾修复 `8a166fa` 处理（隐式信号入口、可执行规则文本、工具边界、就地重新生成、S2 重定向接线、规范清理）。同日 v3.3.0 完成变更记录治理（ADR-0005：单一 CHANGELOG、v 线续号）。

2026-12-08（v3.4.0）：M2 六票 D1–D3 / F1–F3（受控演示）实现并合入 `main`，状态 `proposed → done`。双轴代码评审提出的问题由收尾修复处理（见下「M2 票状态」）；未裁决项按 ADR-0006 取定默认值。

2026-12-09（v3.4.1）：**M2 范围重开**——受控演示已交付，但理想中的 M2 未完结。定制模块（本侧只做接口与机制，组员并行开发面板/豆包电话形态分支，已接 Qwen TTS）、数据架构（会话 / 个人知识 / 角色三类重分类）、音色扩展（预置音色 + 上传/现场录音、音色×模型自由组合、引导式定制）进入 grilling 讨论，**未开票**。可预知冲突登记：预置音色 wav 存 `data/`（gitignored）与"随仓库提供数个定制音色供用户选择"矛盾，分发形态待数据架构决策；相关前后端交互问题仅记录、暂不实施。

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

### 已知偏差（实现按票面取舍，设计文档中另有更远目标）

- **A2 重新生成**：前端就地替换显示 + 存储层 `replace_turns` 就地替换（收尾修复实现）；Recall 的只追加事件流里旧/新 assistant 文本都保留（只追加原则的代价）。
- **A3/A4 隐式纠正**：对话文本里的纠正语句经启发式识别为隐式信号，分类器猜属性，同 facet ≥2 次后在下一轮开始前晋升（ADR-0004）；候选确认 UI 未做。
- **A4 路由**：`tts_config`（音色/语速）与 `fact_record`（内容错误）候选**不自动**改运行配置/写事实记录，按 `not_auto_applied` 记入版本 diff；自动落地留后续票。`regenerate`/隐式规则的近似文本去重按精确文本，可能产生近似重复 Policy。
- **A6/A7 工具边界**：`web=False` 时联网工具隐藏，但 `recall`/`read_skill` 仍可用（收尾修复）；工具循环 v1 仅保证 OpenAI 兼容族，claude 模板自动降级单轮无工具（不阻塞对话）。
- **B3 默认配置**：用户参考音频/逐字稿未提供时，默认 http 引擎初始即降级 SAPI；GSV 仅在引擎就绪时托管拉起。
- **S2 fake-ip 例外**：本机 FlClash fake-ip DNS（198.18.0.0/15）下严格拒绝会让 `web_fetch` 全挂；经 lead 批准，仅对「非字面量域名且全部解析地址都在 198.18.0.0/15」放行（字面量私网、混入私网仍拒绝），限制写进代码注释。
- **M2 额度口径**：免费池只计**最后一次**模型调用的 usage（工具循环中间轮、情绪分类与隐式/晋升分类不计）；这是保持 C2 usage 契约不变的取舍，精确计费需先改 C2/Reply 口径（ADR-0006）。
- **M2 BYOK 前端驻留**：BYOK key 保存在**页面内存**、用于本页之后的每次请求（刷新/退出演示即清空），不写 localStorage/sessionStorage/URL；服务端 adapter 仍只在单请求生命周期内使用并丢弃（ADR-0006）。
- **M2 内存态**：会话/限流/额度都是单进程内存、重启清零；审计为单进程追加写、滚动保留一份 `.1`，不防多进程并发。
- **M2 失败策略**：`data/deploy.json` 存在但坏 / 口令空 → 启动期 `DeployConfigError`（fail-fast），不是静默关闭；只有文件不存在才关闭演示模式。
- **M2 常驻状态行口径**：「常驻」= 侧栏紧凑状态行（打开页面拉一次 `/api/health`、可点刷新），详情在面板；不做秒级轮询，避免把 demo 的 `/api/health` 打成风暴。
- **M2 验收边界**：前端三套 CDP 均基于 fixture 后端，未在真实桌面 Hands-on 复验（与 M1 一致）。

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

候选确认 UI（猜出的属性供用户确认）、TTS/Recall 路由自动落地、`promote.py`/`server.prepare` 大函数拆分、`RecallToolExecutor`/`SkillsToolExecutor` 合并、`make_engine` 参数收敛、隐式规则按 facet 归一化去重、TTS/技能/recall 配置 UI、部署配额持久化、审计保留期可配/多进程安全、其他厂商 BYOK（待条款核实）、公网生产形态（账号/备案/内容审查）、部署编排/容器化、**用户配置模块完整 spec**（密钥管理/云账号登录/音色与模型选择 UI——现状：key 走 `.env`、演示口令走 `data/deploy.json`、TTS 配置走 `data/tts_config.json`，无面向用户的配置界面；云账号登录与云音色注册适配本轮明确不实现，2026-12-09 Q16 裁决）。
