# 单轮自动话轮接入 · voxdesk-auto-turn-v2-main-compat

> 2026-12-07：可选连续模式在浏览器中逐轮调用本文件的单轮输入，播放结束后才续听；见 [CONTINUOUS_DIALOGUE.md](CONTINUOUS_DIALOGUE.md)。下文“下一轮重新点击”描述独立单轮模式，策略和后端接口保持。

日期：2026-12-06。基线：`origin/main/7a048ed`；分支 `codex/auto-turn-main-compat`；独立工作目录 `VoxDesk-auto-turn-main/`。从旧分支 `codex/auto-turn-input/2de30f0` 迁入功能并适配当前 Provider seam。本改动只接输入端，设计决策见实现 ADR-0013；原实现 ADR-0009 仍为主线知识库决策。原工作目录、分支及 8800 服务保持。

## 使用与边界

在页面底部选“固定等待 1376ms”或“冻结 B（工程接入）”，点击“开始一轮”。首次 SUBMIT 后关闭麦克风，将当时可用的 partial 交给原聊天、存储和整段 TTS；下一轮重新点击。取消按钮、Escape、隐藏页面、切换对话均取消本轮。F2 按住说话及 F3 桌面录音仍走原来的整段 `/api/asr`。

固定等待只是展示对照，不表示最优。B 有局部收益及反例，只作可选策略；本次接入验证不是研究效果评估。不在播报时监听、不打断、不提前起草、不调度 TTS。点击开始会停止当前播放。无非空文本不自动提交；30s 上限、3s 断流、队列过载均终止本轮，须重新开始。浏览器权限等待上限 60s。

## 接口与数据流

HTTP 接口的唯一权威为 [API.md §2.7](API.md#27-单轮自动输入) 与 §2.4：四个 `/api/turn/*` 端点负责启动、持续音频、快照与取消，`/api/chat` 扩展可选 `turn_id` 领取动作文本。本文件只记录实现取舍、数据流与验证，不另维护一份接口签名表。

AudioWorklet → 连续面积重采样 → 512 点/32ms → HTTP 上传 → 有界队列 → Silero VAD + 同一 ASR stream → 策略 → first → 停止真实采集 → 原 `submit()` → `/api/chat`。自动路径不调用 `transcribe()`，不 `input_finished()`，不补尾静音，不在提交后用离线最终转写修订输入。最后不足一帧保留在采集器中，取消/提交时丢弃，不构成 EOF 动作。

后端由独立输入线程消费。原 `ASRProvider.transcribe(bytes)` 保持；新增独立 `OnlineASRProvider.open_stream()` 产生只接受一帧并返回 partial、可无 flush 关闭的会话。Sherpa adapter 负责 PCM 解码、recognizer、同步/在线共用的 `_asr_lock`；自动话轮和 VoiceApp 均不访问其私有引擎或锁。`server.app()` 构造并注入 `TurnManager`、VAD/评分器 factory；VoiceApp 只接依赖，trace 经过现有 `chat -> _persist` 保存，七步聊天编排与同步 ASR 契约保留。未配置在线能力返回503，不回退离线识别。

B 评分在单线程 executor 中调用一个常驻、隐藏的独立 Python 进程。TTS 保留 `_tts_lock`。模型任务失败/超时明确报错，不静默切策略。提交后按原 JSON 原子写；user 消息加 `auto_turn`，记录动作文本、音频 cutoff、decision elapsed、epoch、text version、候选窗口、ready/消费时刻、丢弃原因及模型来源。运行日志不输出全文。音频不落盘，关闭后释放 ring；最多保留 8 轮元数据，每次 start 清理超过 60s 的旧轮。

领取后若 LLM/存储失败，该轮仍已领取，不能重试自动提交。页面保留文本，用户可手动重新发起；这是第一版至多一次语义，不保证外部调用恰好成功一次。

## 冻结语义与工程差异

来源为项目根目录 `experiments/frozen-replay-p03-20261206-v01/`。原件未修改：`policy.py` SHA256 `7a2c5e0cafea3165b55a9e738cde8d89b1ff4d0fc85e6cec85d782fdcadcbaab`，`run.py` SHA256 `c5bb7c4a2fc92cf37f5aaffeece7302afbf91d8ae36b1e2dbeda07715914fed0`。`turn_policy.py` 保留原 State 实现，测试逐字核对。

- 保留原发声起点修正、最小发声资格、speech epoch、192/384/608ms 精确候选、三点各 ≥0.5 且末减首 ≥0、非空 2400ms 兜底。
- 候选截取截至当前的最近 8s，左补零到 128000 点，无未来音频/右补音频；归一化及 Whisper 特征、Smart Turn 权重与线程配置复用冻结设置。
- 保留 1 active + 1 latest pending、pending 替换记录、恢复说话作废旧 epoch、ready 后等新音频帧消费、积压丢分、fixed/兜底优先次序。无新音频时不消费评分或作决定。
- 保留队列容量 8、积压上限 8 帧、256ms 过载终止。HTTP 一批帧全部可见后才消费，积压帧会跳过提交；不将批量输入假装为实时单帧。浏览器待上传队列另有 8 帧上限。

工程差异必须随结果解释：浏览器以连续面积重采样代替离线转换；设备降噪/增益会改变输入。HTTP/主线程延迟可能改变积压、候选覆盖和消费时刻。评分 `ready_elapsed_ms` 是父进程收到 IPC 结果的时间，包含传输开销。客户端由 Worklet 的首帧音频时间建立起点，用 AudioContext 时钟计算发送 elapsed（当前渲染量子不足帧尾时取帧尾）；不能用点击时的主线程起点猜音频帧尾。服务端以首包到达减客户端发送 elapsed 对齐，首包单向延迟未知，不能声称测得精确端到端时延。256ms 年龄以映射后的采集帧尾计，包括浏览器等待；比原回放仅生产者入队年龄更保守。元数据明确记录此规则。

主应用保持现有 NumPy 2.4.6 / ONNX Runtime 1.32.0 / sherpa-onnx 2.0.1；参考回放 NumPy 2.3.4 / ORT 1.23.2。因此 ASR/VAD 输入环境不是完整重现冻结环境，不承诺每帧浮点结果或动作时刻完全相同。B 评分子进程则固定 NumPy 2.3.4、ORT 1.23.2、Transformers 4.48.2、NumPy 特征后端。动作规则未调参；当前在线结果标 `voxdesk-auto-turn-v2-main-compat`，不可冒充原冻结回放或先前 v1 的逐轮验收。

## 环境与复现

主应用按原方式启动。B 另外设置两个进程级变量（不写入 `.env` 或 Git）：

```powershell
# 从课题根目录运行；本机复用现有冻结环境和权重。
$env:VOXDESK_TURN_PYTHON=(Resolve-Path '.\smart-turn-scheduler-20261126\.venv\Scripts\python.exe').Path
$env:VOXDESK_TURN_MODEL=(Resolve-Path '.\smart-turn-feasibility-20261126\smart-turn-v3.2-cpu.onnx').Path
Set-Location VoxDesk
.\out\start-local.ps1
# 通用环境使用 .\start.ps1；out/start-local.ps1 是本机已有的 eSpeak 中文路径绕过。
```

其他机器可按 `requirements-auto-turn.txt` 准备独立 Python 3.11 环境，设置上述变量。未设置时使用当前 Python 与 `audio/models/smart-turn-v3.2-cpu.onnx`；若不可用，只有 B 启动失败，F2/固定等待仍可用。权重 SHA256 必须为 `2bb026316b14a660486a75b1733cd3fbab8c2fd0314dc9af7be49f8cca967e4f`。不安装/下载模型，不改实验文件。

```powershell
# VoxDesk 目录
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_auto_turn.py -v
.\.venv\Scripts\python.exe -m unittest discover -s tests
node tests/test_turn_resampler.cjs
node tests/test_turn_worklet.cjs
# 真实 paced HTTP；--chat 会调用已配置 DeepSeek 并保存一轮，按需使用。
.\.venv\Scripts\python.exe tests/verify_auto_turn.py --url http://127.0.0.1:8800 --wav ../recordings/pilot/wav16k/padded_2s/01_normal.wav --policy fixed1376 --out out/auto-turn-work/fixed-local-http.json
```

API 回放与浏览器检查必须依次运行，避免同一单用户服务上争用活动轮。`tests/browser_auto_turn.cjs` 连接独立 Chrome 的 CDP 9336；使用现有 WAV 作为假麦克风，局部拦截 `/api/chat`，不发送浏览器测试文字到外部；实际聊天/TTS 单独验证。无需录新数据。

## 兼容分支验证证据（2026-12-06）

本机原始证据保存在忽略目录 `out/auto-turn-work/`，不提交录音、截图或会话 JSON。

| 检查 | 结果与证据 |
| --- | --- |
| 基线健康、语法 | 模型/密钥健康；规定的 Python 编译及 JS 语法检查通过 |
| 分帧/重采样 | 16k/44.1k/48k/96k，128 点及不规则/4096 点回调与连续输入逐样本一致；输出计数及独立积分参考通过 |
| 主线与兼容测试 | 未改动 main 基线169项通过；迁入后181项通过，含6项原自动话轮定向检查、6项在线 Provider/主线持久化/HTTP兼容检查；含冻结参考9个边界检查。日志 `.scratch/auto-turn-main-compat/{baseline,compat}-tests.log` |
| 评分一致性 | 现有 normal 录音 2848ms 前缀，特征 SHA256 `192d6fe9b45ddd03e4185e949f96e85632e57b3d6fc4f4d31220bf06e87ad348`、分数 `0.9823201894760132` 与参考逐值相等；`scorer-equivalence.json`。仅一个接入检查，不是泛化结果 |
| 固定等待实际 HTTP | normal 在 4032ms、静音 1376ms 提交；`fixed-real-http.json` |
| 停顿续说实际 HTTP | pause 在恢复发声后 epoch=1，5120ms 提交；`pause-real-http.json` |
| B 实际模型/HTTP | 三分均过阈值但斜率为负，保持 WAIT；在已有补 2s 录音上再显式加入最多 1000ms 测试静音，5056ms 走 2400ms 兜底；`b-fallback-http.json`。不能把人工静音当自然录音结尾 |
| 真实 DeepSeek + TTS | 用户已授权；存储文本与 first 一致，trace 保存，重复领取 409；WAV 下载为 RIFF；`fixed-real-http.json`。不以聊天回答质量作为验收指标 |
| 浏览器假麦克风 | 自动连续两轮、取消无发送、切换对话取消、F2 整段真实 ASR、已生成真实 WAV 浏览器解码播放通过；`browser.json`、`browser.png`。聊天接口在此用本地替身，避免混淆实测边界 |
| 浏览器启动时钟修复 | 保留源分支的Worklet/AudioContext时钟修复及独立Worklet测试；本兼容分支整套浏览器检查通过，验证断开期间音频时钟不计入采集、帧尾及混音 |
| 用户实际试用范围 | 旧 v1 分支于2026-12-06获得用户“两种自动模式没什么明显bug”的反馈；**本兼容分支尚未新增人工麦克风验收**，不能把旧反馈视为本分支逐项人工结果 |

本机隔离兼容服务使用 `http://127.0.0.1:8812/`，通过忽略目录下 `.scratch/auto-turn-main-compat/start_compat.py` 复用原目录的模型和密钥，data/out 均留在新工作目录。未复制或提交模型/密钥，也不覆盖8800服务。其他机器按原 `start.ps1` 流程准备模型与配置即可。

逐项人工复查步骤：打开兼容服务并允许麦克风。选固定等待，点击开始，说一句话并等待；再开始一轮，在句中短停后续说；第三轮开始后取消，确认不发送；再选 B 开始。最后按住 F2 说话、松开，确认文字和声音均返回。每轮结束后再点击开始。当前仅有表中列出的自动检查，本分支人工复查待做。

## PR 材料

标题：`feat: integrate single-round automatic input with main Provider seams`

F2 原本必须松键后整段识别；现在可额外点击开始一轮，由固定等待 1376ms 或冻结 B 工程接入策略自动首次提交。采用独立 AudioWorklet 连续分帧、有界输入队列、异步 B 评分与取消隔离，提交时冻结文本并由原聊天接口至多领取一次；沿用存储和整段 TTS。

基于 `main/7a048ed`，新增独立在线 ASR Provider 会话接口并由组合根注入，沿用新版七步聊天编排与 `_persist`；原同步 ASR、LLM/TTS seam、KB/记忆内核保留。HTTP 契约归入 API.md，实现 ADR 编号改为0013并更新统一索引。

已通过主线全套与兼容单测、分帧与异步检查、现有录音真实 paced HTTP、一次评分前缀一致性、真实 DeepSeek/TTS 及浏览器假麦克风/F2 回归。旧分支用户试用无明显 bug 的反馈保留为历史证据，本分支人工麦克风复查尚未执行。B 的策略与输入/IPC 差异见本文，不宣称效果升级。回滚本次提交即可移除新增入口，不改变原会话 schema 必需字段；旧版忽略 `auto_turn` 元数据。
