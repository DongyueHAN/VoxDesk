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

- **隐私**：音频默认不出本机、不存音频；仅显式 opt-in 例外（音色注册/云语音档/电话形态，逐次告知，见 ADR-0009）；文字与搜索 query 发云端模型；知识原件云解析须独立 opt-in。
- **非目标**：唤醒词常驻（作为唯一入口）、多渠道接入、多 Agent 编排、沙箱隔离、设备生态 / 智能家居。
- 当前阶段的规范与票板见下方文档地图；**现状以代码为唯一事实依据**，文档不复制现状。

## 怎么跑

Windows 11 默认准备 DSH 开发插件。使用 Node 22+ 和已装好 requirements.txt 的 Python 3.11+ 环境。在仓根运行以下命令。

~~~powershell
npm ci --prefix platforms/windows/arch/plugin --ignore-scripts
$env:VOXDESK_ROOT = $PWD.Path
$env:VOXDESK_PYTHON = (Resolve-Path .venv/Scripts/python.exe).Path
.\start.ps1
node --test tests/dsh.test.mjs
~~~

在继承上述环境的 DSH 0.3.0-rc.4 独立测试配置中加载 platforms/windows/arch/plugin。脚本不安装宿主、不修改日用配置。先在桌面组件选择服务商和模型，再从 VoxDesk 侧栏发送文字。需单独启动旧 Web 时用 .\start.ps1 -Web。

- 对话由 VoxDesk 管理。所选模型可能收到当前文本、上下文及召回内容。生成后的记录不随播放打断撤销。模型变更需要重新授权语音，旧历史授权无效。文字和语音各自维持会话，使用同一个 VoxDesk 事件库。离线 memory_lab 不接入生产路径。
- [Windows 构建说明](platforms/windows/README-source-review.md) 列出语音依赖和来源。缺语音资源时可单独验证文字。测试使用合成数据和模拟宿主，无需模型或麦克风。

### 离线记忆实验

从检出实验代码的仓根运行，使用 Python 3.11+、NumPy 和带 FTS5 的 SQLite。无需启动语音服务。默认使用合成开发集，不读个人聊天记录。

```powershell
python -m memory_lab --list
python -m memory_lab.matrix
python -m memory_lab --dataset zh --experiments EXP-0006 EXP-0012 --k 1
python -m memory_lab --dataset longmemeval --fetch --jobs 4 --experiments EXP-0004 EXP-0036 EXP-0037 EXP-0038
python -m memory_lab --dataset locomo --fetch --experiments EXP-0004 EXP-0032
```

`--fetch` 显式允许下载公开语料。用 `--data` 指定缓存目录，用 `--output` 指向可写的本地运行目录。默认分别为 `.scratch/memory-lab/data` 和 `out/memory-runs`。查看[实验约定与依赖](docs/spec/conditioning.md#离线记忆实验)和[首批成绩清单](memory_lab/results/receipts-001-007.jsonl)。

## 文档地图（阅读顺序）

| 顺序 | 文档 | 解决什么 |
| --- | --- | --- |
| 0 | [GLOSSARY.md](GLOSSARY.md) | 唯一术语表：产品语言 + 工程词 |
| 1 | [docs/adr/0001-single-file-sqlite-cqrs.md](docs/adr/0001-single-file-sqlite-cqrs.md) | 存储决策：单文件 SQLite 承载 CQRS |
| 2 | [docs/adr/0002-learning-at-session-boundaries.md](docs/adr/0002-learning-at-session-boundaries.md) | 学习决策：会话边界晋升 |
| 3 | [docs/adr/0003-event-log-beside-legacy-json.md](docs/adr/0003-event-log-beside-legacy-json.md) | 存储实现：事件库旁路与旧 JSON 会话共存 |
| 4 | [docs/adr/0004-implicit-signals-and-judge-boundary.md](docs/adr/0004-implicit-signals-and-judge-boundary.md) | 学习实现：隐式纠正信号与判断器边界 |
| 5 | [docs/adr/0005-single-changelog-and-unified-version-line.md](docs/adr/0005-single-changelog-and-unified-version-line.md) | 治理决策：单一变更记录与统一版本线 |
| 6 | [docs/adr/0006-demo-mode-defaults-and-byok-passthrough.md](docs/adr/0006-demo-mode-defaults-and-byok-passthrough.md) | 部署决策：受控演示默认值与 BYOK 透传形态 |
| 7 | [docs/adr/0007-borrow-openviking-paradigm-single-file.md](docs/adr/0007-borrow-openviking-paradigm-single-file.md) | 数据架构：借 OpenViking 范式自实现，单文件载体 |
| 8 | [docs/adr/0008-data-carrier-single-file-typed-projections.md](docs/adr/0008-data-carrier-single-file-typed-projections.md) | 数据载体：单文件 + 类型化投影 + 资产清单 |
| 9 | [docs/adr/0009-audio-leave-machine-explicit-opt-in.md](docs/adr/0009-audio-leave-machine-explicit-opt-in.md) | 隐私决策：音频默认不出机，显式 opt-in 例外 |
| 10 | [docs/spec/conditioning.md](docs/spec/conditioning.md) | A 线 spec：Persona / Policy / Skill / Recall |
| 11 | [docs/spec/tts-gsv.md](docs/spec/tts-gsv.md) | B 线 spec：Web GPT-SoVITS 与 Windows 小紫声线边界 |
| 12 | [docs/spec/llm-providers.md](docs/spec/llm-providers.md) | C 线 spec：五厂商模板与 usage 归一化 |
| 13 | [docs/spec/deployment-demo.md](docs/spec/deployment-demo.md) | M2 spec：受控演示部署（口令/限流/免费额度/BYOK） |
| 14 | [docs/design/user-signals.md](docs/design/user-signals.md) | 尾注信号面设计 |
| 15 | [docs/tickets.md](docs/tickets.md) | 票板：M1/M2 已交付（M2 范围重开讨论中）；已知偏差、未验证项、后续候选 |
| 16 | [CHANGELOG.md](CHANGELOG.md) | 唯一变更记录（版本线治理见 ADR-0005） |

> 治理硬规定与文档取舍原则见 [AGENTS.md](AGENTS.md)；术语 / ADR 消费规则与票板 / 脚手架分工见 [docs/agents/domain.md](docs/agents/domain.md)。

## 致谢 Acknowledgements

本项目建立在以下开源工作和平台之上：

- **[VoxDesk](https://github.com/DongyueHAN/VoxDesk)**：原始语音框架、`audio/` / `tts/` 源码与 demo 基线；
- **[sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx)**：Paraformer 流式 ASR 推理；
- **[Piper](https://github.com/rhasspy/piper)**：本地中文 TTS；
- **[Silero VAD](https://github.com/snakers4/silero-vad)**：语音活动检测模型（项目内可选）；
- **[DeepSeek](https://platform.deepseek.com/)**：`deepseek-flash` 与 Search / Fetch API；
- **[DeepSeek Harness](https://github.com/deepseek-ai/deepseek-harness)**：系统提示词分层结构的参考。

感谢原 VoxDesk 项目与上述开源作者。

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
