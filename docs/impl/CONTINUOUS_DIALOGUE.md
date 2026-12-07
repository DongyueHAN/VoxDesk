# 连续对话（2026-12-07）

分支 `codex/continuous-dialogue`，基于兼容分支 `0c19c3f`，提交 `60b67e5`。两分支已推送到 `DongyueHAN/VoxDesk`，尚未合并，本分支按依赖顺序审查。实现决策见实现ADR-0014。后续可选耳机模式独立说明见 [HEADPHONE_BARGE_IN.md](HEADPHONE_BARGE_IN.md)，不改变本页原半双工流程。

点“开始连续对话”，循环监听→首次自动提交→等待回答→本轮播完→下一轮监听。固定1376与动态话轮检测均保留，F2和“开始一轮”仍可独立使用。朗读关闭时文字回复成功即可续听；播报中关闭朗读会跳过剩余声音。每轮调用原单轮接口，新turn_id、新ASR/VAD/策略状态，首轮成功后沿用同一conversation_id。

## 实现

- `ContinuousDialogue` 只编排生命周期：listening/waiting/speaking/paused/stopped。没有新的HTTP接口、策略阈值、聊天服务或存储格式。
- `submit()` 对连续调用返回成功结果和播放完成Promise；不会以busy=false触发续听。回复期间没有麦克风，单轮提交先关闭轨道，再发送聊天。
- 每次连续回复独立创建audio实例；只有本实例的ended完成播放。拒绝播放、媒体错误、非预期pause/abort或120s等待超时进入暂停。旧实例事件无法完成新一轮。单轮/F2原播放入口保留。
- run对象身份隔离迟到响应，waiting阶段只接收一个turn_id。停止/Escape/换会话/隐藏页面先使run失效，再关闭采集和播放；重新显示页面不会自动启动。首轮或后续错误均不自动重试，须“恢复对话”。暂停时锁定本次策略，停止后才能改策略再开始。
- 连续请求45s超时。主动停止不撤销已送达服务端的聊天和保存，也不立即释放尚在等待的请求；待当前客户端请求结束后才启用恢复。超时/断网时服务端是否已完成可能未知，恢复不重发旧turn，避免自动重复提交。首轮响应丢失时可能已有服务端会话，重新开始需人工检查历史。
- 后台页面、手动播放历史声音或手动停止播报都不会偷偷续听；手动播放/停止播报进入暂停，停止连续对话则终止本次循环。期间单轮入口/F2不会抢开麦克风。

不实现播报时监听、插话、提前起草或TTS调度。现有整段聊天和Piper输出保持。

## 验证

| 检查 | 结果 |
| --- | --- |
| 原Python回归 | 181项通过，连续控制无后端业务改动 |
| 控制器/播放定向检查 | `node --test tests/test_continuous_dialogue.cjs`：9项通过，含三轮同会话/唯一提交、朗读关闭、迟到响应/ended、错误暂停/显式恢复、独立音频实例、播放超时及自然结束前pause事件 |
| 浏览器连续闭环 | 11项检查通过：固定有声3轮、固定无声3轮、动态话轮检测有声3轮均同会话/不同turn且各提交一次；9次采集开始均不在请求或播报期间。取消/迟到响应/旧ended、换会话/隐藏/Escape、网络/媒体/设备失败与显式恢复通过。`out/continuous-work/browser.json`；0个未处理异常 |
| 单轮与F2浏览器回归 | 原6项检查通过，包含单轮连续两次、取消、F2真实ASR、换会话取消、真实Piper WAV解码播放；`out/auto-turn-work/browser.json` |
| 真麦克风/扬声器听感 | **待测**。2026-12-07用户回复暂不方便说话，测试后再反馈；不将假麦克风测试当作人工验收 |

浏览器测试使用现有normal录音，在既有补2s版本后再明确追加1000ms测试静音以覆盖动态话轮检测兜底；夹具和来源哈希在`out/continuous-work/fixture.json`，不修改原录音、不入Git。实际跑Worklet、ASR、SileroVAD、策略、会话存储与Piper；LLM用本地脚本“收到。”保证短且确定的播报。网络/迟到响应/媒体错误用定向注入，不能声称这些测试验证了真实网络或人类听感。

```powershell
node --test tests/test_continuous_dialogue.cjs
node tests/test_turn_resampler.cjs
node tests/test_turn_worklet.cjs
# 专用CDP9338、隔离服务8814；不能与其他音频回放并行争用服务
node tests/browser_continuous.cjs
```

测试服务8814使用脚本回复；测试完成后已关闭。当前人工试用服务为 **http://127.0.0.1:8816/**，使用既有真实DeepSeek配置，通过忽略目录`.scratch/continuous-dialogue/start_continuous.py`复用原模型/环境；与原8800/8812分离。人工步骤：打开8816，选择策略，点击开始，连续完成三轮并确认声音结束后才重新亮起采集；试关闭朗读、停止/Escape及恢复。动态话轮检测另试一次。用户方便后反馈，当前保持人工待测。

PR标题：`feat: add continuous half-duplex dialogue with playback-aware rearm`。基线为`0c19c3f`，只审查连续控制器、播放完成隔离、必要UI挂接和验证；已推送，未发布或合并。真实网络超时后服务端是否已完成仍不可知，不自动重发旧轮；真实设备、权限及声音听感待用户验收。
