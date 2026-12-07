# VoxDesk
> 一个跑在自己电脑上的**多模态助手**：**两入口 · 一脑子 · 三出口**。
> 说话或截屏进来，接本地知识库与大模型，声音出去、形象同步动、该动手时动手。

## 这个项目要做什么（Intent）

```
入口 ① ASR  语音 → 文本   ┐
入口 ② OCR  图像 → 文本   ┘→  脑子：LLM + 本地知识库  →  出口 ① TTS   说（可定制音色）
                                                        出口 ② 皮套人 演
                                                        出口 ③ 类 agent 做
```

## 它现在能做什么

- **语音输入**：
  - `F2` **按住**麦克风说话，松开自动停止并发送；
  - `F3` **按一下开始、再按一下停止**桌面音频；
  - 热键仅在页面聚焦时有效，也可直接点按钮。
- **多轮对话**
- **联网回答**：模型调用 `web_search` / `web_fetch`，回答带可点击来源；
- **朗读**：默认开启，可关闭；
- **本地会话**
- **声纹可视化**：`/voice` 展示希尔伯特波形、音色映射和伪残影。


## 文档阅读顺序（开发者 / Agent）

### 先读规范区（决定“该不该做、做成什么样”）

| 顺序 | 文档 | 解决什么 |
| --- | --- | --- |
| S1 | [`docs/system/README.md`](docs/system/README.md) | 文档区门面：四组 13 份怎么读 |
| S2 | [`docs/system/docs/01-scope.md`](docs/system/docs/01-scope.md) | 做什么、不做什么、**两入口三出口** |
| S3 | [`docs/system/docs/03-architecture.md`](docs/system/docs/03-architecture.md) | 14 个组件、10 个接口、8 条流程 |
| S4 | [`docs/system/docs/11-decisions.md`](docs/system/docs/decisions.md) | 什么还悬着（`DEC-0xx`）——动架构前必查 |

### 再读实现区（决定“怎么改代码”）

> 这是正常开发仓库，不是一次性 demo。先读文档，再改代码；不要只看 README 就直接开工。

| 顺序 | 文档 | 解决什么 | 什么时候读 |
| --- | --- | --- | --- |
| 1 | [`README.md`](README.md) | 项目是什么、能做什么、怎么跑 | 每次开工前 |
| 2 | [`docs/impl/ARCHITECTURE.md`](docs/impl/ARCHITECTURE.md) | 数据流、存储、线程模型 | 改任何链路前 |
| 3 | [`docs/impl/API.md`](docs/impl/API.md) | **接口契约权威**：15 个端点、字段、状态码 | 调接口/加端点前 |
| 4 | [`docs/impl/STATUS.md`](docs/impl/STATUS.md) | 当前能力、实测数字、已知缺口 | 判断“现在到底能做什么” |
| 5 | [`docs/impl/PITFALLS.md`](docs/impl/PITFALLS.md) | 46 个坑与修正 | 改音频/模型/前端/存储前 |
| 6 | [`docs/impl/PLAN.md`](docs/impl/PLAN.md) | P1 结果、P2/P3 优先级 | 排期和拆任务前 |
| 7 | [`docs/impl/DEVELOPING.md`](docs/impl/DEVELOPING.md) | 正常开发流程：分支、测试、依赖、发布 | 写第一行代码前 |
| 8 | [`docs/impl/SECURITY.md`](docs/impl/SECURITY.md) | 密钥、隐私、SSRF、数据、许可 | 动网络/文件/密钥前 |
| 9 | [`docs/impl/DECISIONS.md`](docs/impl/DECISIONS.md) | 关键架构决策与取舍 | 想改架构/换模型前 |
| 10 | [`docs/impl/GLOSSARY.md`](docs/impl/GLOSSARY.md) | 模型、运行时、英文缩写 | 读架构/写答辩/交接前 |
| 11 | [`docs/impl/PUBLISH.md`](docs/impl/PUBLISH.md) | GitHub 分支、安装包、发布 | 发布/演示前 |
| 12 | [`docs/impl/HANDOFF.md`](docs/impl/HANDOFF.md) | 原框架历史交接 | 只在追溯原框架时读，**不是当前 Web 规范** |

> 版本记录：[`CHANGELOG.md`](CHANGELOG.md)（代码版本线）。**文档区有自己的版本线**：[`docs/system/CHANGELOG.md`](docs/system/CHANGELOG.md)。发布前先看 `docs/impl/PUBLISH.md`。
>
> 当前 Web 运行路径是根目录的 `server.py`、`voice_app.py`、`static/`；`demo/`、`audio/scripts/`、
> `VoxDeskVoice/` 属于原框架历史内容，不是当前 Web 的启动路径，除非任务明确要求兼容原框架。



## 致谢 Acknowledgements
（过期）
本项目建立在以下开源工作和平台之上：

- **[VoxDesk](https://github.com/DongyueHAN/VoxDesk)**：原始语音框架、`audio/` / `tts/` 源码与 demo 基线；
- **[sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx)**：Paraformer 流式 ASR 推理；
- **[Piper](https://github.com/rhasspy/piper)**：本地中文 TTS；
- **[Silero VAD](https://github.com/snakers4/silero-vad)**：语音活动检测模型（项目内可选）；
- **[DeepSeek](https://platform.deepseek.com/)**：`deepseek-flash` 与 Search / Fetch API；
- **[DeepSeek Harness](https://github.com/deepseek-ai/deepseek-harness)**：系统提示词分层结构的参考。

感谢原 VoxDesk 项目与上述开源作者。

## 许可
（过期）
- 本仓库包含从 **VoxDesk** 合并的 `audio/`、`tts/` 代码；上游采用 **GPL-3.0**，
  因此这部分及整体分发需遵守 GPL-3.0；GitHub 分支根目录保留上游 `LICENSE`。
- **Piper** 采用 GPL-3.0；使用/再分发 `tts/` 时需保留其版权与许可声明。
- `sherpa-onnx`、Paraformer、Silero VAD 等依赖和模型权重遵循各自上游许可证；
  模型文件不随本仓库分发。
- **DeepSeek API** 的调用与生成内容受 DeepSeek 服务条款和隐私政策约束。
- 公开再分发前请保留 `LICENSE`、版权声明与第三方 NOTICE，并自行核对模型权重许可。
