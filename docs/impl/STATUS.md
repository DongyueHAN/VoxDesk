# 已实现功能（STATUS）

> **2026-12-07 耳机插话增量**：本地独立分支基于已推送60b67e5，完成播报前准备收音、独立开口确认、停播后完整收取新请求和可重复插话；原模式/F2保留。190项Python、18项控制/媒体、9项浏览器核心与长监听检查及真实DeepSeek/Piper通过。用户反馈不丢首字、声音停止、不重复回答。完整人工场景表、噪声误触发与物理停声延迟仍待测。阶段结果见 [HEADPHONE_BARGE_IN.md](HEADPHONE_BARGE_IN.md)。无新增推送/合并。

> **2026-12-07 连续对话**：在0c19c3f上新增连续半双工控制器；181项Python、9项控制/媒体定向测试、11项连续浏览器检查及原6项单轮/F2检查通过。浏览器用假麦克风、真实ASR/VAD/Piper和本地脚本LLM；真麦克风待测，用户暂不方便说话。设计、证据及8816试用入口见 [CONTINUOUS_DIALOGUE.md](CONTINUOUS_DIALOGUE.md)。

> **2026-12-06 增量**：`codex/auto-turn-main-compat` 基于main/7a048ed接入单轮自动输入，适配Provider与`_persist`；181项Python测试、分帧、真实模型/HTTP、DeepSeek/TTS、浏览器假麦克风/F2回归通过。旧v1分支曾获用户无明显bug反馈；本兼容分支尚未新增人工麦克风验收。证据及工程差异见 [AUTO_TURN.md](AUTO_TURN.md)。B仅为可选策略，不是已证实升级。
> **2026-11-12 起按工作包看**（六 WP 划分见 `docs/system/docs/12-team-and-workpackages.md`）：
>
> | WP | 模块 | 现状 |
> | --- | --- | --- |
> | WP1 听 | ASR | ✅ 可用（`§1` 第 5 项；CER 24.3% 未达标） |
> | WP2 看 | OCR | ⬜ 未开始（`ocr.py` 契约已落，`/api/ocr` 返回 501） |
> | WP3 脑 | LLM + 知识库 | 🟡 云端 DeepSeek 可用；知识库**内核已落**（`kb.py`），未接 HTTP/对话 |
> | WP4 说 | TTS + 音色 | 🟡 Piper 可用；音色库未做 |
> | WP5 演 | 形象 | ⬜ 未开始（`avatar.py` 为 `NullAvatar`，`/api/avatar` 可查契约） |
> | WP6 做 | 工具 / agent | 🟡 仅 `web_search` / `web_fetch` |
>
> 下面的按功能列表是 w0.6 的原始记录，仍然有效。


> 最后对齐：2026-11-06 01:00 · 版本 **w0.6**
> 判断标准：**能通过命令/浏览器验证**，不靠“我记得能跑”。

## 1. 现在能跑什么

| # | 功能 | 验证方式 | 实测 |
| --- | --- | --- | --- |
| 1 | 新对话应用 | 打开 `http://127.0.0.1:8800/` | HTTP 200；通用/陪伴两种模式 |
| 2 | 文字多轮 | 连续发消息 | 服务端按会话读历史；回答可引用前文 |
| 3 | 麦克风语音输入 | 按住 F2 / 点语音按钮 | 假麦克风实测：录音→ASR→自动发送→回答 |
| 4 | 桌面音频输入 | F3 按一下开始 / 再按一下停止；或点桌面按钮 | 浏览器 `getDisplayMedia`；需共享时勾选音频；F3 切换逻辑已用 stub 流实测 |
| 5 | ASR 服务 | `POST /api/asr`（16k PCM16） | 6.5s 音频 868–953ms；首字 98–154ms；带尾静音 |
| 6 | DeepSeek 回答 | `POST /api/chat` | `deepseek-flash`（V4.1-Flash-1017）；文本 1.2–1.6s |
| 7 | 联网工具 | 问“现在是北京时间几点？” | 2 次工具调用（search+fetch），约 18s；答案可核对，5 个来源 |
| 8 | 默认朗读 / 可关闭 | 开关“朗读” | 开：生成 wav 并播放；关：后端跳过合成 |
| 9 | TTS | Piper 本地模型 | 5–6s 语音约 0.38–0.90s（本地） |
| 10 | 本地会话 | `data/chats/*.json` | 刷新/重启后仍在；多轮 2/4/6 条验证 |
| 11 | 存储上限 | 临时目录/接口 | 30 活跃→新建 409；1MB→拒绝追加；100 归档→自动删最旧 |
| 12 | 归档/恢复/删除 | `POST archive/restore`、`DELETE` | 服务端实测通过；前端有对应按钮 |
| 13 | 陪伴模式 | 切换模式 | 文字框/发送隐藏；语音输入可保存 |
| 14 | 声纹可视化 | `/voice` | w0.3/w0.4 功能保留；`/api/chat` 继续返回 `timbre` |
| 15 | 模型本地化 | 停外部源码 | `audio/`、`tts/` 源码 + 模型都在本仓库 |
| 16 | 知识库索引与检索 | `python kb.py --build` / `--search "词"` | 本仓 `docs/` 43 篇 → 682 片段；命中带 `path:起-止行` |
| 17 | 长期记忆（内核） | `python memory.py --add / --search / --decay` | 事件/日程/偏好三类写入；"昨天早饭"命中 11-18；"明天有什么安排"时间兜底命中；技术内容被域过滤拒收 |
| 18 | Provider seam（换模型只动 adapter） | 169 项单测 + 端口 8805/8806 冒烟 | **已落地**（ADR-0012，tickets 01–05 + code-review 修复）：编排只依赖 `ASRProvider`/`LLMProvider`/`TTSEngine`/`ToolExecutor` 抽象；`server.app()` 唯一组合根；未注入 Null fail-fast；≤3 轮工具循环唯一实现 `providers.run_tool_loop`；`_tts_lock` 留 `synth_wav`、`_asr_lock` 在 `SherpaASR`；奇数长截尾对齐（API.md §2.3）、`tts_loaded` 反映模型常驻态（可选 `loaded`，与 `asr_loaded` 对称）、`llm()` 访问器命名统一 |

## 2. 不能跑 / 只做了一半

| 项 | 现状 | 缺口 |
| --- | --- | --- |
| 流式 token / 边生成边播 | 整段返回，等待期间显示“思考中” | P2：SSE + 分句 TTS |
| 打断播报 | 可选耳机模式闭环可用，用户固定策略短验收反馈正常 | 噪声/B人工体验/实际停声延迟待测；外放/生成中插话/附和识别/旧回答恢复未做，见HEADPHONE_BARGE_IN |
| 系统级热键 | 仅页面聚焦时；F2 按住、F3 切换 | 浏览器不能注册全局热键；需原生壳 |
| 桌面音频兼容性 | 代码已接 `getDisplayMedia` | 未在真机/多浏览器系统音频上验证 |
| ASR 准确率 | 外部 Paraformer 模型 | 自有语料未重新验收；按结果可能有错字 |
| 时间问题延迟 | 约 18s（2 轮工具） | P2：减少一次模型往返或换工具策略 |
| 1MB 上限后的体验 | 报错提示归档/新开 | 自动续聊/摘要未做 |
| Vtuber | 未实现 | 本轮明确不做 |
| 移动端 | 响应式 CSS | 未真机验证 |
| 依赖环境 | 先用外部 demo venv | 本地 `.venv` 未建；`requirements.txt` 已给 |
| 知识库接入对话 | 只有内核与 CLI；模型还不会调用它 | P2：`/api/kb/*`；P3：`kb_search` 工具 |
| 向量检索 | 只有 BM25 全文 | 规范区 `ADR-0009` 定的第二版（先全文、后混合） |
| 知识库召回率 | 双字切分，未按查询集评测 | `REQ-F-087` 的 `Recall@5 ≥ 80%` **未验收** |
| 记忆抽取 | 只有内核；记忆靠手工/测试写入 | P3：LLM 结构化抽取 + 域标签交叉校验 |
| 记忆注入 | `format_for_prompt()` 可用，但 `voice_app.chat` 尚未调用 | P3：注入 system prompt |
| 记忆的接口与界面 | 无 `/api/memory/*`，无前端 | 未排期 |

## 3. 文件与规模

| 文件 | 行数 | 作用 |
| --- | --- | --- |
| `server.py` | 325 | HTTP 路由、静态、ASR/chat/chats/timbre；唯一组合根 `app()` |
| `voice_app.py` | 458 | ASR → LLM → 存储 → TTS 编排（只依赖 Provider 抽象） |
| `providers.py` | 574 | Provider seam：ports/Null/get-set + adapter + 共享工具循环 |
| `llm.py` | 149 | DeepSeek Chat 纯单轮 transport（循环在 providers） |
| `search.py` | 174 | Search/Fetch API + 缓存 + 防缓存抓取 |
| `store.py` | 273 | 会话 JSON、1MB/30/100、归档清理 |
| `kb.py` | 476 | 知识库索引/检索内核（`IF-07`）：增量建索引 + BM25 |
| `memory.py` | 664 | 长期记忆：写入/检索/遗忘（`ADR-0010`） |
| `tests/test_kb.py` | 246 | `kb.py` 单测（27 项，stdlib unittest） |
| `tests/test_memory.py` | 308 | `memory.py` 单测（40 项，不接 LLM） |
| `tests/test_chat_orchestration.py` | 550 | chat 编排 seam 测试（27 项，fake 经 Provider 接口注入；取代临时特征化 23 项） |
| `tests/test_tts_seam.py` | 319 | TTS seam 测试（15 项，含 tts_loaded 常驻态 5 项） |
| `tests/test_asr_seam.py` | 421 | ASR seam 测试（26 项，含奇数长截尾 2 项） |
| `tests/test_llm_seam.py` | 554 | LLM seam 测试（34 项，共享循环/懒构造/组合根） |
| `prompts.py` | 95 | DSH 风格提示词 + 工具 schema |
| `static/app.html` | 105 | 对话应用骨架 |
| `static/app.css` | 309 | 通用/陪伴样式 |
| `static/app.js` | 928 | 会话、录音、TTS、联网 UI |
| `audio/`、`tts/` | — | 从外部复制，源码结构不变 |
| 模型 | 288.7MB | 本机复制，gitignore |

> 行数按当前文件统计。

## 4. 存储规则（已实现）

| 限制 | 值 | 到达时 |
| --- | --- | --- |
| 活跃会话 | 30 | 新建 409，提示归档/删除 |
| 单会话 | 1MB（JSON 字节） | 追加 413，提示归档并新开 |
| 归档 | 100 | 新归档时自动删最旧归档 |
| 活跃删除 | 永不自动 | 仅用户操作 |

- `data/chats/<uuid>.json`、`data/archive/<uuid>.json`；原子写。
- 浏览器只存模式/朗读/联网/最近会话。
- 不存音频；朗读按文本重新合成。

## 5. 实测数字（本机）

| 指标 | 数值 |
| --- | --- |
| 启动预热 | ASR 约 0.9s + TTS 3.5–3.8s（含真合成） |
| ASR 6.5s 音频 | 868–953ms；首字 98–154ms |
| ASR seam 冒烟（10.05s 模型自带 test wav，16k mono） | asr_ms 683–1380ms；首字 79–211ms（2026-12-06，ticket 03，worktree provider-seam-03，端口 8803） |
| LLM seam 冒烟（端口 8804，无 warmup，speak=false） | web=false llm_ms 410；companion emotion_ms 345（positive）；web=true 时间问题 tool_rounds=2、6 来源、llm_ms 14659，答案与实时时钟一致；health 首次对话前 model=null、对话后 deepseek-flash（2026-12-06，ticket 04，worktree provider-seam-04） |
| 文本对话 | 1.2–1.6s（LLM 0.9–1.3s） |
| TTS | 0.38–0.90s（文本长度相关） |
| 时间问题 | 约 18s；答案与实时时钟页一致，5 个来源 |
| 页面大小 | `/` 4.7KB、CSS 15.4KB、JS 28.2KB、`/voice` 48.7KB |
| 存储测试 | 30/1MB/100 均通过临时目录测试 |
| 知识库建索引（本仓 `docs/` 43 篇） | 336.8ms；682 片段；索引 480KB；无改动重建 23.0ms |
| 知识库 1 万篇全量建索引 | 冷缓存 111s / 热缓存 6.5s（验收线 5min，**通过**） |
| 知识库 1 万篇单篇增量 | 0.9–2.4s（验收线 5s，**通过**） |
| 知识库检索 1 万篇 | 87ms 冷 / 72ms 热（预分词缓存后） |
| 单测总量 | 169 项 / 1.7s（`unittest discover -s tests`：知识库 27 + 长期记忆 40 + chat 编排 seam 27 + TTS seam 15 + ASR seam 26 + LLM seam 34；2026-12-06，provider-seam-review-fix worktree；code-review 修复新增 tts_loaded 常驻态 5 项 + 奇数长截尾 2 项替换原"奇数→400"1 项） |
| contract 冒烟（端口 8805，ticket 05） | 预热 ASR 1023.2ms + TTS 2705.0ms；general web=false llm_ms 451；companion+speak emotion=positive（emotion_ms 361.6）、tts_ms 222.8、wav 335916B（/api/wav 200）；web=true 时间问题 tool_rounds=3、6 来源、llm_ms 25794，答案与实时时钟一致（14:08）；/api/asr 10.05s 模型自带 test wav asr_ms 1628.1、首字 326.6；health 首次对话前 model=null、对话后 deepseek-flash；31st 新建 409；归档/恢复/删除/刷新 GET 通过；`/`、`/voice` 200（2026-12-06，worktree provider-seam-05） |
| code-review 修复冒烟（端口 8806） | 预热 ASR 1178.5ms + TTS 3299.7ms；**warmup 前 tts_loaded=false/asr_loaded=false（进程内实测），warmup 后均 true**；缺模型 PiperEngine loaded=false（单测钉死）；**奇数长 150079B（4.69s test wav 截尾 1 字节）POST /api/asr → 200**（asr_ms 678.9、首字 95.2、audio_s 5.19，非 400）；空 body/太短仍 400；general web=false llm_ms 594；companion+speak emotion=positive（emotion_ms 355）、tts_ms 760.5、wav 421932B（/api/wav 200）；web=true 时间问题 tool_rounds=1、5 来源、llm_ms 1656，答案与实时时钟一致（14:19）；health 首次对话前 model=null、对话后 deepseek-flash；`/`、`/voice` 200（2026-12-06，worktree provider-seam-review-fix） |
| 浏览器/CDP/热键/真麦克风 | **未验证**（ticket 05 与 code-review 修复均无浏览器环境；F2/F3、陪伴表情 UI、413 前端提示未跑真机；413 守卫由单测覆盖） |

## 6. 与原框架的差距

原框架 12 组件里，本仓库覆盖 `CMP-01` 的一部分（ASR，无 VAD/唤醒）、
`CMP-07` 的 Piper 合成（无队列/打断），以及展示层。`CMP-02/03/04/05/06/08/09/10/11`
均未实现；`CMP-12` 只有检索内核（`kb.py`），没有 HTTP 接口，也没有接进对话。
w0.5 额外做了浏览器端多轮存储、联网工具和陪伴模式，这些不在原 12 组件里，
但 PCM 约定、ASR 尾静音、TTS 锁、工具循环结构可回填。
