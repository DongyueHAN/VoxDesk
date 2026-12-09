# Changelog

本项目自 2026-12-08 起只有一份变更记录（ADR-0005）：根 `CHANGELOG.md`。
版本线统一为 `vX.Y.Z`（v3.3.0 起续号）；历史线已冻结：`w0.1–w0.9` 为 VoxDesk-Web 应用线，`v0.1.0–v2.4.3` 为合并前旧文档仓规范线（仅存 git 历史/tag）。
历史条目永不改写；2026-12-08 一次性删除重复/失效条目作为该规则的具名例外（ADR-0005）。

## [未发布] - 2026-12-09

- 新增仅 localhost 可见、每通主动开启的组内采集：连续麦克风录音、事后选轮标注、
  原话补记、相邻段试听与本地文件夹/ZIP 导出。无需自动上传或后台。
- 陪伴页的「冻结 B」显示为「语音判断结束」，内部 ID 与策略均保留。

- 陪伴通话可在接通前选择原版断句、固定等待 1376ms 或冻结 B。两个在线选项复用
  AudioWorklet、流式 ASR 和既有自动话轮状态机；原版仍是默认，原打断路径未更换。
- 冻结 B 缺模型、在线收音积压或音频序号异常时显式报错，不悄悄切回旧策略。
- 声明通话 WS 依赖；Silero 下载回退固定为与现有 VAD 封装兼容的 v5.1.2。

## [v3.5.5] - 2026-12-09

- 陪伴页优先加载原创角色的 Cubism 模型，接入口型、眨眼、转头与头发物理。模型加载失败时回落原立绘。
- 原创模型最大口腔深度由 0.65 收敛到 0.28，保留闭嘴状态。

## [v3.5.4] - 2026-12-09

- 登记音色平台限制（用户拍板「先不动」）：清亮合成依赖 Apple Silicon MLX，听端不限设备；
  Windows 克隆本地回落 SAPI/Piper；远程 TTS `VOXDESK_QWEN_HOST` 登记待办未实装（README）。

## [v3.5.3] - 2026-12-09

- `bootstrap_clone.sh` 网络自适应：探测本机代理端口（7890/1087/8118/10809），仅给下载步骤挂代理；
  hf-mirror 大文件走 xet CDN 不可达时回落 sherpa-onnx release；ASR/VAD 默认 hf-mirror 逐文件下载。
- 克隆验证实测：fresh clone `--check` 仅报 ASR/VAD 缺 → 全量自举后起 18844/18845、复用 18836 清亮 TTS；
  ws 探针 ASR 识别「这个项目的目标是什么」、3 段音频 441600B PCM、first_audio_ms=2685；
  原创立绘 `/static/avatar/original/portrait.png` 200（1392715B）。收克隆 app 不影响共享 TTS。

## [v3.5.2] - 2026-12-09

- 原创角色立绘 `static/avatar/original/portrait.png` 回库（v3.5.1 误按同人素材移除；实为原创角色，克隆者应看到同一形象）。
- 新增 `scripts/bootstrap_clone.sh`（`--check` 只检不装）：克隆后补齐不入库的 app venv、MLX venv（`scripts/qwen-clear-requirements.txt`）、Qwen3-TTS Base 8bit 权重（hf-mirror 默认）、ASR/VAD 模型，再启动清亮版；密钥仍不入库（网页「API 密钥」或环境变量）。
- `start-clear-local.sh` 复用已健康的清亮 TTS：不重复加载权重、不把共享服务挂在本进程 EXIT trap 上（修父 shell 退出带走 TTS 导致通话没声音）。

## [v3.5.1] - 2026-12-08

- 菲比立绘 `static/avatar/original/portrait.png` 移出版本库（公开仓版权风险），仅留本地；`.gitignore` 忽略 `static/avatar/original/`。缺图时 puppet-head 回落 Live2D（call.js onerror→probeLive2D）。

## [v3.5.0] - 2026-12-08

- 挂断后等待服务端释放通话位再开放重拨，结束时不等待已满的话轮队列。

- 网页「API 密钥」可更换受支持的服务商与密钥，保存或清除后自动重启 VoxDesk。密钥仅保存在本地运行数据目录，网页只查询配置状态。

- 陪伴通话的本地清亮配置使用选定的 Qwen 音色作为固定参考，独立启动脚本复用现有通话音频接口。

- 本地音色面板增加 Qwen3-TTS 1.7B VoiceDesign 三段原创中文试听，三段使用同一台词并对齐活跃语音响度。试听与通话引擎独立。

- 移除主页面顶栏重复的拨号入口。原创角色的头部与身体分开运动；口型根据合成 PCM 和播放时钟开合，通话中的静音段不再模拟开口。

- 陪伴通话增加原创 Q 版角色、本地试听、可折叠字幕和底部通话控制。原创角色使用分层浏览器动画，原有 Cubism 模型加载仍可作为备用。
- 播放期间按输出能量调整服务端打断阈值，并阻止低于阈值的回声进入转写。
- macOS `VOXDESK_TTS=say` 默认试听候选为 Flo，回退 Tingting，可用 `VOXDESK_SAY_VOICE` 覆盖。

- 通话页面读取服务端配置的 WebSocket 端口，支持用独立 HTTP 和通话端口启动本地实例。

## [v3.4.0] - 2026-12-08T17:05+08:00

**通话页与皮套人并入主线（MINOR，ADR-0006）**：v1（w0.11–w0.16，独立副本已真机验收）的「陪伴 = 主页面内嵌全双工语音电话 + Live2D 皮套人」移植到 w0.9 M1 基座；M1 全部功能保留。

### Added

- 通话链：`call_ws.py`（独立 WS 端口，`--call-port`/`--no-call`）、`call_session.py`、`call_dev.py`（EchoLLM 等演示 adapter）、`static/call.{js,css,html}`；`/call` 开发壳路由。
- 陪伴内嵌：`state.view` 与人格解耦、`enterCompanion/enterCall/onHangup/exitCall`、侧栏/顶栏「打电话」入口、`?callpreview=1|idle` 验收预览；陪伴态隐藏文字区/输入区/像素表情台；Escape 三分支与 F2/F3 屏蔽。
- 流式 seam：`LLMProvider.complete_stream`、`OpenAIChat.stream_chat`（SSE）、`DeepSeekLLM.complete_stream`（无流式 transport 降级整段）、`VoiceApp.chat_stream`（通话固定不联网、metrics 带 `first_token_ms`）。
- `SayEngine`（macOS say，零模型）＋ `make_engine("say")`；`VOXDESK_TTS` / `VOXDESK_LLM=echo` / `VOXDESK_DATA_DIR` 三个开发开关。
- 皮套人运行时安装位 `static/avatar/live2d/`（帽比 v1 资产；完整菲比组装中）＋ vendor 三件套；`.gitignore` 登记专有 Core 与 fan-art 产物不入库。
- `tests/test_call_session.py`（通话会话单测）；ADR-0006。

### Changed

- `_classify_emotion` 词表统一为 neutral/happy/confused/angry/surprised（与 avatar/前端/expression 一致）；三处旧 positive 断言改 happy。
- `tts` 包 `sapi`/`winsound` 懒导入（Mac/Linux 可导入包）；Windows 专属测试 4 项 `skipUnless(win32)`；`main()` 单测 `--no-call` 不绑真实端口。

### 校验

- Mac 全量：**804 跑 / 793 过 / 11 平台跳过**（含移植通话单测）。
- 通话 e2e 三轮（真 ASR+say 链路 / 服务端 VAD 打断 / 客户端打断）**PASS**，metrics 含 `first_token_ms` 与 `conversation_id`。
- headless 截图：陪伴 idle 与 speaking 态皮套人渲染正常（本地归档 assets）。
- 风险登记：Windows 交付路径（GSV/SAPI）未在本机验证。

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

