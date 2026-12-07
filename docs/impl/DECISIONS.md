# 架构决策记录（DECISIONS / ADR）

> 目的：记录“为什么这样做”，避免下次对话把已讨论过的取舍重新推翻。
> 新决策追加到表尾；不要直接改历史结论，写“Superseded by ADR-xxxx”。

## 决策索引

| ID | 决策 | 状态 | 影响 |
| --- | --- | --- | --- |
| ADR-0001 | 浏览器 UI + Python 标准库单进程 | Accepted | 部署简单；并发/鉴权是代价 |
| ADR-0002 | 本地 ASR/TTS + 云端 LLM | Accepted | 隐私/成本/延迟分层 |
| ADR-0003 | `deepseek-flash` + 函数工具，而不是内置 web_search | Accepted | 需要 Search/Fetch API + 工具循环 |
| ADR-0004 | 本地 JSON 存储 + 30/100/1MB | Accepted | 有界状态；无数据库/迁移 |
| ADR-0005 | F2 按住、F3 切换；VAD 不接主链路 | Accepted | 输入可控；不是自动监听 |
| ADR-0006 | 陪伴语气用 DeepSeek 分类，不引入 Qwen0.8B | Accepted | 少一个本地模型；多一次 API 调用 |
| ADR-0007 | 像素表情提取白色像素、主题色点阵 | Accepted | 视觉统一；依赖 Canvas 提取 |
| ADR-0008 | 当前单用户、无鉴权 | Accepted（demo） | 不能直接公网暴露 |
| ADR-0009 | 知识库：JSON 索引 + CJK 双字 + BM25 | Accepted（内核） | 零新依赖；召回待实测 |
| ADR-0010 | 长期记忆：两层分离 + 时间衰减遗忘 | Accepted（内核） | 偏好常驻、情景按时间检索；抽取待 P3 |
| ADR-0011 | 架构迭代走 A（原地加深），首个候选 Provider seam；不重开 | Accepted | 保住演示与内核；模型切换经 Provider seam 增量满足 |
| ADR-0012 | Provider seam hybrid 形状（单动词入口 + 循环写一次 via 内部 seam + 复用 TTSEngine） | Accepted（已落地） | 换模型只动 transport adapter；8 硬约束保留；tickets 01–05 完成 expand–contract |
| ADR-0013 | 单轮自动输入与独立在线 ASR 会话接口 | Accepted | 保留同步 Provider；锁留 adapter；首次提交文本冻结 |
| ADR-0014 | 连续半双工会话控制器 | Accepted | 同一conversation逐轮采集；按本轮播放完成续听；停止隔离迟到事件 |
| ADR-0015 | 可选耳机插话模式 | Accepted | 播报前收音、VAD确认停播、同流完整提交；精确回复中断历史 |

---

## ADR-0001：浏览器 UI + Python 标准库单进程

**背景**：需要快速做可演示的本地语音应用，避免前端构建/后端框架成本。

**决策**：`http.server.ThreadingHTTPServer` + 原生 HTML/CSS/JS；一个进程同时服务页面和 API。

**后果**：

- 部署简单、调试直接；
- 无异步框架，靠锁处理 ASR/TTS/store；
- 多用户/高并发需要迁移到 ASGI/反向代理；
- 没有内建鉴权、限流、CSRF。

**状态**：Accepted；生产化时重新评估。

## ADR-0002：本地 ASR/TTS + 云端 LLM

**背景**：音频隐私、TTS 成本、LLM 质量三者需要平衡。

**决策**：

- ASR：Paraformer（sherpa-onnx，本地）；
- VAD：Silero VAD 已放置，未接主链路；
- TTS：Piper（本地）；
- LLM：DeepSeek `deepseek-flash`（云端，非开源权重）。

**后果**：

- 音频和模型留在本地；只有文本/query 出网；
- 模型约 289MB，换机需准备；
- 首字/冷启动受本地模型影响；
- LLM 依赖网络和 API key。

**状态**：Accepted。

## ADR-0003：`deepseek-flash` + 函数工具

**背景**：`deepseek-v4.1` 不是合法 ID；内置 Responses `web_search` 仅 v4-pro 支持。

**决策**：使用 `deepseek-flash`（V4.1-Flash-1017）Chat Completions，函数工具：

- `web_search` → `/v1/tools/search`
- `web_fetch` → `/v1/tools/fetch`（加 cache-bust）
- 工具循环最多 3 轮。

**后果**：

- 时间/新闻等实时信息可核验并带来源；
- 多一次模型/工具往返，时钟问题约 18s；
- 需要处理工具参数错误、空结果、来源去重。

**状态**：Accepted。

## ADR-0004：本地 JSON + 30/100/1MB

**背景**：不引入数据库，但需要防止本地状态无限增长/静默丢数据。

**决策**：

- `data/chats/<uuid>.json`、`data/archive/<uuid>.json`；
- 30 活跃 / 100 归档 / 单会话 1MB；
- 活跃满 409、单会话满 413、归档满 FIFO；
- 活跃永不自动删除；
- `tmp + os.replace` 原子写。

**后果**：

- 行为可预测、易备份；
- 无全文检索/并发写扩展；
- 1MB 满后需要归档/新开；
- 未来若上数据库需要迁移脚本。

**状态**：Accepted。

## ADR-0005：手动热键，不接自动 VAD

**背景**：自动 VAD 在浏览器/桌面音频上误切风险高，演示需要可控。

**决策**：

- F2 按住麦克风；F3 按下开始/再按停止桌面音频；
- ASR 加 500ms 尾静音；
- Silero VAD 保留为可选模块，**不接主链路**。

**后果**：

- 输入边界清晰、演示可控；
- 不是“随时监听”的语音助手；
- 后续接 VAD 需要处理打断、噪声、端点误判。

**状态**：Accepted；P3 重新评估。

## ADR-0006：陪伴语气用 DeepSeek 分类

**背景**：表情需要随回答语气变化；候选是 DeepSeek API 或本地 Qwen0.8B。

**决策**：

- 仅陪伴模式，在回答生成后调用一次极短分类（`positive/neutral/negative`，`max_tokens=8`）；
- 失败按 `neutral`；
- 不引入 Qwen0.8B 运行时/权重。

**后果**：

- 少一个本地模型和显存/内存占用；
- 每次陪伴回答多约 0.7–0.9s 和少量 token；
- 分类只判断助手回复，不判断用户情绪；
- 若离线/成本敏感，可切换 Qwen 或规则分类（需新 ADR）。

**状态**：Accepted。

## ADR-0007：像素表情提取白色像素 + 主题色

**背景**：素材是白/透明 PNG；需要与页面按钮/主题色一致，而不是白图。

**决策**：

- Canvas 读取 PNG；
- 只保留近白像素（alpha>48，RGB>180）；
- 按 4× 点阵、1px 间隙重绘；
- 颜色取 CSS `--accent`（与发送按钮一致）；
- 作为 `.main` 背景层，陪伴模式显示。

**后果**：

- 视觉统一、可随主题换色；
- 依赖 Canvas 像素读取，素材需同源；
- 黑色描边被丢弃，只保留白色形状；
- 大量像素时有绘制成本（当前 ~1.2 万点，可接受）。

**状态**：Accepted。

## ADR-0008：当前单用户、无鉴权

**背景**：本地演示优先，未做账号体系。

**决策**：只监听 `127.0.0.1`，不做登录/权限/CSRF。

**后果**：

- 本机可用；
- 不能直接暴露局域网/公网；
- 生产化前必须加认证、HTTPS、限流、审计。

**状态**：Accepted（demo 限制）；生产化前必须 supersede。

## ADR-0009：知识库用 JSON 索引 + CJK 双字 + BM25

> 注意：本文件是**实现区** ADR 序列（0001–0009），与规范区
> `docs/system/docs/adr/ADR-0001~0011` 是两套独立编号，只是都叫 `ADR-000x`。

**背景**：`CMP-12` 知识接入要落地，组件级契约是 `IF-07 Search(query, k) -> Chunk[]`
（带来源路径与行号）。可选路线：SQLite FTS5、纯 JSON 索引、向量检索。
约束条件：本仓库只用标准库（ADR-0001）、本机没有 `rg` 二进制、语料是中文 Markdown。

**决策**：

1. **索引格式**：单个 `data/kb/index.json`；每篇文档记 `path/mtime/size/sha1/chunks`，
   每个 chunk 是 `[start_line, end_line, text]`；写入仍走 `tmp + os.replace`（同 ADR-0004）。
2. **分词**：不引入 jieba 或分词模型。拉丁词按 `[a-z0-9_]{2,}`；中文按**双字切分**（bigram），
   单字查询保留原字。
3. **打分**：BM25（`k1=1.2`、`b=0.75`），并加**覆盖率门槛**：命中词数必须
   ≥ `max(1, ceil(0.4 × 查询词数))`。
4. **切块**：按空行切段，再合并到 480 字上限，同时记录行号区间。
5. **增量**：`mtime+size` 未变直接复用；变了再比 `sha1`；真的变了才重新切块。
6. **路径边界**：语料根 = `VOXDESK_KB_DIR` 环境变量，缺省为本仓 `docs/`；
   只收 `.md`/`.txt`；跳过 `.obsidian`、`.trash`、隐藏目录、超 2MB 文件；
   符号链接解析后必须仍在根内。
7. **不依赖 `rg`**：纯 Python 扫描，`rg` 将来可作为快路径叠加。

**为什么不用别的**：

| 方案 | 否决理由 |
| --- | --- |
| SQLite FTS5 | `unicode61` 对中文几乎无效（整句被当成一个 token）；改 `trigram` 要另调参数，收益不明 |
| jieba / 分词模型 | 新增依赖与词典，违背"只用标准库"；对检索召回提升有限 |
| 向量检索（bge-m3 + sqlite-vec） | 要建 embedding、处理增删改；规范区 `ADR-0009` 已定"先全文、后混合" |
| 直接调 `rg` 子进程 | 本机没有 `rg`；且拿不到稳定的行号区间与可比较的分数 |

**后果**：

- **正面**：零新依赖；索引是 JSON，可读可 diff；行号直接可用于引用（`REQ-F-088`）；
  检索不到返回空列表，由上层明说"没记过"（`REQ-F-089`）。
- **负面**：全量重建受磁盘 I/O 支配（1 万篇冷缓存约 111s，热缓存约 6.5s）；
  每次增量都重写整份索引，单篇改动约 0.9–2.4s（见 `STATUS.md` §5）。
- **负面**：双字切分对同义改写不敏感，`Recall@5 ≥ 80%`（`REQ-F-087`）**尚未验收**。
- **风险**：索引不会自动感知语料变化，需要 `POST /api/kb/reindex`（P2）或启动时检查。

**状态**：Accepted；内核已落（`kb.py` + `tests/test_kb.py`），HTTP 与对话接入见 P2/P3。

## ADR-0010：长期记忆分两层，语义记忆常驻、情景记忆按时间检索，并用半衰期遗忘

**背景**：目标是让助手**长期记住日常生活**（"昨天早饭吃了什么"、"明天十点开会"），
并且**允许随时间遗忘**。现有代码只有 `store.py` 的原始对话 JSON：能回放，但不能按内容检索、
没有时间语义、也不会淡忘。`PLAN.md` §6 把"长期记忆"列为 P3，此前没有设计。

**决策**：

1. **两层分离**，不混在一起：

   | 层 | 谁写 | 变化 | 存放 | 是否衰减 |
   | --- | --- | --- | --- | --- |
   | **定义层**（怎么答：人格/语气/域边界/记忆使用规则） | 人 | 慢，版本化 | 后续 `data/profile/*.md` | 否 |
   | **记忆层**（答什么：事件/日程/偏好/事实） | 机器 | 快 | `data/memory/records.jsonl` | **是** |

   本条 ADR 只定记忆层；定义层在 P3 一并实现。

2. **五类记忆**：`event`（吃了什么）、`schedule`（日程）、`preference`（偏好）、
   `fact`（稳定事实）、`summary`（对话摘要）。
3. **`date` 是事件发生日，不是写入时间**。没有这个字段，检索必然把旧事当今天。
   另有 `expires_at` 给日程做**硬过期**。
4. **语义记忆常驻，情景记忆检索**：
   - `preference` / `fact` 不走检索，按衰减分取前 8 条**常驻注入**。
     理由："不吃香菜"永远等不到一个含"香菜"的查询，但它对几乎所有"吃什么"都相关。
   - `event` / `schedule` / `summary` 走"时间窗 + 内容"检索。
5. **时间窗兜底**：查询里解析出时间（今天/昨天/上周/`2026-11-18`）但内容词不重叠时，
   退回"该时间窗内的记录按衰减排序"。否则"明天有什么安排"永远打不中"十点开会"。
6. **遗忘**：`decay = (重要度/5) × 0.5^(龄期/半衰期) × (1 + 0.2·ln(1+命中次数))`，
   半衰期：日程 7 天 / 事件 30 天 / 事实 90 天 / 摘要 45 天 / 偏好 180 天。
   - `decay < 0.15` → `archived`（不再注入 prompt，可恢复）；
   - 归档/过期满 90 天未用到 → 真删除；
   - 检索命中会 `hits+1` 并刷新 `last_used_at`，让其"续命"（间隔重复的思路）；
   - 全部动作写 `data/memory/audit.jsonl`。
7. **域过滤**：只收日常生活域；技术内容（代码/报错/部署/接口…）拒收。
   当前是 `classify_domain` 关键词规则**兜底**，P3 由 LLM 抽取打标签后只做交叉校验。
8. **存储**：`records.jsonl` 一行一条、整体原子改写（同 ADR-0004 的 `tmp + os.replace`）；
   `audit.jsonl` 只追加。规模是几百条，不引数据库。

**为什么不用别的**：

| 方案 | 否决理由 |
| --- | --- |
| 把记忆混进 `data/chats/*.json` | 会话是原始记录；记忆要跨会话、要衰减、要审计，混在一起无法独立删改 |
| 一步到位上向量 | 同 ADR-0009：先全文后混合；且记忆量小，时间窗+词足够，向量留第二版 |
| 只用硬 TTL、不做衰减 | "重要但很少提"的记忆会被误删；衰减+命中强化更接近人的遗忘 |
| 一律走检索（偏好也检索） | 偏好文本短、关键词偶合低，实测"晚上吃什么好"召回不到"不吃香菜" |
| 把定义层也交给模型自动改写 | 人格与安全规则必须可 review、可回滚，只能人写 |

**后果**：

- **正面**：每条记忆能解释"为什么被检索到"和"为什么被遗忘"（`audit.jsonl` 有记录）；
  零新依赖；偏好与情景分开后，"答不出"和"答得对"的边界清楚。
- **负面**：双字切分对同义改写不敏感，跨表述的问题（"昨晚那顿" vs "晚饭"）仍会漏；
  常驻偏好上限 8 条，超了会互相挤占。
- **负面**：域过滤目前是关键词规则，会说错（例如"开会讨论接口"可能被判 tech）。
- **风险**：`hits` 强化会让少数记忆长期霸榜；若观察到，需要加"每条最多续命 N 次"的封顶。
- **规范区缺位**：`docs/system/docs/02-requirements.md` 里**没有**"长期记忆"条目
  （`F-065` 只是上下文压缩）。补 `REQ-F-0xx` 要走文档区流程（ID 永不复用），单独 PR 处理。

**状态**：Accepted；内核已落（`memory.py` + `tests/test_memory.py`，不接 LLM）。
P3 再做：LLM 结构化抽取、`profile/*.md` 定义层、注入 `voice_app.chat`。

---

## ADR-0011：架构迭代走 A（原地加深），首个候选 Provider seam；不重开

> 实现区 ADR（与规范区 `docs/system/docs/adr/ADR-0011`（单仓两区）是两套独立编号，消歧见 `docs/system/docs/adr/INDEX.md`）。

**背景**：MVP 与规范差距大——多个 `CMP` 未实现、`kb.py`/`memory.py` 内核未接进 HTTP/chat、无流式（`F-064` 偏离）、存储是 JSON 而非规范 SQLite。需决定**原地改 (A)** 还是**抛弃重开 (B)**。需求方要不断迭代 ASR/TTS 模型（开源 + API），需要一个**中间层切换模型**。

**决策**：

1. **方向 A**：在现有 seam 上加深模块 + 按 `03-architecture` 契约补未实现；**不重开**。判据：差距是"**未建 + 浅**"（未实现功能 + 浅模块/重复/越界），**非骨架/分层错误**——现有模块 seam（server/voice_app/llm/kb/memory/store）基本合理。
2. **首个加深候选 = Provider seam**（`ASRProvider`/`LLMProvider`/`TTSProvider`，模型作 adapter）。这是规范 `ADR-0005`（保留 Provider 抽象）、`IF-08`（OpenAI-compatible）**已要求的落地**，不是新架构。**不取代任何生效规范 ADR、不修订 8 条硬约束**（`_tts_lock`/WAV 边界/16k 重采样原样保留在 adapter 后）。抽取走 expand–contract，保住 w0.6 演示。
3. **范围仅 B 线 web 主线**；A 线离线另开 effort。
4. **职责单位 = 模块 seam**，产出"模块 ↔ 分层(CMP) ↔ 工作包(WP)"对照表。关键标红：`server._chat_post` 业务越界、`voice_app.chat` 134 行 god-method、原子写重复 4×、`kb`/`memory` 未接线、emotion 词表三处不一致、`store` JSON 偏离 SQLite、`loopback.py`/`search.dedupe_sources` 死代码。
5. **红线修订机制**：默认尊重生效 ADR 与 8 约束；推翻/修订须**新开 ADR 取代 + 需求方逐条批准**。本轮拟取代清单 = **空**。
6. **文档治理**：保留两区（不翻规范 `ADR-0011`）；合一两份 AGENTS 到仓根 §10 + 统一 ADR 索引（不动 ID）；`kb`/`memory` 标注"未接线 / 规范待补 REQ"，归属暂记 WP3，补 REQ 与接线为后续候选。

**后果**：

- **正面**：保住 w0.6 已验收演示 + `kb`/`memory` 深内核与 67 项单测；模型切换需求经 Provider seam **增量**满足，无需丢弃重来。
- **负面**：未实现 `CMP` 仍需逐个补；契约偏离（SQLite/流式）是后续候选，可能需新 ADR 修订相应硬约束。
- **风险**：Provider seam 抽取触及 `voice_app.chat` god-method，需先 prefactor；emotion 词表不一致需统一（后续候选）。

**状态**：Accepted。

---

## ADR-0012：Provider seam 接口形状（hybrid）

> 实现区 ADR。落地 `ADR-0011` 方向 A 的首个加深候选；规范依据 `ADR-0005`（Provider 抽象）、`IF-08`（OpenAI-compatible）。

**背景**：design-it-twice 产出四设计——①min 单入口、②flex request-object+caps、③caller 单动词+timing、④ports 循环在编排。要害分歧 = **tool loop 位置**：折叠进 LLM adapter（①②③，调用方一个入口但**每个 adapter 重写循环**，与"不断换模型"诉求相悖）vs 写一次在编排（④，adapter 仅 transport，但 voice_app 再胖）。

**决策（hybrid）**：

1. **ASRProvider** `transcribe(bytes) -> Transcript`：解码（bytes→float32/32768）/奇数长**截尾对齐（与 API.md §2.3 一致，不报错，非守卫拒绝）** + 空/太短/太长守卫（0.1–30s）/`_asr_lock`/计时**入 adapter**；16k mono PCM16 入口校验；重采样留客户端（`app.js`）。
2. **LLMProvider** `complete(messages, *, tools: ToolPort|None, max_rounds=3) -> Reply`：**外部单入口**；≤3 轮循环在**共享实现里写一次**，**内部 seam = 单轮 transport**；DeepSeek/Ollama/Fake 只实现 transport（OpenAI-compatible，模型无关）。
3. **ToolExecutor** 独立 port（`execute(name, arguments) -> (content, sources)` + `schemas`），注入；工具结果是数据不是指令。
4. **TTSProvider = 现有 `TTSEngine` 原样**（`signature`/`voices`/`synth(text, out_path)`）；`_tts_lock` **留 `voice_app.synth_wav`**；接口声明"引擎非线程安全、调用方串行化"；WAV 边界（返回文件路径、服务端不播）。
5. frozen `Transcript`/`Reply` 携带 timing；错误族 `ProviderError`（adapter 翻译 `DeepSeekError`，server 保留 400/502 映射）；Null ASR/LLM 抛 `ProviderNotConfigured`（fail-fast）。
6. **流式预留**：`Reply.first_token_ms` 可空 + 未来 additive `complete_stream`；**不现在加 stream 标志**（先 sync，保 w0.6 绿）。
7. **不采纳 ②的 caps/request-object sprawl**（slice1 浅模块风险）；per-request model/lang 留 adapter 构造配置。
8. seam 在编排层；adapter 在组合根 `server.app()` 注入；测试 fake 跨同一 seam（interface is the test surface）；#2 god-method prefactor 前置。

**为什么不用别的**：

| 方案 | 否决/取舍 |
| --- | --- |
| 循环折叠进每 adapter（①②③） | 换模型需重写循环，违背核心诉求；改用**内部 seam 共享循环** |
| 循环放编排（④） | 循环写一次 ✅ 但 voice_app 再胖；hybrid 用内部 seam 兼顾**单入口 + 循环一次** |
| caps/request-object（②） | 表面 sprawl、浅模块风险；slice1 不要 |
| ASR ndarray 入口（②④） | 解码留编排、不够深；bytes 入口隐藏解码 |
| TTS 窄化排除 voices()（①） | `voices()` 是 `/voice` 端点真调用方；复用 `TTSEngine` 原样、零新 adapter 代码 |

**后果**：

- **正面**：调用方单动词（leverage）；循环写一次（locality）；换模型只动 transport adapter；8 硬约束全保留；#2 prefactor 分解编排兜底再胖风险。
- **负面**：迁移 `complete_with_tools` 循环进共享 LLM 实现、`llm.py` 缩为 transport；引用 `complete_with_tools` 的脚本需跟随。
- **风险**：内部 seam 须保持 transport 模型无关（OpenAI-compatible，`IF-08`）；prefactor 是 guard 非可选；`_asr_lock` 移入 adapter 属 locality 改进（`_tts_lock` 仍字面保留）。

**状态**：Accepted；**已落地**（2026-12-06，tickets 01–05：prefactor → TTS/ASR/LLM expand → contract）。
contract（ticket 05）后：`voice_app` 无具体模型 import、懒工厂/`llm()` 已删，未注入 → Null fail-fast（`ProviderNotConfigured`，含新增 `NullTTS`/`NullTools` + `get_tts()/set_tts()`/`get_tools()/set_tools()`）；`llm.complete_with_tools` wrapper 与 `LegacyChatLLM`/`CallableTools` 兼容 adapter 已删，`llm.py` 纯单轮 transport、编排直接用 `Reply`（`AgentReply` 删）；`server.app()` 唯一组合根；`/api/chat`、`/api/asr` 响应形状与 400/502 映射不变（API.md 无需改）；163 项单测绿 + 端口 8805 冒烟（见 STATUS §5）。
code-review 修复（2026-12-06，provider-seam-review-fix）：恢复奇数长截尾契约（决策 1 措辞同步，API.md 本就准确、未改）；`tts_loaded` 改读引擎可选 `loaded` 常驻态（与 `asr_loaded` 对称，构造 ≠ 加载，缺模型/warmup 前为 false）；`TTSEngine` Protocol docstring 补串行化/WAV 边界不变式声明（决策 4 的"接口声明"落到 docstring）；`voice_app.llm_provider()` 更名 `llm()`（与 asr()/tts()/tools() 一致）；`run_tool_loop` 三出口 Reply 构造收敛为 `_reply_from`。169 项单测绿 + 端口 8806 冒烟（见 STATUS §5）。TurnResult data-clump 与对象 typing/getattr 形式化**暂缓**（未来候选）。

---

## ADR-0013：一次采集、首次自动提交（2026-12-06）

**背景**：在保留 F2 整段识别的基础上，接入固定等待 1376ms 展示对照和动态话轮检测可选策略。B 尚未证实是整体升级。

**决策**：新增 `/api/turn/start`、`/api/turn/audio`、`/api/turn/status`、`/api/turn/cancel`。浏览器 AudioWorklet 连续重采样为 16k PCM16、按 512 点分帧；HTTP 连续上传，服务端独立处理队列与 partial。单用户每次只采一轮；首次 SUBMIT 后停止采集，下一轮须重新点击。`/api/chat` 接受可选 `turn_id`，服务端仅领取一次已冻结的动作时刻文本，沿用聊天、存储、整段 TTS。

动态话轮检测移植自 `experiments/frozen-replay-p03-20261206-v01/{policy.py,run.py}`，保留发声资格、epoch、三候选、8s 窗口、1 active + 1 latest pending、ready 后消费、积压丢分与 256ms/8 帧过载终止。工程版本 `voxdesk-auto-turn-v2-main-compat`：HTTP 到达可能成批，整批入队后才处理；不追补错过的候选，不在无新音频时消费分数。浏览器新增连续面积重采样，传输/时钟差异与验证另记 `AUTO_TURN.md`，不能将在线行为直接当成原回放结果。

兼容当前主线 Provider seam（实现 ADR-0012）：原 `ASRProvider.transcribe(bytes)` 原样保留，新增独立 `OnlineASRProvider.open_stream() -> OnlineASRSession`，会话仅有 `accept_frame(512点PCM16)->partial`、`close()`；解码、recognizer 和同步/在线共享锁均留在 Sherpa adapter，关闭不 flush、不补静音。`server.app()` 构造并注入 `TurnManager`，`voice_app` 不依赖具体模型，也不持 ASR 锁。trace 经现有 `chat -> _persist` 原子存储，不重新展开聊天编排。未配置在线能力明确失败，不回退整段识别。兼容工程版本 `voxdesk-auto-turn-v2-main-compat`；冻结动作规则保持。

Smart Turn 用独立 Python 子进程保持已有冻结依赖环境，配置 `VOXDESK_TURN_PYTHON`、`VOXDESK_TURN_MODEL`；缺失时 B 明确失败，不静默降级。模型哈希校验、预热完成后才开启采集。ASR 不调用 `transcribe()`、不补尾静音、不以离线转写覆盖提交文本。决策元数据随 user 消息保存，运行日志不打印全文；取消、恢复说话和下一轮隔离旧任务。音频不落盘。

**边界**：不做播报时监听、打断、提前起草或 TTS 调度；30s/传输停滞/过载只终止，不伪造提交；F2/F3 保持原链路。真实麦克风与扬声器验收必须单列，未测就记未测。

**状态**：Accepted（用户授权最小接入）。

## ADR-0014：连续半双工会话（2026-12-07）

**决策**：新增轻量浏览器控制器，循环“监听→首次提交→等待回答→本轮播完→下一轮监听”。继续调用既有单轮接口，每轮新建turn_id及ASR/VAD/策略状态；首轮成功后固定同一conversation_id。保留单轮自动模式、固定1376/动态话轮检测和F2。后端策略/聊天/存储不重构。

连续回复使用独立audio实例和完成Promise，只有该实例的ended能完成本轮；播放拒绝、错误、非预期暂停或超时均暂停。关闭朗读时成功文字回复即可续听，播报中关闭朗读可显式跳过剩余播放。停止/Escape/换会话/隐藏页面先使会话代次失效，再关闭采集和播放；迟到请求/事件不能续听或覆盖新会话。错误不自动重试，提供恢复按钮。已发送的聊天可能在服务端完成，停止不撤销保存；客户端等待请求结束后才允许恢复，避免并发重发。

**范围**：回答与播报期间无采集；不做插话、提前起草、TTS调度。设计与验证见CONTINUOUS_DIALOGUE.md。**状态**：Accepted（用户已授权）。

## ADR-0015：耳机插话（2026-12-07）

**决策**：保留原半双工/F2/单轮模式，增加显式耳机入口，固定1376默认、动态话轮检测可选。回复生成期间不收音，回复返回后先准备好在线ASR/VAD轮再播放。VAD连续3帧≥0.5确认开口（96ms），产生独立speech_started事件；停播不等ASR文本，更不代替原结束提交策略。同一输入轮跨越播报、停播与完整话语，不切流/重送首段音频。自然播完保留这条输入轮。耳机监听最多180s，确认后的话语预算30s，时钟、队列8帧、256ms过载与断流清理仍有效。

播放器增加正常interrupted完成原因；run、operation、turn和response身份共同隔离旧事件。确认开口后立即pause，再异步标记准确旧response_id及播放进度，提交新请求前确认标记成功；给模型的历史仅补充“该回复播报被打断，实际听到的位置未知”的事实，不按音频百分比裁剪文本，不加输出能力限制。首轮无playback_ref，播报前新轮绑定本条回复；未真正打断时不写标记。跟踪字段仅用于可选模式，旧聊天响应形状保持。

原模式30s约束和冻结策略State保持；耳机模式额外要求确认开口后才允许结束策略提交。准备下一轮时可有界等待上一轮释放，不并行创建或无限重试。阶段结果、接口、自动化及人工待测见HEADPHONE_BARGE_IN.md。**状态**：Accepted（用户已授权）。

## ADR 模板

```markdown
## ADR-XXXX：标题

**背景**：
**决策**：
**后果**：
**状态**：Proposed / Accepted / Superseded by ADR-YYYY
```
