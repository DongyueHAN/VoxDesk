# Changelog

本项目从快速 demo 进入正常开发后，发布记录以本文 + Git tag 为准。
格式参考 Keep a Changelog；版本号按需使用 `w0.x` / SemVer。

## [w0.9] - 2026-12-08

### Added

- **A 线 · 定制层**：事件日志与投影（`events.py`，SQLite、中文检索、遗留 JSON 幂等回填 `source=migration`）、尾注信号面（`signals.py`，六按钮/属性多选纠正/额度显隐）、分类器（`classifier.py`，只分类不评审、稳定前缀提示）、晋升与版本（`promote.py`，会话边界/快照 diff/单条 Policy 停用/用户回滚）、编译注入（system 稳定前缀、mode→Persona）、回忆工具（`recall.py` + 每轮注入开关）、技能库（`skills.py`，索引常驻、`read_skill` 正文按需）；隐式纠正信号与「判断器认定」边界（ADR-0004）。
- **B 线 · TTS 后端**：`HttpEngine`（GPT-SoVITS POST /tts、原子落盘、缓存键）、`TTSConfig`（三后端配置切换、v5 权重钉死、可写 v5 YAML 生成）、`GSVSupervisor`（拉起/健康检查/崩溃重启/退出清理/GBK 日志）、`FallbackTTSEngine`（预热失败不阻塞、永久回落 SAPI、签名随活跃引擎变）。
- **C 线 · 厂商模板**：五模板数据表 + OpenAI 兼容共享 transport + claude 独立 adapter（system 顶层、x-api-key）；usage 归一化（三键 + 可选 `cache_hit_tokens`，缺失不产键）与落库/响应。
- **S 安全票**：`/static/*` 目录包含性校验 + 显式 bool 解析；`web_fetch` SSRF 五条校验（DNS 全量/私网回环/重定向链/响应体上限/公网 http-s）与 fake-ip 例外；预算耗尽强制末轮 DSML 标记清洗。
- 测试与验证资产：全量测试 804 passed / 4 skipped / 290 subtests；真实 DeepSeek golden set（隐式纠正红/绿、长度变短、golden harness `goldenset.py`）；假 HTTP 厂商/GSV 契约测试；headless Chrome CDP fixture 与真机 GSV/supervisor 验证脚本（临时产物不入库）。

### Changed

- 默认 TTS 引擎切为 `http`（GPT-SoVITS v5）；缺用户参考音频时组合根初始降级 SAPI，`server.prepare()` 预热失败不阻塞 Web 启动。
- `/api/chat` additive：`usage`（可 null）、可选 `regenerate_index`（就地重新生成）；`/api/health` additive：`tts_engine`/`tts_degraded`/`tts_service`。
- `voice_app` 聊天 system 前缀改为 Compile 输出（技能索引 > 规约 > Persona），`prompts.system_prompt` 保留为基线种子；`web=False` 只隐藏联网工具，`recall`/`read_skill` 保留；claude 模板工具轮降级为单轮无工具（不阻塞对话）。
- 事件库为新增旁路，会话 JSON 存储契约（30 活跃/100 归档/1MB/原子写）不变（ADR-0003）。

### Fixed

- S1：`/static/*` 路径穿越（`..`/编码/反斜杠/绝对路径/junction）与 `bool("false")` 判真；S2：`web_fetch` SSRF 与重定向链校验缺口（默认接入，探测失败降级告警）；S3：工具预算耗尽强制末轮 DSML 标记泄漏。
- 代码评审收尾（`8a166fa`）：补隐式纠正信号入口（M1 用户故事 1 此前无路径）、规则文本改可执行祈使句、重新生成就地替换不重复落库、工具边界、S2 重定向接线、术语与重复 helper 清理。
- `tests/test_tts_seam.py` 采样率断言按用户批准放宽为「引擎自报、下游只校验有效可播放」（契约变更，报告已登记）。

## [Unreleased] - 2026-12-07

### Changed

- 自动话轮策略的展示名统一为“动态话轮检测”，同步界面、提示及应用文档；兼容标识`frozenB`、历史数据和策略行为保持。

### Added

- 可选耳机插话：播放前准备在线输入，96ms VAD开口确认与既有结束策略分开；同一输入流保留首段，停止播报后完整收取插话并再次回答。180s监听/30s话语独立预算，run/operation/turn/response隔离迟到事件。新增可选response_id与确切回复的幂等中断标记，模型上下文保留全文并说明播报中断。实现ADR-0015；不改变原半双工默认行为。

- 2026-12-07：连续半双工对话控制器，逐轮新turn_id、同conversation_id，本轮播完才续听；关闭朗读后按文字完成续听。停止/换会话/隐藏页面隔离迟到事件；网络/媒体/设备失败暂停供显式恢复。实现ADR-0014，后端自动话轮策略保持。

- 单轮自动输入：固定等待1376ms / 动态话轮检测工程接入，独立AudioWorklet连续分帧、队列过载终止、取消/epoch隔离与唯一动作文本领取；保留F2/F3。
- 独立在线ASR会话接口；Sherpa adapter管理模型与共享锁，组合根注入TurnManager，沿用现有Provider seam与`chat -> _persist`。实现ADR-0013，API.md登记四个新端点及可选turn_id。
- 基于main/7a048ed的兼容检查及隔离真实模型/HTTP/浏览器回归；证据和人工验收限制见docs/impl/AUTO_TURN.md。

## [w0.7] - 2026-11-12

### Added

- **系统文档并入本仓**：`docs/system/` 以 `git subtree` 引入（保留文档历史），形成"一个仓两个区"
- `docs/system/docs/adr/ADR-0011-single-repo.md`：合仓决策，取代 `ADR-0010`（两仓独立）
- 根 `README.md` 增加 Intent 段（两入口 · 一脑子 · 三出口）与两区说明

### Changed

- 代码仓原有 10 份实现文档从 `docs/*.md` 移到 **`docs/impl/*.md`**，内容未改
- 根 `AGENTS.md` 改为"一个仓两个区"：代码行为以根文件为准，文档格式以 `docs/system/AGENTS.md` 为准
- `REQ-C-001` 由"只交付架构与图"改为"**文档区**只交付架构与图"
- `00-spec` §3 目录树标注"以文档区根为基准"

### Removed

- `demo.mp4`（33MB 演示视频）从工作区与索引移除；历史仍在，需要时从历史取

---
## [Unreleased]

### Added

- **`kb.py`**：知识库索引/检索内核（`CMP-12` / `IF-07`）——增量建索引（`mtime+size+sha1`）、
  CJK 双字 + BM25、返回带 `path:起-止行` 的片段、覆盖率门槛挡住偶然命中（`REQ-F-089`）
- **`tests/test_kb.py`**：27 项单测（stdlib `unittest`，零新依赖）
- **`memory.py`**：长期记忆内核（`ADR-0010`）——五类记忆（event/schedule/preference/fact/summary）、
  事件日期与写入时间分离、时间窗兜底检索、偏好与事实常驻注入、半衰期遗忘
  （日程 7 / 事件 30 / 事实 90 / 摘要 45 / 偏好 180 天）+ 审计日志
- **`tests/test_memory.py`**：40 项单测（不接 LLM，用固定数据验证"存得对、找得回、忘得掉"）
- **`docs/impl/API.md`**：HTTP 接口契约手册——15 个 `/api/*` 端点的请求/响应字段、状态码矩阵、数据模型、`IF-01~10` 到 HTTP 的映射，成为接口的**唯一权威**
- 正常开发文档：`docs/impl/DEVELOPING.md`、`docs/impl/SECURITY.md`、`docs/impl/DECISIONS.md`、`docs/impl/GLOSSARY.md`
- README 文档阅读顺序与 Agent 开工规则
- `docs/impl/DECISIONS.md` 新增实现 `ADR-0011`（架构迭代走 A / Provider seam 首候选）；`docs/impl/GLOSSARY.md` 增补架构迭代术语
- `docs/impl/DECISIONS.md` `ADR-0012`（Provider seam hybrid 形状：单动词入口 + 循环写一次 via 内部 seam + 复用 TTSEngine）；`docs/agents/` local markdown issue tracker 配置（`.scratch/` gitignored）
- **`providers.py`**：Provider seam 首个 ASR 切片（实现 `ADR-0012`，ticket 03 expand）——`ASRProvider` Protocol + frozen `Transcript`（text/audio_s/first_char_ms/total_ms）+ `NullASR`/`ProviderNotConfigured`/`ASRError`（是 `ValueError`，server 400 映射保留）+ `SherpaASR` adapter（解码/守卫/`_asr_lock`/计时入 adapter；构造不加载模型，懒加载保持原懒工厂时序）
- **`tests/test_asr_seam.py`**：26 项 seam 测试（FakeASR scripted Transcript、守卫/解码/并发/懒加载/懒兜底/组合根/缺模型路径）
- **`providers.py` LLM 切片**（实现 `ADR-0012`，ticket 04 expand）：`LLMProvider` Protocol（单外部入口 `complete(messages, *, tools, max_rounds=3, max_tokens=900, temperature=0.7) -> Reply`）+ frozen `Reply`（text/sources/tool_rounds/model/usage/llm_ms/first_token_ms 可空=流式预留）+ `ToolExecutor` port（execute+schemas）+ **共享 ≤3 轮工具循环 `run_tool_loop`（写一次、模型无关；内部 seam = 单轮 OpenAI-compatible transport）** + `DeepSeekLLM`/`SearchTools` adapter + `NullLLM`/`LLMError`（翻译 `DeepSeekError`，502 映射保留）+ `get_llm()/set_llm()`
- **`tests/test_llm_seam.py`**：41 项 seam 测试（ScriptedTransport 多轮 tool_call→final、ScriptedLLM/FakeTools 跨 seam、≤3 预算/强制 no-tool 末轮/异常回填/截断 12000/来源去重、emotion 复用 complete(max_tokens=8)、懒构造缺 key 路径、组合根注入）
- **`tests/test_chat_orchestration.py`**：27 项 seam 编排测试（ticket 05，取代临时特征化 23 项，replace-don't-layer）——ScriptedLLM/FakeTools/FakeTTS/FakeASR 全部经 Provider 接口注入，断言响应 dict/落盘/rollback/emotion 兜底/TTS 失败不丢文本/web 分叉/409/413/avatar 旁路 + contract 面（未注入 Null fail-fast、模块 setter、voice_app 无具体模型 import、web=True 经真共享循环端到端）
- `providers.py` 补 `NullTTS`/`NullTools` + `get_tts()/set_tts()`/`get_tools()/set_tools()`（AvatarSink 范式；ticket 05 contract，未注入 fail-fast `ProviderNotConfigured`）

### Changed

- `voice_app.transcribe` 经 `ASRProvider` seam（编排不再解码/持 ASR 锁，`_asr_lock` 移入 `SherpaASR`）；`server.app()` 构造注入 `SherpaASR`；chat 特征化测试改经 seam 注入 FakeASR（23 项保绿）；未注入时懒兜底保留（ticket 05 contract 删除）；`/api/asr` 响应字段不变
- `voice_app._answer`/`_classify_emotion` 经 `LLMProvider` seam 单入口（web=True 传 `ToolExecutor`，web=False tools=None 单轮；emotion 复用 `complete(max_tokens=8, temperature=0.0)`，无第二方法）；`llm.py` 缩为单轮 transport，`complete_with_tools` 变兼容 wrapper（委托 `providers.run_tool_loop`，ticket 05 删）；`server.app()` 注入 `DeepSeekLLM`（懒构造，缺 key 时 app()/health 照常）+ `SearchTools`；`Reply`→`AgentReply` 映射，`/api/chat` 响应 dict 形状与 502 wire 契约不变；chat 特征化 23 项未改保绿（懒兜底 `LegacyChatLLM`，ticket 05 删）
- 根 `AGENTS.md` 吸收文档区操作规约（§10）；`docs/system/AGENTS.md` 退役为指针（旧原件进 archive）；新增 `docs/system/docs/adr/INDEX.md` 统一 ADR 索引（保留两区，不翻 `ADR-0011`）
- `paths.py` 新增 `KB_INDEX_DIR`（`data/kb`）与 `MEMORY_DIR`（`data/memory`）；随 `data/` 一起 gitignore，语料与记忆原文不入库
- `ARCHITECTURE.md` 增加 §3.7 知识库数据流与线程说明；`STATUS.md` 更新 WP3、实测数字与缺口
- `AGENTS.md` §5 与 `DEVELOPING.md` §3 的验证命令加入 `python -m unittest discover -s tests`
- `ARCHITECTURE.md` §4 删除重复的接口表（已过期：缺 `/api/ocr`、`/api/avatar`，并写了不存在的 `timings` 字段），改为指向 `API.md` 并只保留跨接口约定
- `AGENTS.md` §2/§6、`README.md` 文档顺序、`DEVELOPING.md` §9 登记 `API.md`
- 发布流程改为以本仓主仓库 + GitHub Desktop 为准
- 明确 `web_fetch` SSRF、鉴权、CI、依赖锁定等待办
- **Provider seam contract（ticket 05，ADR-0012 落地收尾）**：`voice_app` 删 `tts()/asr()/llm_provider()/tools()` 懒兜底与旧 `llm()` 工厂，删具体模型 import（`PiperEngine`/`StreamingASR`/`DeepSeekChat`）——编排只依赖 Provider 抽象；未注入 → Null fail-fast（`ProviderNotConfigured`）；`server.app()` 唯一组合根（TTS `make_engine(warmup=False)`/`SherpaASR`/`DeepSeekLLM`/`SearchTools`，懒加载/缺 key/缺模型语义保持）；`_tts_lock` 留 `synth_wav`（硬约束 3）、`_asr_lock` 在 `SherpaASR`；`/api/chat`、`/api/asr` 响应形状与 400/502 映射**不变**（API.md 无需改）；163 项单测绿 + 端口 8805 全冒烟（数字见 STATUS §5；浏览器/CDP/热键/真麦克风未验证）
- `llm.py` 缩为**纯单轮 transport**（`DeepSeekChat.chat`/`ChatReply`/`DeepSeekError`/`get_api_key`）；编排直接用 seam 的 frozen `Reply`；文档同步：ARCHITECTURE（seam 注入/锁位置）、STATUS（能力 18 + 数字）、PITFALLS（#50 更新、#51/#52 新增）、DECISIONS（ADR-0012 Accepted·已落地）
- **code-review 廉价重构（行为保持）**：`run_tool_loop` 三处 7 字段 Reply 构造收敛为共享 `_reply_from`（循环仍唯一）；`voice_app.llm_provider()` 更名 `llm()`（与 `asr()/tts()/tools()` 命名一致，ticket 05 删掉的旧懒工厂名字已释放；构造器参数名不变），调用方/测试同步。TurnResult data-clump、对象 typing/getattr 形式化**暂缓**（未来候选）

### Removed

- `llm.complete_with_tools` 兼容 wrapper 与 `AgentReply`；`providers.LegacyChatLLM`/`CallableTools` 兼容 adapter（expand–contract 的旧路径，ticket 05）
- `tests/test_chat_characterization.py`（23 项临时特征化测试，monkeypatch 具体模型；由 `test_chat_orchestration.py` 27 项 seam 编排测试取代）；seam 测试中的懒兜底用例同步替换为 Null fail-fast/模块 setter 用例

### Known issues

- 联网"现在几点"预算用尽（3 轮）后强制无工具末轮，DeepSeek 把 DSML 工具调用标记写进 content，回复泄漏原始标记（**既有缺陷，非 seam 回归**：base `complete_with_tools` 与 seam `run_tool_loop` 差分环证实一致；`docs/impl/PITFALLS.md` #55）。本轮不修，转规范区 follow-up：`REQ-F-114` 可扩展工具调用（OS 时间工具 + 经 `ToolExecutor` 注册更多工具）/ `DEC-011` 工具扩展路线（`docs/system` v2.4.0，CHG-0232–0234）
- `GET /static/*` 未校验路径是否越出 `static/` 目录，`..` 段可读到仓库内任意文件（已实测）；待独立 fix PR
- `server.py` 的 `server_version` 仍为 `VoxDeskWeb/0.5`，与 `w0.7` 版本线不一致；待 chore PR

### Fixed

- **Provider seam code-review 修复（ADR-0012，provider-seam-review-fix）**：
  - `SherpaASR.transcribe` 恢复 base/API.md §2.3 奇数长**截尾对齐**契约（`raw[: len//2*2]`，不报错；先截断后 0.1–30s 守卫）——ticket 03 误改为"偶数长守卫→400"；seam 测试改断言截尾后转写（+截断先于 min 守卫用例）；API.md 未改（本就准确）
  - `/api/health` `tts_loaded` 改读引擎可选 `loaded` **模型常驻态**（`PiperEngine._voice is not None`、`SapiEngine` 构造即就绪），与 `asr_loaded` 对称；修复 `make_engine(warmup=False)` 构造即 true 的假阳性（缺模型/warmup 前现报 false）；构造器与模块 setter 注入都生效；新增 `LoadedStatusTests` 5 项
  - `TTSEngine` Protocol docstring 补不变式声明："引擎非线程安全，调用方串行化（_tts_lock 在 voice_app.synth_wav）；WAV 是边界，synth 只产出文件路径、服务端不播"（ADR-0012 决策 4，仅 docstring）
  - 文档同步：DECISIONS（ADR-0012 决策 1 措辞"截尾对齐"非"守卫拒绝" + 修复记录）、ARCHITECTURE（守卫/常驻态措辞）、STATUS（169 项 + 端口 8806 冒烟数字）、PITFALLS（#53/#54）；浏览器/CDP/F2/F3/真麦克风**未验证**（无浏览器环境）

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
