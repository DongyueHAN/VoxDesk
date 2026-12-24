# Windows 第三方组件与数据

本目录 GPL-3.0-only 只适用于本项目代码。供应商 SDK、模型、词典与参考素材另计，默认从已核验上游取用，不作为源码仓库内容或安装包附带。

- `ws` 8.23.2：MIT，保留原 LICENSE 与 README。
- Sherpa ONNX：见 [项目授权](https://github.com/k2-fsa/sherpa-onnx/blob/master/LICENSE)，保留 wheel 的原通知。ONNX Runtime：见 [Microsoft 授权](https://github.com/microsoft/onnxruntime/blob/main/LICENSE)，SDK/二进制不得与本仓库的 GPL 混为一谈。
- SenseVoice INT8：保留 [源模型和 ONNX 转换产物](https://k2-fsa.github.io/sherpa/onnx/sense-voice/pretrained.html) 的分别许可；不要以本仓库许可证推断权重可分发。
- ZipVoice Distill INT8：预训练权重 [CC BY-NC](https://huggingface.co/k2-fsa/ZipVoice#4-license)，代码与权重许可不同。只在符合条件时自行下载；Vocos 与词表说明见 [实际分发来源](https://github.com/k2-fsa/sherpa/blob/master/docs/source/onnx/tts/zipvoice.rst)。这不是商业包授权。
- Zipformer WeNetSpeech 唤醒：保留 [模型上游 Apache 2.0 通知](https://www.modelscope.cn/models/pkufool/sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01)。默认词由项目源码独立提供，不是录音或设备配置。
- Silero VAD：按 [固定上游版本](https://github.com/snakers4/silero-vad/tree/63d4a2a7bfce8cd9bb39ed8fa0afcb5236d73e01) 和其 MIT 许可。CMUdict 从 [原项目固定版本](https://github.com/cmusphinx/cmudict/tree/74790861f652b15e4ac49015a90074ad62a27690) 获取，保留 LICENSE。
- 参考音、匹配文本和调音配置仅从[项目已授权的固定提交](https://github.com/DongyueHAN/vox-assistant-plugin/tree/8c4d0430e0e0e067e45133a95dba69650ae02005/assets/macos-voice) 获取。公开构建使用新绘制中性图，原头像和三段唤醒提示音不进此树。
