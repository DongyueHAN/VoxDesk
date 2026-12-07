# 可选耳机插话（2026-12-07）

本地分支 `codex/headphone-barge-in`，工作副本 `VoxDesk-headphone/`，基于已推送的连续对话 `60b67e5`。本轮只交本地代码与审查材料，不新增推送、PR或合并。实现ADR-0015；HTTP字段唯一权威为 [API.md](API.md) §2.4、2.7、2.8。前置兼容/连续分支尚未合并，审查增量使用 `git diff 60b67e5`，不把前置功能再算成本轮新增。

## 使用与实现

戴耳机，选择固定1376（默认）或动态话轮检测，点“耳机插话模式”。首轮说完自动提交；回答返回后先建立下一条在线ASR/VAD输入，至少一个32ms PCM帧已被后台处理才播放。播报中确认用户开口则立即停止旧声音，继续用同一输入流接收完整新请求，选定的结束策略提交一次并回答。新回答可以再次打断；无人开口则自然播完，保留已准备的输入轮继续等待。

- VAD连续3帧≥0.5（96ms采样证据）产生独立开口事件，不等partial，更不等句末提交。96ms是证据窗口，不是物理开口到听见停播的延迟承诺。ASR从该轮第一帧持续接收，不切流、不补送、不做EOF/尾静音转写。
- 每轮独立turn_id/ASR/VAD/策略，整段会话保持conversation_id。固定1376只作对照；B的State、192/384/608候选、三点约束、2400ms非空兜底以及队列/过期/ready消费沿用。耳机工程版本`voxdesk-auto-turn-v3-headphone`增加开口门控和监听生命周期，不称研究冻结回放或已证实升级。
- 原single采集上限30s保持；headphone先监听最多180s，确认后话语预算为开口起点之后30s，句中停顿不重置。首包60s、断流3s、8帧队列和256ms处理年龄仍执行。超限/过载/设备或网络错误暂停，不伪造提交、不自动重发；显式“恢复对话”新建一轮。
- `ContinuousDialogue`增加preparing阶段和run/operation/input-turn/response身份；`RoundPlayback`每条回复独立实例，`interrupted`为正常完成。自然ended与开口无论先后都保留原输入，旧ended/状态/请求不得复活旧声或重开新输入。停止/Escape/换会话/隐藏页面先失效run，再清理采集与播放。
- 回答生成期间不收音；朗读关闭时文字成功后准备下一轮。手动播放历史、手动停止声音仍沿用原来的暂停行为。原连续半双工、开始一轮、F2/F3入口保留。

## 中断记录与上下文

耳机请求才开启可选回复跟踪。旧助手原文完整保留，通过response_id将中断标记原子写到确切回复，保存interrupting_turn_id、音频播放位置/总长、原因和客户端时钟。相同输入轮幂等，不把迟到事件写到新回复。界面显示“播报已被插话打断”；下轮模型历史只补充：`此回复的语音播报被用户插话中断，实际听到的位置未知。` 不估计听到的词、不按百分比裁剪、不新增能力限制提示词。停播先执行，写标记异步进行，新请求须等待标记成功，失败则暂停。

诊断保留VAD音频起点/确认位置、服务器对齐单调时间、客户端收到/发出pause、提交及播放事件，均带turn/response/run标识。音频时钟和客户端时钟不能直接相减。耳机服务器事件最多512条，截断数明确且开口字段独立保留；前端最近256条事件可在`continuous.events`查看。音频不落盘。慢帧≥64ms及处理年龄过载有专门记录，不能将过载当策略收益。

## 阶段及验证记录

| 阶段 | 结果 |
| --- | --- |
| D1 基线/监听准备 | 190项Python与18项控制器/媒体检查通过；播放前确认真实PCM已处理，原F2/半双工浏览器回归见下表；真麦克风基线待人工 |
| D2 开口/预算/首段 | 定向检查通过：3帧确认与文本无关，1/2帧脉冲不确认，35.2s静音后连续帧逐样本不漏不重，短停恢复仅一个开口事件，监听/话语预算独立，原分帧检查通过 |
| D3 重复插话闭环 | 浏览器固定/B分别三次插话、四次回答通过；同会话唯一提交，精确旧回复标记，首段与后半句保留 |
| D4 回归/真实链路 | 自动化及真实DeepSeek/Piper通过；用户对固定策略短验收反馈“已测，正常”，并确认不丢首字、声音停止、不重复回答；底噪/键盘/咳嗽、B人工体验与实测停声延迟仍待验收 |
| D5 交付 | 本地代码、接口/设计、测试夹具、PR材料齐备；未推送或合并；人工反馈按下文限定范围记录 |

| 检查 | 证据与边界 |
| --- | --- |
| Python | `python -m unittest discover -s tests`：190通过；新增9项覆盖因果开口、预算、连续帧、短停、日志界限、持久化/模型历史、HTTP准确绑定与幂等 |
| 前端控制与媒体 | `node --test tests/test_continuous_dialogue.cjs tests/test_headphone_dialogue.cjs`：18通过；含3次重复插话、准备时开口、ended竞争、迟到响应/事件、标记失败、播放失败、显式恢复 |
| 连续重采样/Worklet | 16k/44.1k/48k/96k回调不变性、样本计数、独立参考、512点32ms分帧、时间戳和立体声混合通过 |
| 浏览器核心 | 9项通过，`out/headphone-work/browser-core.json`；固定/B三次插话，原半双工3轮同会话，关闭朗读、停止/Escape/换会话/隐藏、F2真实ASR。可控WebAudio麦克风，实际ASR/Silero/策略/存储/Piper，本地脚本LLM；0个未处理异常，不等同真耳机测试 |
| 长监听/自然结束 | `out/headphone-work/browser-budget.json`：收音超过35s，无开口/提交；40s测试静音播放器自然ended后保持相同turn，再完整接收请求；F2通过 |
| 无朗读边界复核 | `out/headphone-work/browser-text.json`：两轮文字回复后正常续听，无playback_ref/中断标记，F2通过；准备期间关闭朗读的开口竞争由定向检查覆盖 |
| 真实DeepSeek/Piper | `out/headphone-work/browser-real.json`通过；真实deepseek-flash连续两次回答，第一次播报被插话停止，新请求唯一提交且新WAV开始播放；确切旧回复标记通过。会话`fbf8e5c174334fb3929cd7bbf236d235`。该条使用可控音频输入，人工反馈另列下文 |

长监听初次在无后台节流禁用参数的headless Chrome中约30s出现`overload_processing_age`/`overload_frame_age`，按设计暂停且无重发；重启隔离浏览器并禁用后台节流后35s检查通过。失败记录`browser-attempt1-long-overload.json`、`browser-budget-attempt1.json`、`long-failure*.json`保留在忽略的out目录。由此不宣称负载下180s稳定性已验收，也没有放宽产品过载阈值。40s静音文件是预算/自然结束夹具，不是TTS长文听感。真实设备的调度表现仍待人工。

无朗读复核首次在首轮提交之前也遇到一次过载暂停，记录`browser-text-overload.json`，重新发起后通过；此项不归因于新无朗读分支，也不因此声称已排除所有调度/负载风险。

测试使用既有`recordings/pilot/wav16k/01_normal.wav`，同一录音按前/中/后段时间注入，不重采集研究数据，不修改原件。相同录音逐次提交文本一致用于检查切流丢字，不代表ASR准确率。按0.02/0.35/0.65播放比例开始注入，确认时刻另记录；临近真实自然结束的竞争由定向媒体检查覆盖。客户端收到确认到pause的逐次值及标识在浏览器JSON，物理停声目标需人工/音频观测，不能用pause调用替代。

本次6次有效停播的客户端同钟间隔（ms）：固定`[0.2,0.0,0.0]`，中位0.0、最大0.2；B为`[0.0,0.1,0.2]`，中位0.1、最大0.2。只说明收到确认后调用pause迅速，不是实际静音延迟或总体分位数。对应会话固定`6f94fb42d312493fa9697669c1abb819`、B`c95ae43d7c434e488931b0c0c2ca67dc`；35.2s监听轮`7ca6d5e3039a400f9094a81916845512`。源WAV SHA256：`0e113ce20b62e54ea751c895d223519478576e8b8c8030aa8ef902ca21d0a426`。

真实联调首次落在旧的受限测试服务上，DeepSeek返回WinError10013并正确暂停；清理重复实例，以唯一具备网络访问的本机服务重启后，上述真实联调通过。该环境失败记录保留为`browser-real-network-blocked.json`；未改API配置、模型或业务错误恢复逻辑。

## 复现与运行

常规运行仍为已配置ASR/VAD/Piper和DeepSeek环境中的`python server.py --host 127.0.0.1 --port 8822`；动态话轮检测还需原配置`VOXDESK_TURN_PYTHON`、`VOXDESK_TURN_MODEL`，设置和哈希见 [AUTO_TURN.md](AUTO_TURN.md)。缺配置时明确失败。工作树默认不复制模型和密钥；本机忽略目录`.scratch/headphone-barge-in/start_headphone.py`仅复用原VoxDesk模型与.env，不进入Git。

自动浏览器夹具可独立启动：

```powershell
# 已配置音频依赖；--model-root可指向另一份本地VoxDesk模型目录
python tests/serve_headphone_fixture.py --model-root ..\VoxDesk --port 8820
# 另启隔离headless Chrome，CDP端口9340，独立out内profile：
# --autoplay-policy=no-user-gesture-required --disable-background-timer-throttling
# --disable-renderer-backgrounding --disable-backgrounding-occluded-windows
$env:VOXDESK_TEST_URL='http://127.0.0.1:8820'
$env:CDP_PORT='9340'
$env:VOXDESK_TEST_WAV='已有录音的绝对路径'
node tests/browser_headphone.cjs --core-only
node tests/browser_headphone.cjs --budget-only
```

串行运行，勿同时操作8820、占用模型或同一CDP。夹具的聊天与上下文写在忽略的`out/headphone-test-data/`和`out/headphone-work/`，只使用测试音频。LLM固定本地回答，不使用云端凭证。真实链路的`--real-smoke`须切换到真实服务URL，会调用已配置API。本次用户已授权使用既有调试录音联调。机器上的Piper/espeak非ASCII路径绕过沿用AUTO_TURN说明，不新增音频依赖。

## 人工耳机验收

2026-12-07向用户提供固定1376短验收步骤：连续打断新回答3次（一次句中短停）、一次自然播完、最后停止。用户反馈“已测，正常”，并补充“不丢首字，声音停止，不重复回答”。记录为该短流程的人工正常反馈，不扩大为下列完整场景表或定量延迟/误触发评测通过；耳机型号和实际次数没有独立记录。入口继续保留供后续试用。

入口 **http://127.0.0.1:8822/**。戴耳机、允许麦克风，固定1376，点“耳机插话模式”，后续完整检查参考：

1. 问一个稍长的问题，播报中说出完整新请求（含句中短停），确认旧声停止、首字/后半句存在且只回答一次；连续打断新回答3次，再在后段插一次。
2. 三次无人插话正常播完，确认继续听；试关闭朗读、停止/Escape、换会话。重新开始前不得残留采集；B另试两轮。
3. 记录耳机型号/浏览器及明显误触发：安静、底噪、键盘声；咳嗽/“嗯”作为限制观察。约10次插话的小规模工程检查，未做则保留待测。

本轮不包含外放回声处理、附和/抢话语义分类、生成中插话、恢复旧回答、提前起草或TTS调度。真实环境误触发、ASR常见错字、B固有早提交风险分别记录，不改阈值掩盖；人工开口到实际静音延迟尚未测量。

## PR材料

标题：`feat: add optional headphone barge-in with continuous input and interruption history`

基线：`codex/continuous-dialogue` / `60b67e5`；头分支：`codex/headphone-barge-in`。建议draft，仅审本轮增量，前置分支合入后再调整base。

播报时用户提出新请求，原半双工需要等播完。新增显式耳机入口，在播放前准备输入，确认开口立即停播，保留完整新话语并仅提交一次；自然结束继续使用同一输入，新回答仍可打断。中断标记写到确切旧回复并进入模型历史；原F2/单轮/连续模式保留。验证如上；用户对固定策略短验收反馈正常，不丢首字、声音停止、不重复回答；完整人工场景表、实际停声延迟及噪声误触发仍待测。回滚本分支提交即可恢复60b67e5；旧会话无需迁移，旧客户端可忽略新增可选字段。
