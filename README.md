# VoxDesk

> 一个跑在自己电脑上的**多模态助手**：**两入口 · 一脑子 · 三出口**。
> 说话或截屏进来，接本地知识库与大模型，声音出去、形象同步动、该动手时动手。

## 为什么做（Intent）

| 层 | Intent |
| --- | --- |
| 项目意图 | 一份**求职简历项目**：证明端侧工程与系统编排能力 |
| 个人意图 | **边学边做**：每加一块就学会一块，不追求一次做对 |
| 市场意图 | 结合**兴趣与真实需求**：本地优先的语音入口，能开程序、查笔记、排任务 |
| 长期意图 | 做成一个**类似 neuro-sama 的"智能生命"**：持续在场、有记忆、有性格 |

> Intent 会变，Spec 跟着变，代码最后变。**顺序不能倒**——先写代码再补意图，就会得到"能跑但不知道为什么"的仓库。

## 形态

```
入口 ① ASR  语音 → 文本   ┐
入口 ② OCR  图像 → 文本   ┘→  脑子：LLM + 本地知识库  →  出口 ① TTS   说（可定制音色）
                                                        出口 ② 皮套人 演
                                                        出口 ③ 类 agent 做
```

## 边界与承诺

- **隐私**：音频全程不出本机；文字与搜索 query 发云端模型；不存音频。
- **非目标**：唤醒词常驻（作为唯一入口）、多渠道接入、多 Agent 编排、沙箱隔离、设备生态 / 智能家居。
- 当前阶段的规范与票板见下方文档地图；**现状以代码为唯一事实依据**，文档不复制现状。

## 怎么跑

Windows 11 + PowerShell：仓根 `.\start.ps1`。

### 陪伴通话：耳机话轮策略

在本机网页进入「陪伴」，接通前选「原版断句」「固定 1376ms · 耳机」或「语音判断结束 · 耳机」。
原版是默认；后两种先戴耳机测试，沿用通话的打断和播放逻辑，只替换输入端什么时候提交。
在线策略使用现有流式 Paraformer 和 Silero VAD，不能用录音完成后的整段转写替代动作文本。
挂断后才能切换策略。不要将此本地通话 WebSocket 直接暴露到公网。

冻结 B 复用原始 Smart Turn v3.2 CPU 模型（非 SmoothConv 版）。
评分环境用独立 Python 3.11 安装 `requirements-auto-turn.txt`：
设置 `VOXDESK_TURN_PYTHON` 为该环境的 Python 路径；把原模型放到
`audio/models/smart-turn-v3.2-cpu.onnx`，也可用 `VOXDESK_TURN_MODEL` 指向现有文件。
原模型 SHA‑256 为 `2bb026316b14a660486a75b1733cd3fbab8c2fd0314dc9af7be49f8cca967e4f`。
固定 1376ms 不需要评分环境。两种在线模式需要支持 AudioWorklet 的本地页面。

验证命令：`python -m unittest discover -s tests -p "test_call_endpoint.py" -v`。
真耳机联调时重点检查：停顿续说、播报中插话首字、两轮不串话，以及挂断不提交剩余音频。
这次接入不改变模型、阈值、打断策略或原版默认值。

### 组内通话测试：本地录音和抢答复核

只在本机地址（例如 `http://127.0.0.1:8800/call.html`）显示「组内测试」。默认不开启；
每次点击「组内测试」，填写匿名代号并确认后，只为下一通录音。可点录音状态随时停止。
正常通话的转写仍按原流程发给所选模型；测试录音不增加网络上传或服务端保存。

1. 正常说话。如果感觉被抢答，点「刚才抢答了」留书签，继续通话。
2. 挂断后点「查看测试记录」。选实际受影响的轮次，可连听它和下一段，再关联书签。
   若选「我还没说完」，可以补写本来想说的原话；这不是录音转写或人工端点真值。
3. 排除不想交的段，再导出到本机文件夹。浏览器不支持目录选择时可下载 ZIP。
   核对文件后再清空页面；本版不在刷新或关闭标签页后保存未导出的录音。
   已导出的旧副本不会随页面删除，需由测试者自行管理。不要把导出包放进仓库。

导出包含 `manifest.json`、`events.jsonl` 和 16 kHz 单声道 WAV。未排除的连续片段可按
`start_sample` / `end_sample` 串起来听，未提交的最后一段单列。编号按提交时的音频位置
切分，不是人工语义边界。静音时只保留送给系统的零值。标记时刻不等于提交时刻；
客户端、服务端、PCM 三种时间分别记；音频排程/起播估计不等于物理扬声器的实测。
`frozenB` 是「语音判断结束」在日志中的策略 ID，三组策略参数未变。
建议每次保留少量随机抽到的正常轮作人工复核；没点标记不是正确性的标注。

回归：`node --test tests/test_call_capture.cjs`；浏览器采集链路可用
`python tests/browser_call_capture.py`（需 Playwright + Chromium，使用测试双替身与虚拟麦克风）。

### macOS 清亮通话版

- 安装项目依赖后，通过 `VOXDESK_APP_PYTHON` 指向项目的 Python 环境。
- 在独立 Python 环境安装 `mlx-audio`，设置 `VOXDESK_QWEN_PYTHON` 指向该环境的 Python。
- 下载 Apple Silicon 版 [Qwen3-TTS 0.6B Base（MLX 8-bit）](https://www.modelscope.cn/models/mlx-community/Qwen3-TTS-12Hz-0.6B-Base-8bit)，用 `VOXDESK_QWEN_MODEL` 指向完整模型目录。
- 执行 `sh scripts/start-clear-local.sh`，打开 [本地清亮版](http://127.0.0.1:18834/)。右上角的「API 密钥」可以切换服务商。密钥仅写入当前本地实例的数据目录。

## 文档地图（阅读顺序）

| 顺序 | 文档 | 解决什么 |
| --- | --- | --- |
| 0 | [GLOSSARY.md](GLOSSARY.md) | 唯一术语表：产品语言 + 工程词 |
| 1 | [docs/adr/0001-single-file-sqlite-cqrs.md](docs/adr/0001-single-file-sqlite-cqrs.md) | 存储决策：单文件 SQLite 承载 CQRS |
| 2 | [docs/adr/0002-learning-at-session-boundaries.md](docs/adr/0002-learning-at-session-boundaries.md) | 学习决策：会话边界晋升 |
| 3 | [docs/adr/0003-event-log-beside-legacy-json.md](docs/adr/0003-event-log-beside-legacy-json.md) | 存储实现：事件库旁路与旧 JSON 会话共存 |
| 4 | [docs/adr/0004-implicit-signals-and-judge-boundary.md](docs/adr/0004-implicit-signals-and-judge-boundary.md) | 学习实现：隐式纠正信号与判断器边界 |
| 5 | [docs/adr/0005-single-changelog-and-unified-version-line.md](docs/adr/0005-single-changelog-and-unified-version-line.md) | 治理决策：单一变更记录与统一版本线 |
| 6 | [docs/spec/conditioning.md](docs/spec/conditioning.md) | A 线 spec：Persona / Policy / Skill / Recall |
| 7 | [docs/spec/tts-gsv.md](docs/spec/tts-gsv.md) | B 线 spec：GPT-SoVITS v5 HTTP 接入与托管降级 |
| 8 | [docs/spec/llm-providers.md](docs/spec/llm-providers.md) | C 线 spec：五厂商模板与 usage 归一化 |
| 9 | [docs/spec/deployment-demo.md](docs/spec/deployment-demo.md) | M2 spec：受控演示部署（口令/限流/免费额度/BYOK） |
| 10 | [docs/design/user-signals.md](docs/design/user-signals.md) | 尾注信号面设计 |
| 11 | [docs/tickets.md](docs/tickets.md) | 票板：M1（A/B/C/S 已完成）+ M2（D/F）+ 阻塞边、碰撞面 |
| 12 | [CHANGELOG.md](CHANGELOG.md) | 唯一变更记录（统一 v 版本线；历史 w 线与旧文档 v 线随文件保留） |

> 治理硬规定与文档取舍原则见 [AGENTS.md](AGENTS.md)；术语 / ADR 消费规则见 [docs/agents/domain.md](docs/agents/domain.md)；票板与脚手架分工见 [docs/agents/issue-tracker.md](docs/agents/issue-tracker.md)。

## 致谢 Acknowledgements

本项目建立在以下开源工作和平台之上：

- **[VoxDesk](https://github.com/DongyueHAN/VoxDesk)**：原始语音框架、`audio/` / `tts/` 源码与 demo 基线；
- **[sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx)**：Paraformer 流式 ASR 推理；
- **[Piper](https://github.com/rhasspy/piper)**：本地中文 TTS；
- **[Silero VAD](https://github.com/snakers4/silero-vad)**：语音活动检测模型（项目内可选）；
- **[DeepSeek](https://platform.deepseek.com/)**：`deepseek-flash` 与 Search / Fetch API；
- **[DeepSeek Harness](https://github.com/deepseek-ai/deepseek-harness)**：系统提示词分层结构的参考。

感谢原 VoxDesk 项目与上述开源作者。

## 克隆后启动（与作者本机体验一致）

随仓带：代码、原创角色立绘 `static/avatar/original/portrait.png`、清亮音色参考音频
`static/voice-previews/qwen-clear.wav`、启动与自举脚本。
不随仓带（自举补齐）：venv、Qwen3-TTS Base 8bit 权重（约 1.9G）、ASR/VAD 模型、**密钥**。

```sh
git clone -b feat/companion-call-clear-voice https://github.com/DongyueHAN/VoxDesk.git
cd VoxDesk
sh scripts/bootstrap_clone.sh --check
sh scripts/bootstrap_clone.sh
```

- 启动后开 http://127.0.0.1:18834/ ，在网页「API 密钥」填自己的 DeepSeek key；
  key 只落本地 `data/.env.web-deepseek`（gitignore），不进仓库。
- 端口：18834 网页 / 18835 通话 WS / 18836 清亮 TTS；可用
  `VOXDESK_HTTP_PORT` / `VOXDESK_CALL_PORT` / `VOXDESK_QWEN_PORT` 改。
- 18836 已有健康清亮服务时直接复用：不重复加载权重，也不会在本进程退出时把它带走。
- 非 Apple Silicon：MLX 不可用。macOS 可 `VOXDESK_TTS=say` 回落系统嗓音；
  Windows 走默认 SAPI/Piper 链。音色与清亮版不同，其余体验一致。
- 想听清亮音色的非 mac 用户：浏览器直接连一台已起服务的 mac（局域网/内网穿透）即可，
  听端不限设备。让**克隆的服务**远程连 mac 的 TTS 需要 `VOXDESK_QWEN_HOST`
  （现写死 127.0.0.1，仅 port 可配）——2026-12-09 用户拍板「先不动，登记限制」，未实装。
- 权重默认走 hf-mirror（`HF_ENDPOINT` 可改）；ASR/VAD 走 sherpa-onnx 官方 release。

## 许可

- 本仓库采用 **GPL-3.0**，依据是依赖链（2026-12-07 核实）：`piper-tts>=1.8.0` 解析到
  GPL-3.0-or-later 血统（[PyPI 官方元数据](https://pypi.org/pypi/piper-tts/json)，homepage 指向
  OHF-voice/piper1-gpl）；`tts/src/voxdesk_tts/engine.py` 实际 import piper；打包分发附带该 GPL 库
  即构成分发衍生作品，整体须遵守 GPL-3.0。仓库根目录 `LICENSE` 为 GPLv3 全文。
- **Piper** 采用 GPL-3.0（传染全仓）；使用/再分发 `tts/` 时需保留其版权与许可声明。
- `sherpa-onnx`、Paraformer、Silero VAD 等依赖和模型权重遵循各自上游许可证；
  模型文件不随本仓库分发。**音色 / 权重许可逐模型核对，仓库级 LICENSE 不算数。**
- **DeepSeek API** 的调用与生成内容受 DeepSeek 服务条款和隐私政策约束。
- 公开再分发前请保留 `LICENSE`、版权声明与第三方 NOTICE，并自行核对模型权重许可。


### 原创角色 Live2D 模型

陪伴页优先加载 `static/avatar/vox-chibi-live2d/`，可编辑的 Cubism 工程在
`assets/live2d/vox-chibi/vox_chibi.cmo3`。运行需要从 Live2D 官方 Cubism SDK 获取
`live2dcubismcore.min.js` 并放入 `static/vendor/`，该运行时沿用本仓库的本地安装方式。
加载失败会显示原立绘。当前闭眼边缘仍有少量残留，后续继续细调。
