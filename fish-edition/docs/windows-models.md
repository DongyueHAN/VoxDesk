# Windows 小紫：模型下载与校验

适用候选：**`0.8.0-beta.5+win.rust.7.test.1`（r2，Win x64）**。本页仅列曾用于该候选的模型与核对方式，不打包权重，不上传安装包，不代表公开源码已经能从干净系统一键构建。

| 作用 | 精确上游文件 | SHA-256 |
| --- | --- | --- |
| 语音合成 | [ZipVoice Distill INT8，中英 Emilia](https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/sherpa-onnx-zipvoice-distill-int8-zh-en-emilia.tar.bz2) | `77219c8b40f4ee8d73a7f902305ff6c1128ef9b54461c41b4ca6ed890b6c2803` |
| 合成声码器 | [Vocos 24 kHz，vocos_24khz.onnx](https://github.com/k2-fsa/sherpa-onnx/releases/download/vocoder-models/vocos_24khz.onnx) | `bcb3b970e384161c4d634f0bb9e999ff1c471b34c9bc0b1049a5014065ed3cc0` |
| 语音识别 | [SenseVoice 多语 INT8，2024-07-17](https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17.tar.bz2) | `7d1efa2138a65b0b488df37f8b89e3d91a60676e416f515b952358d83dfd347e` |
| 唤醒词 KWS | [Sherpa Zipformer WenetSpeech 3.3M，2024-01-01](https://github.com/k2-fsa/sherpa-onnx/releases/download/kws-models/sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01.tar.bz2) | 未核实整个归档的 SHA；按下方展开文件校验 |
| 人声检测 VAD | [Silero VAD，固定提交的 silero_vad.onnx](https://raw.githubusercontent.com/snakers4/silero-vad/63d4a2a7bfce8cd9bb39ed8fa0afcb5236d73e01/src/silero_vad/data/silero_vad.onnx) | `f6f4407b41e05e277e7f5cfd9b9ae957b1dfe763c6076a934734c0b448e09b31` |

### KWS：校验展开后的四份上游文件

[供应方固定 revision](https://modelscope.cn/api/v1/models/pkufool/sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01/repo/files?Revision=f360c3af05b218887669bf03d69d63042a1cd4e6&Recursive=true)。归档中 encoder、decoder、joiner 三个 `*-epoch-12-avg-2-chunk-16-left-64.int8.onnx` 分别重命名为下表名称，`tokens.txt` 不改名。关键词配置需按项目另配。

| 部署文件 | SHA-256 |
| --- | --- |
| `encoder.int8.onnx` | `017af32f2c0138f931d05fbc009ee864295e910aff304f77d2f563815fc834fb` |
| `decoder.int8.onnx` | `fe53b8d6a07bc5373d1770649025a5a985c8fb3dab70323386a1b73aacba0546` |
| `joiner.int8.onnx` | `431de10b554f134ef8af320feea2db337e641290449a3d3f6cb6e5f5fd2c9c3d` |
| `tokens.txt` | `72316508d9119696145abc6f1f8cdc46287535c34e5ce7e595f845cb1499cf2e` |

下载后用 PowerShell 的 `Get-FileHash -Algorithm SHA256 -LiteralPath .\vocos_24khz.onnx` 等命令对照相应校验值，不符就不要替换。模型分别遵守各自许可，[ZipVoice Distill 权重](https://huggingface.co/k2-fsa/ZipVoice#4-license)非商业使用；仓库的源码 GPL 不授予模型许可。

[已获准公开的固定参考音、台词和参数](https://github.com/DongyueHAN/vox-assistant-plugin/tree/00cf91dfeaf7419e1b2f0fc19965a831906ced17/assets/macos-voice)与 Win r2 三项逐字节一致。它们是合成输入，不是模型，也不是替代 SDK、运行库或宿主安装的材料。
