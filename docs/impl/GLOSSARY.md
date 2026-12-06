# 模型与术语表（GLOSSARY）

> 给开发、答辩、交接共用。先区分“本地开源模型”和“云端非开源模型”。

## 1. 当前使用的模型 / 运行时

| 类别 | 模型 / 权重 | 运行时 | 许可 | 状态 | 说明 |
| --- | --- | --- | --- | --- | --- |
| ASR | Paraformer `sherpa-onnx-streaming-paraformer-bilingual-zh-en`（`encoder.int8.onnx` + `decoder.int8.onnx`） | `sherpa-onnx` + ONNX Runtime | Apache-2.0 | **主链路启用** | 16k 单声道、中英双语；约 237MB |
| VAD | Silero VAD v5 `silero_vad.onnx` | ONNX Runtime | 见上游 | **已放置，主链路未启用** | 约 2.3MB；当前 F2/F3 手动切分 |
| TTS | Piper `zh_CN-huayan-medium` | `piper1-gpl` + ONNX Runtime | Piper GPL-3.0；voice 许可见上游 | **主链路启用** | 22.05kHz、单女声、约 60MB |
| LLM | DeepSeek `deepseek-flash` | 云端 API | **非开源权重** | **主链路启用** | V4.1-Flash-1017；Chat Completions |
| 音色分析 | 无神经网络模型 | Python/NumPy 统计 | 本项目 | `/voice` 使用 | 80D log-mel + 频带统计；未加载 CAM++ |

补充：

- `sherpa-onnx`、`ONNX Runtime` 是推理运行时，不是模型。
- 当前**没有使用** CosyVoice、Whisper、BGE、CLIP、Qwen0.8B（CosyVoice3 / GPT-SoVITS 是 `DEC-116` 的接入目标，尚未实现）。
- 模型文件不随仓库分发，放在 `audio/models`、`tts/models`。
- 说话人/情绪分类：陪伴模式用 DeepSeek 极短分类调用，不加载本地情绪模型。

## 2. 术语与英文缩写

### 语音 / 音频

| 缩写 | 英文全称 | 中文全称 | 项目中的含义 |
| --- | --- | --- | --- |
| ASR | Automatic Speech Recognition | 自动语音识别 | 浏览器 PCM → 文字 |
| TTS | Text-to-Speech | 文本转语音 | 回答文字 → Piper wav |
| VAD | Voice Activity Detection | 语音活动检测 | 判断人声/静音；当前未接主链路 |
| PCM | Pulse Code Modulation | 脉冲编码调制 | 未压缩数字音频采样 |
| PCM16 | 16-bit Pulse Code Modulation | 16 位脉冲编码调制 | 16k/单声道/16bit 上传格式 |
| WAV | Waveform Audio File Format | 波形音频文件格式 | Piper 输出文件 |
| VITS | Variational Inference with adversarial learning for end-to-end Text-to-Speech | 变分推断与对抗学习的端到端语音合成 | Piper 声学模型路线 |
| Fbank | Filter Bank | 滤波器组特征 | 音色分析前端 |
| log-mel | Logarithmic Mel Spectrogram | 对数梅尔频谱 | 80D 音色特征 |
| CER | Character Error Rate | 字错误率 | ASR 评测指标 |
| RTF | Real-Time Factor | 实时率 | 处理耗时 / 音频时长 |

### 模型 / 架构

| 缩写 | 英文全称 | 中文全称 | 项目中的含义 |
| --- | --- | --- | --- |
| LLM | Large Language Model | 大语言模型 | DeepSeek `deepseek-flash` |
| API | Application Programming Interface | 应用程序编程接口 | `/api/*`、DeepSeek API |
| ONNX | Open Neural Network Exchange | 开放神经网络交换格式 | ASR/TTS 模型格式 |
| C4 | Context, Containers, Components, Code | C4 架构模型（上下文/容器/组件/代码） | 架构图分层 |
| SSE | Server-Sent Events | 服务器发送事件 | P2 流式文字输出方案 |
| RAG | Retrieval-Augmented Generation | 检索增强生成 | P3 记忆/知识扩展 |
| ADR | Architecture Decision Record | 架构决策记录 | 规范区 `docs/system/docs/adr/`、实现区 `docs/impl/DECISIONS.md`（两套独立编号，消歧见统一索引 `docs/system/docs/adr/INDEX.md`） |
| SSRF | Server-Side Request Forgery | 服务端请求伪造 | `web_fetch` 需要防护的风险 |

### Web / 数据

| 缩写 | 英文全称 | 中文全称 | 项目中的含义 |
| --- | --- | --- | --- |
| HTTP | Hypertext Transfer Protocol | 超文本传输协议 | 浏览器 ↔ 本地服务 |
| HTTPS | Hypertext Transfer Protocol Secure | 安全超文本传输协议 | 本地服务 ↔ DeepSeek |
| JSON | JavaScript Object Notation | JavaScript 对象表示法 | 会话文件格式 |
| UUID | Universally Unique Identifier | 通用唯一识别码 | 会话文件名 |
| UI | User Interface | 用户界面 | 浏览器对话界面 |

### 架构迭代（2026-12-05 增补）

| 术语 | 英文 | 项目中的含义 |
| --- | --- | --- |
| 模块职责 | module responsibility | 一个模块对外暴露的小接口背后承担的行为；对照分层（`CMP-`）与工作包（`WP`），一个模块职责对应且只对应一个分层/工作包 |
| Provider seam | provider abstraction seam | `ASRProvider` / `LLMProvider` / `TTSProvider` 三个抽象接口；模型作为 adapter 在其后切换（规范 `ADR-0005`、`IF-08` 已要求） |
| adapter | adapter | 在 seam 上满足接口的具体实现（一个模型/运行时）；一个 adapter = 假想 seam，两个 = 真 seam |
| seam | seam | 不改其内部就能替换行为的位置，即模块接口所在处（避免用"边界/boundary"） |
| 深 / 浅模块 | deep / shallow module | 深 = 小接口背后大行为；浅 = 接口复杂度≈实现。判据：deletion test（删掉它复杂度是集中还是只是搬家） |
| 加深机会 | deepening opportunity | 把浅模块变深的重构候选；`improve-codebase-architecture` 勘察产出 |
| 原地改（A） | deepen in place | 在现有 seam 上加深模块 + 按契约补未实现，不推翻分层/骨架（本轮方向，见实现 `ADR-0011`） |
| 重开（B） | rewrite | 按规范契约新建实现、旧线保活到替换验证（本轮否决） |
| 未接线内核 | disconnected kernel | 已建且有测试、但未接进 HTTP/对话主链路的模块（`kb.py` / `memory.py`） |
| ToolPort | tool port | 工具执行器的抽象接口（`execute(name, arguments)` + `schemas`）；search/未来 KB 工具是不同 adapter |
| 内部 seam | internal seam | 深模块实现内部、私有于其实现的 seam（如 LLM 共享循环背后的单轮 transport）；不经外部接口暴露 |
| 组合根 | composition root | 唯一构造并注入 adapter 的位置（本仓 `server.app()`）；accept dependencies, don't create them |

### 形象 / TTS 接入（2026-12-07 增补）

| 术语 | 英文 | 项目中的含义 |
| --- | --- | --- |
| VRM | VRM avatar format | 基于 glTF 2.0 的人形 3D 模型格式（`.vrm`）；许可是 VRM Public License 1.0 + 每模型内嵌 License Settings，**不是开源许可**（`DEC-117`） |
| three-vrm | @pixiv/three-vrm | pixiv 官方 three.js VRM 加载/驱动库（MIT）；v3 支持 VRM 0.x/1.0，浏览器 importmap + CDN ESM 可用（`DEC-117`） |
| viseme | visual phoneme | 口型单元；VRM 标准 5 元音 `aa/ih/ou/ee/oh`，本项目先由 TTS 音频 RMS 驱动 `aa`（`F-116`） |
| emotion canonical set | canonical emotion set | 形象情绪词表 `neutral/happy/confused/angry/surprised`（`REQ-F-102`）；`/api/chat` 现有 `positive/negative/neutral` 待统一（`PITFALLS` #47、`DEC-117`） |
| TTSEngine adapter | TTS engine adapter | 把独立本地 TTS 服务包装成 `TTSEngine`（`signature/voices/synth`）的适配器；WAV 边界与 `_tts_lock` 不变（`REQ-F-115`/`DEC-116`） |

> 战队名（BLG、DK、T1、KC）不是通用缩写；答辩演示中出现的 LPL/LCK/BO5/S16 属于电竞语境，不应写进工程术语。
