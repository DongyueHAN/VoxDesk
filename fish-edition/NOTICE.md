# 许可与来源

本项目延续小紫 DSH 插件源码的 GPL-3.0-only 许可。完整条款见 [LICENSE](LICENSE)。2026-12-20 首次组织跨平台开发协作规范及文本契约样例。保留各源文件、依赖及其原作者的版权和修改声明。

项目许可证不覆盖 DSH 宿主、模型权重、配套词表、第三方运行库、角色图或音频素材。此开发库不分发这些文件，也不宣称授权。新增依赖必须记录其版本、来源、许可及再分发要求。

## Windows 可选自然全双工

2026-12-23，white-polaris 按 GPL-3.0-only 贡献自研语音代码。包括从 voice-pet 的 voice/natural.py 引入的中文话轮策略、参考 voice/voxdesk.py 和 desktop/endpoint.py 编写的识别与评分适配，以及从融合原型迁入并修改的原生协议、调度、续说、插话与播放控制。仅限本仓库提交的源码。原插件沿用原有署名和许可。未引入外部研究仓库的模型训练代码、数据或角色素材。

[推理适配](platforms/windows/arch/plugin/voice/duplex/inference.py) 通过库 API 调用识别和评分，使用 NumPy 计算短时傅里叶变换、Slaney 标度滤波器组及对数梅尔特征。未打包第三方特征提取库、滤波器文件或模型实现。仓库仅提供集成源码、测试、配置、版本清单和文件摘要。下列外置组件由使用者另行获取。

| 组件及来源 | 固定版本 | 上游许可及再分发注意事项 |
| --- | --- | --- |
| [CPython](https://docs.python.org/3.13/license.html) | 3.13.x x64 | PSF License Agreement 及所附历史和第三方条款，保留许可和版权，修改版附变更摘要 |
| [NumPy](https://pypi.org/project/numpy/2.4.6/) | 2.4.6 | BSD-3-Clause、0BSD、MIT、Zlib、CC0-1.0。保留随包各项声明，另查 wheel 所含数学库和编译器运行库的独立条款 |
| [ONNX Runtime](https://github.com/microsoft/onnxruntime/blob/main/LICENSE) | 1.31.1 CPU | MIT，保留版权、许可及随包 ThirdPartyNotices |
| [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx/blob/master/LICENSE) 和 [sherpa-onnx-core](https://pypi.org/project/sherpa-onnx-core/2.0.1/) | 2.0.1 | Apache-2.0，另核对二进制所含运行库 |
| [FlatBuffers](https://github.com/google/flatbuffers/blob/master/LICENSE) | 26.12.11 | Apache-2.0 |
| [packaging](https://pypi.org/project/packaging/26.4/) | 26.4 | Apache-2.0 或 BSD-2-Clause，按所选条款执行 |
| [protobuf](https://pypi.org/project/protobuf/7.37.1/) | 7.37.1 | BSD-3-Clause |
| [流式中英 Paraformer 转换包](https://huggingface.co/csukuangfj/sherpa-onnx-streaming-paraformer-bilingual-zh-en) | int8 编码器、解码器及词表，按 PINS 锁定 | 模型卡标注 Apache-2.0。另核对卡片所列 ModelScope 原模型和词表条件 |
| [Pipecat Smart Turn](https://huggingface.co/pipecat-ai/smart-turn-v3) | v3.2 CPU ONNX，按 PINS 锁定 | 模型卡标注 BSD-2-Clause |

若另行打包，Apache-2.0 组件须附许可、保留相关声明及适用的 NOTICE，并标明修改。BSD 组件须保留版权、条件和免责声明，二进制随附于文档或材料，三条款版本另禁止未经许可用作者名义背书。不得用本库许可替代各组件条款。请逐项复核实际下载版本和传递依赖，文件校验只确认内容一致。
