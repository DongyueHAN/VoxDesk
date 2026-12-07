# 架构（当前 Web 版 + 合并后的切片）

> 2026-12-07 耳机增量：显式入口在回答返回后先建立在线输入，确认至少一个PCM帧被处理才播放；VAD开口停播与结束提交独立，同一stream跨自然结束/插话，生成中仍无输入。助手可选response_id，playback中断原子写入精确旧回复，新请求前确认写入；上下文保留原文并附事实说明。独立监听/话语预算、代次隔离见 [HEADPHONE_BARGE_IN.md](HEADPHONE_BARGE_IN.md)（实现ADR-0015）；HTTP契约见 [API.md](API.md)。下文“播放无采集”仅指原半双工模式。

> 2026-12-07 连续对话增量：浏览器控制器等待本轮独立audio播放完成后才调用下一轮单轮输入；回复/播放期间无采集，代次隔离停止后的迟到事件。设计及测试见 [CONTINUOUS_DIALOGUE.md](CONTINUOUS_DIALOGUE.md)（实现ADR-0014）。后端接口、Provider及存储沿用。

> 2026-12-06 增量：单轮自动输入的数据流、线程与动态话轮检测工程差异见 [AUTO_TURN.md](AUTO_TURN.md)（实现 ADR-0013），HTTP 契约以 [API.md](API.md) 为准。旧 F2/F3 保持；`server.app()` 注入 TurnManager、在线 ASR Provider 和 VAD/评分器 factory。Sherpa adapter 维护每轮 stream 和同步/在线共用锁；VoiceApp 沿用七步聊天编排，经 `_persist` 保存动作追踪。

> w0.6：把 `D:\VoxDesk` 的 `tts` / `audio` 源码与模型合并进本仓库，
> 在浏览器里完成「语音/文字 → ASR → DeepSeek（联网工具）→ 文字 + Piper 语音」。
> 外部 `D:\VoxDesk` 保持只读。

## 1. 原框架（参考）

原框架是本地优先的桌面语音智能体，5 层 12 组件（`CMP-01`…`CMP-12`）：
端侧语音前端/播报器、会话网关、认知引擎、工具与 Agent、本地推理、Harness 桥、知识接入、
托盘与存储审计。本仓库只取其中最成熟的两块：`CMP-01` 的音频与 `CMP-07` 的播报；
其余组件未实现。

## 2. 合并后的切片

### 2.1 `audio/`（本仓库内，结构不变）

```
audio/src/voxdesk_audio/
├─ capture.py   16k 单声道采集、read_wav、线性重采样
├─ vad.py       Silero VAD（可选）
├─ segmenter.py 端点状态机（本轮未接自动 VAD）
├─ asr.py       StreamingASR（sherpa-onnx Paraformer，16k）
└─ ...
audio/models/sherpa-onnx-streaming-paraformer-bilingual-zh-en/
audio/models/silero_vad.onnx
```

### 2.2 `tts/`（本仓库内，结构不变）

```
tts/src/voxdesk_tts/
├─ engine.py    TTSEngine + PiperEngine
├─ splitter.py  长文本切句
├─ service.py   队列/缓存/打断（本轮只用引擎）
└─ ...
tts/models/zh_CN-huayan-medium.onnx
```

### 2.3 音色分析参考（CosyVoice）

CosyVoice `frontend.py::_extract_spk_embedding`：16k → Kaldi fbank(80, 25ms/10ms) →
帧均值归一化 → CAM++ ONNX → 192 维 speaker embedding。本仓库 `timbre.py` 复刻其
80D log-mel 前端 + 频带统计，映射成 HSL；`/voice` 使用。没有 `campplus.onnx`。

## 3. Web 应用（w0.5）

### 3.1 目录

```
VoxDesk-Web/
├─ server.py       stdlib ThreadingHTTPServer + /api/*
├─ voice_app.py    编排（只依赖 Provider 抽象，无具体模型 import）：
│                  ASR → LLM（共享工具循环）→ 可选 TTS
├─ providers.py    Provider seam：ASRProvider/LLMProvider/ToolExecutor + adapter
│                  + 共享 ≤3 轮工具循环 run_tool_loop（写一次，ADR-0012）
│                  + Null 默认/get-set 注入点（AvatarSink 范式；未注入 fail-fast）
├─ llm.py          deepseek-flash 纯单轮 transport（唯一循环在 providers.run_tool_loop）
├─ search.py       DeepSeek Search/Fetch API 执行 + 缓存/cache-bust
├─ store.py        data/chats、data/archive、上限/归档
├─ prompts.py      DSH 风格 system prompt + web_search/web_fetch schema
├─ paths.py        本地模型/数据路径
├─ kb.py           知识库索引/检索内核（IF-07）
├─ memory.py       长期记忆：写入/检索/遗忘（ADR-0010）
├─ loopback.py     WASAPI loopback（桌面音频备选）
├─ audio/ tts/     合并后的源码与模型（模型 gitignore）
├─ static/app.html/css/js  通用/陪伴前端（无构建）
├─ static/voice.html       声纹可视化
├─ data/           会话 JSON（gitignore）
└─ docs/
```

### 3.2 数据流

```mermaid
%% diagram: WEB-05 语音对话 | updated: 2026-12-06
flowchart LR
    U["浏览器 app.html"] -->|"文字 / F2 麦克风 / F3 桌面音频"| A["WebAudio<br/>16k PCM16"]
    A -->|"POST /api/asr"| ASR["ASRProvider seam<br/>SherpaASR adapter（组合根注入）<br/>StreamingASR Paraformer"]
    ASR -->|"text"| S["server.py"]
    S --> ST["store.py<br/>读最近多轮"]
    ST --> P["prompts.py<br/>system + tools"]
    P --> L["LLMProvider seam<br/>DeepSeekLLM adapter（组合根注入，懒构造）<br/>共享 ≤3 轮循环 providers.run_tool_loop<br/>llm.py 单轮 transport deepseek-flash"]
    L -->|"tool_calls"| T["ToolExecutor seam<br/>SearchTools adapter（组合根注入）<br/>search.py Search / Fetch API"]
    T -->|"结果/sources（数据非指令）"| L
    L -->|"reply"| S
    S --> ST
    S -->|"speak=true"| TTS["TTSEngine seam<br/>PiperEngine adapter（组合根注入）<br/>out/&lt;id&gt;.wav"]
    S -->|"reply, sources, audio"| U
```

### 3.3 两种模式

- **通用**：侧栏会话、消息流、文字输入、麦克风、桌面音频、朗读/联网开关。
- **陪伴**：同一套存储和接口；文字输入隐藏，只允许语音；回答更短。
- 热键仅页面聚焦时：`F2` 按住麦克风；`F3` 按一下开始、再按一下停止桌面音频
  （浏览器不能注册系统级热键）。

### 3.4 模型与联网

- 生成：`deepseek-flash`（API 版本 **DeepSeek-V4.1-Flash-1017**；`deepseek-v4.1` 不是合法 ID）。
- Chat Completions，`thinking: disabled`，`tools` 传两个函数：
  - `web_search(query)` → `POST /v1/tools/search`
  - `web_fetch(url)` → `POST /v1/tools/fetch`；抓取时追加 `_voxdesk_ts` 防缓存。
- 模型自行决定工具调用；最多 3 轮，之后强制无工具收尾。循环唯一实现在
  `providers.run_tool_loop`（共享、模型无关；ticket 04）：工具异常回填为
  content、工具内容截断 12000 字、工具结果是数据（role=tool）不是指令。
- **不注入当前时间**；时间问题必须由模型调用工具（search → 必要时 fetch 实时时钟页）。
- 失败/无结果时如实返回“无法确认”，不伪造。
- 来源 URL 随 assistant 消息保存，前端展示 chips。

### 3.5 本地存储

```
data/chats/<uuid>.json     活跃（≤30）
data/archive/<uuid>.json   归档（≤100）
```

- 单会话文件 ≤1MB；到限制返回 409/413，前端提示归档/删除。
- 活跃满：新建 409；不自动删除活跃。
- 归档满：新归档时自动删最旧归档（按 mtime）。
- 写入 `tmp + os.replace` 原子替换；id 为 uuid hex。
- 只存文本/来源/耗时，不存 wav；朗读按文本重新合成。
- 浏览器只存模式/朗读/联网/最近会话等偏好。

### 3.6 声纹可视化（w0.3/w0.4，保留）

`/voice`：`decodeAudioData` → 1024/4096 点包络 → 希尔伯特曲线（3–6 阶，中心扩展，
振幅 → 线宽/亮度，音色 → HSL），离屏残影层按 `dt` 衰减；规则存 localStorage。
详见 `STATUS.md`。

### 3.7 知识库（`CMP-12` · `IF-07`，仅内核）

```text
语料根（VOXDESK_KB_DIR，缺省本仓 docs/）
  → iter_documents   只收 .md/.txt；跳过 .obsidian/.trash/隐藏目录/超 2MB/越界链接
  → chunk_text       按空行切段并合并到 480 字，记录 [start_line, end_line]
  → data/kb/index.json  {version, root, built_at, docs:[{path, mtime, size, sha1, chunks}]}
  → search(query, k) BM25(k1=1.2, b=0.75) + 覆盖率门槛
  → Chunk{path, start_line, end_line, score, snippet}   ← 行号可直接引用
```

- **增量**：`mtime+size` 未变直接复用；变了比 `sha1`；真变了才重新切块。索引整体重写
  （`tmp + os.replace`），所以单篇改动也要重写整份索引。
- **分词**：拉丁词 + 中文双字；不引入分词库或分词模型（`DECISIONS.md` ADR-0009）。
- **拒绝误命中**：命中词数 < `max(1, ceil(0.4 × 查询词数))` 的片段直接丢弃；
  检索不到返回空列表，由上层说"没记过"（`REQ-F-089`）。
- **查询缓存**：`_ROWS_CACHE` 按索引文件 `mtime` 失效，缓存预分词片段
  （1 万篇重复查询从约 600ms 降到约 70ms）。
- **尚未暴露**：没有 `/api/kb/*`，也没有 `kb_search` 工具——P2/P3 接入。

### 3.8 长期记忆（记忆层，仅内核）

```text
每轮回答后（P3 接）
  → LLM 结构化抽取 → domain 过滤（只收日常）→ 去重合并 → data/memory/records.jsonl

每轮生成前（P3 接）
  → 常驻块：preference / fact 按衰减取前 8 条
  → 检索块：解析时间窗（今天/昨天/上周/2026-11-18）→ 时间过滤 + 内容打分 → top-6
  → format_for_prompt() 拼成两段注入 system prompt（每条带事件日期）

decay()（定时或写入后）
  → expires_at 到点 → expired
  → 分数 < 0.15 → archived（不再注入）
  → 归档/过期满 90 天 → 真删除
  → 全程写 data/memory/audit.jsonl
```

- **`date` 是事件发生日**，`created_at` 是写入时间；两者混用会让"昨天"永远答错。
- **语义记忆常驻**（偏好/事实），**情景记忆检索**（事件/日程/摘要）。
- **时间窗兜底**：解析出时间窗但内容词不重叠时，返回该窗口记录并按衰减排序。
- **遗忘**：`0.5^(龄期/半衰期)` × 重要度 × 命中强化；半衰期 日程 7 / 事件 30 / 事实 90 /
  摘要 45 / 偏好 180 天（`DECISIONS.md` ADR-0010）。
- **尚未接入**：没有 `/api/memory/*`，`voice_app.chat` 也还没注入记忆（P3）。

## 4. 接口契约

**唯一权威：[`API.md`](API.md)**——15 个 `/api/*` 端点的方法、请求/响应字段、状态码矩阵与数据模型都在那里。

本节只保留**跨接口的约定**，不重复端点细节（重复就会漂移：旧表缺 `/api/ocr`、`/api/avatar`，
还写了根本不存在的 `timings` 字段）：

- **错误信封**：`{"error": "...", "type": "..."}`，`type` 可省略；
- **响应头**：一律 `Cache-Control: no-store`；不设 CORS，同源访问；
- **鉴权**：无，默认只绑 `127.0.0.1`；
- **wav 注册表**：只保留最近 20 个，淘汰后 `/api/wav` 与 `/api/timbre` 变 404；
- **两个契约占位**：`POST /api/ocr` → 501，`GET /api/avatar` → 契约 JSON。

> 改 `/api/*` 时：先改 `API.md`，再改路由，同一提交；端点集合与 `server.py` 必须 1:1。

## 5. 线程模型

`ThreadingHTTPServer` 每请求一线程：

- **seam 注入（ticket 05 contract）**：`server.app()` 是**唯一组合根**，构造
  TTS/ASR/LLM/Tools 四个 adapter 并注入 `VoiceApp`；`voice_app` 不 import 任何
  具体模型类（`PiperEngine`/`StreamingASR`/`DeepSeekChat`）。未注入 → 经
  `providers` 模块 getter 落到 Null（`NullTTS`/`NullASR`/`NullLLM`/`NullTools`），
  调用即 fail-fast `ProviderNotConfigured`；脚本/测试可用 `providers.set_*()`
  （AvatarSink 范式）注入；
- TTS 引擎非线程安全（`TTSEngine` seam 不变式：调用方串行化）→
  `VoiceApp._tts_lock` 留在 `synth_wav` 串行化 `synth()`；引擎由组合根
  `server.app()` 经 `make_engine("piper", warmup=False)` 构造注入（ADR-0012，
  ticket 02 expand；构造不加载，加载仍在 `main()` warmup 首次 synth，
  保持原懒加载时序）；health `tts_loaded` 读引擎可选 `loaded` 属性
  （**模型常驻态，非构造**，与 `asr_loaded` 对称；Piper 懒加载 voice、
  SAPI 构造即就绪，无此能力的 adapter 记 false）；
- ASR 的 `_asr_lock` 已移入 `SherpaASR` adapter（ticket 03 expand，locality）：
  解码（bytes→float32/32768）/奇数长截尾对齐（API.md §2.3，不报错）+
  空/太短/太长守卫（0.1–30s）/计时都在 adapter 内，
  调用方可并发；adapter 由组合根 `server.app()` 构造注入，**构造不加载模型**，
  底层 `StreamingASR` 首次 transcribe/load() 才懒构造（保持原懒工厂时序；
  缺模型时 health `asr_loaded=false`，加载失败只在 warmup/首次识别）；
- `ConversationStore` 用 `RLock` 保护目录/元数据；文件原子替换；
- LLM/Search 每请求独立，无共享状态；Search 结果有 5 分钟内存缓存；
- 知识库构建/检索都在调用线程内完成；`_ROWS_CACHE` 是按索引 `mtime` 失效的只读缓存，
  没有跨线程写状态；
- `/api/wav` 仅保留最近 20 个。

## 6. 为什么保留“独立仓库”

原框架有自己的文档、验收和节奏；本仓库继续做快速验证。有效的约定（16k PCM、
ASR 尾静音、TTS 引擎锁、提示词/工具结构）后续可回填原框架，但不在这里修改它。

## 代码 ↔ 规范映射（2026-11-12 起）

实现区的每一块都对应规范区的一个组件与接口，改代码前先确认改的是哪个 `CMP`：

| 代码 | 组件 | 接口 | WP | 规范位置 |
| --- | --- | --- | --- | --- |
| `audio/`（`StreamingASR`、VAD、降噪） | `CMP-01` 语音前端 | `IF-01` | WP1 | `docs/system/docs/03-architecture.md` §3.1 |
| `ocr.py` | **`CMP-13` OCR 引擎** | **`IF-09`** | WP2 | 同上；**仅契约，未接引擎** |
| `voice_app.py` | `CMP-03` 认知引擎（编排） | `IF-02` | WP3 | 同上 |
| `llm.py` / `search.py` | `CMP-10` 推理 + 工具 | `IF-08` | WP3 | 同上 |
| `kb.py` | **`CMP-12` 知识接入** | **`IF-07`** | WP3 | 同上；**仅内核，无 HTTP/对话** |
| `memory.py` | **（无对应 `CMP`）长期记忆** | — | WP3 | `DECISIONS.md` ADR-0010；**规范区尚无 REQ，待补** |
| `store.py` | `CMP-09` 存储 | — | WP3 | 同上 |
| `tts/` + `synth_wav()` | `CMP-07` 播报器 | `IF-05` | WP4 | 同上 |
| `avatar.py` | **`CMP-14` 形象驱动** | **`IF-10`** | WP5 | 同上；**仅 Null 实现** |
| `server.py` | `CMP-02` 会话网关（B 线简化版） | — | — | `docs/system/docs/03-architecture.md` §3.3 `C4-02` |
| `static/app.js` | 浏览器界面 | — | — | 同上 |

两个"只有契约"的模块（`ocr.py`、`avatar.py`）是**故意留的接缝**：接口形状先按 `IF-09`/`IF-10` 定下来，
引擎和渲染器后接，调用方不用改。`/api/ocr` 返回 501，`/api/avatar` 返回契约，都是在说"这里还没实现"。
