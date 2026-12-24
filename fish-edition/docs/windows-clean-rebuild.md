# Windows 小紫 r2：候选来源与历史构建证据

**当前操作入口：[Windows 从零离线装配](windows-portable-rebuild.md)。** 本文保留候选前后差异、工具链和官方下载校验供追溯，不再用旧的手工 staging 步骤作为首选。文中“与 r2 相同”的比较只适用于冻结基线，不覆盖后来的词表隔离、错误文案或其他增量源码。

参考对象是 Windows x64 内部候选 `0.8.0-beta.5+win.rust.7.test.1`（r2）和签名 DSH `0.3.0-rc.4`。已核对该候选 73 个文件：相比 `0.8.0-beta.5+win.rust.6`，只更新了 `package.json`、`voice/service.mjs`，新增 `voice/english-context.mjs`、`voice/filename-speech.mjs`、`voice/numeric-speech.mjs`，其余 68 个文件相同。

**这不是安装包，也不是已完成的 clean build。** 当初 14 个源码文件的评审分支不够组包。当前统一源码 [94a6908](https://github.com/DongyueHAN/vox-assistant-plugin/tree/94a6908f6d123bacce5f9f985edc9996e1267615) 已有 r2 插件声明、渲染片段、离线准备与组装工具；不要用更老的 `.1` 源码改版本号冒充 `.7`。仍需按当前指南提供外部输入并独立验收，Mac 目录不受影响。

## A. 源码、渲染器和构建

1. 记录本次构建的固定源码提交；历史对照所需源文件：`platforms/windows/arch/build-client.mjs`、该目录的七个 `renderer-src/*.jsfrag`；`arch/plugin` 的准确候选 manifest、`cordis.patch.yml`、`lib/index.js`、`demo/media-config.mjs`、`voice/input.js`、`voice/*.mjs`（包括上述 4 个语音改动）、`platforms/windows/build-english.mjs`；保留 `platforms/windows/native/{build.rs,bridge.c,Cargo.toml,Cargo.lock,src/}`、GPL 许可与依赖通知。生成的 `lib/client.js` 不进 Git。
2. 在干净 Win11 x64 的 VS C++ x64 开发者终端配置 Rust `1.100.1-x86_64-pc-windows-msvc`、MSVC C++ 和 Windows SDK。宿主包要求 Node ≥20；本次生成工具用 Node 24.15.0 检查。当前离线入口锁定 MSVC 14.44.35207 与 SDK 10.0.22621.0；尚未证明干净重编的两个 PE 与原包 SHA 相同。
3. 在仓库外建空工作目录，把 `$stage`、`$cache` 设为它的 `stage` 和 `cache` 子目录绝对路径，并先建好 `$stage/plugin/lib`。仅把评审源码布局复制到 staging；`arch/plugin` 是插件根，原项目 GPL 及公开第三方通知也要补到 staging，别把现有安装或旧 dist 复制进去。生成 **中性预览** `lib/client.js`：
   ```powershell
   node tools/windows/render-neutral.mjs platforms/windows/arch (Join-Path $stage 'plugin/lib/client.js')
   ```
   从七个片段、`work-intent.mjs` 和 `wire-contract.mjs` 构建原逻辑，两张新绘制的中性图，不含原提示音。两张原图和三段 Win r2 原提示音后来已单独批准公开，见[当前指南的可选渲染步骤](windows-portable-rebuild.md#4-可选单独生成已获授权的原界面渲染器)。原 `build-client.mjs` 只在显式提供独立输入时生成原界面；当前离线装配入口仍使用中性渲染，不把这些输入或生成客户端加入源码。
4. 把校验过的 Sherpa SDK 头/导入库和 ORT SDK 解开到 scratch。设置 `SHERPA_ROOT`（含 `include/sherpa-onnx/c-api/c-api.h`、`lib/sherpa-onnx-c-api.lib`）、`ORT_INCLUDE`（含 `onnxruntime_c_api.h`）、`ORT_LIB_DIR`（含 `onnxruntime.lib`）、`CARGO_TARGET_DIR` 到 scratch。默认 `cl.exe`，必要时设 `XIAOZI_CC`。
   ```powershell
   cargo +1.100.1 build --target x86_64-pc-windows-msvc --locked --release --bins --manifest-path platforms/windows/native/Cargo.toml
   ```
   在 staging 的 `voice/native` 放两份输出 `xiaoziears.exe`、`xiaozitts.exe` 和已核验 DLL。Rust `numbers.rs` 测试要 `numbers.json`；原夹具来源未核准，不发布。当前统一源码在 `platforms/windows/native/numbers.json` 提供 3 个合成例句；历史记录未跑该 Rust 用例，不能替代原测试。锁定 Cargo 依赖；离线构建仅在预先下载并校验 cargo 缓存时用 `--offline`。

## B. 只下载并校验依赖，不把依赖或设备配置提交仓库

```powershell
node tools/windows/fetch-win-inputs.mjs plan
node tools/windows/fetch-win-inputs.mjs fetch $cache --only=onnxruntime-win-x64-1.28.2.zip
node tools/windows/fetch-win-inputs.mjs verify $cache --only=onnxruntime-win-x64-1.28.2.zip
```

工具只下载固定 HTTPS 源、校验 SHA-256、遇到不符拒绝，不提取不执行。其余条目可逐项 `--only=<原文件名>`；团队确认 ZipVoice 模型非商业许可适用后才加 `--accept-noncommercial`。`node tools/windows/verify-win-layout.mjs (Join-Path $stage 'plugin')` 会校验下列布局已知的 40 份第三方及授权输入，但不验证新编 PE、宿主授权或语音听感。

| 输入 | 官方来源及放置方式 |
| --- | --- |
| Sherpa SDK/DLL | [sherpa-onnx-core 2.0.3 的 Win amd64 wheel](https://pypi.org/project/sherpa-onnx-core/2.0.3/#files)；不需要 Python 参与运行。取 wheel 中 `sherpa_onnx/include`、`lib` 作 SDK；绝不从旧候选或机器目录隐式提取。头 SHA `eb381cae3813f7eed54fef71f853eacaf214b84682e445519f3853500747bb6d`，导入库 SHA `7b3e0575f50b6fe6da74bc71ec96d763314c77218fc8d9e9c064f5cb0010af7b`。实际展开的 DLL 由布局脚本验明；未在新机器提取过该 wheel。 |
| ORT 1.28.2 | [Microsoft 官方 x64 CPU 发行版](https://github.com/microsoft/onnxruntime/releases/tag/v1.28.2)；SDK include/lib 供编译，运行时 DLL 按冻结目录哈希，不替换成其它 ABI 或 GPU 版本。 |
| ASR | [Sherpa SenseVoice INT8 2024-07-17](https://github.com/k2-fsa/sherpa/blob/master/docs/source/onnx/sense-voice/pretrained.rst)；展开到 `voice/asr`，保留许可证、tokens、README。权重授权另于软件许可证。 |
| TTS | [Sherpa ZipVoice Distill INT8 和 Vocos](https://github.com/k2-fsa/sherpa/blob/master/docs/source/onnx/tts/zipvoice.rst)；展开到 `voice/studio/zipvoice`；保留 tokens、替换为生成 lexicon、提供 Vocos。上游预训练权重 [CC BY-NC](https://huggingface.co/k2-fsa/ZipVoice)，不作为仓库内容或商用安装包发布。 |
| 参考输入 | [已批准公开的固定提交](https://github.com/DongyueHAN/vox-assistant-plugin/tree/00cf91dfeaf7419e1b2f0fc19965a831906ced17/assets/macos-voice) 下的 WAV/TXT/profile 与 Win r2 三文件逐字节相同，放 `voice/studio`；无需重复上传。相同输入不保证不同系统的听感完全相同。 |
| CMUdict | [上游字典和许可](https://github.com/cmusphinx/cmudict)；记录的输入字典 SHA `81917843c7f44ce2b094ac63873c2c7a4cf802040792c455ba3ca406891c3d22`，LICENSE SHA `bd4ce8e44170a5f9f481310ca85c51de3c4f851a65e679b40e603b143bd3542a`。[固定上游提交](https://github.com/cmusphinx/cmudict/tree/74790861f652b15e4ac49015a90074ad62a27690)中的 cmudict.dict 与 LICENSE 各自同 SHA，不使用 latest。确认相同输入字节后用 `node platforms/windows/build-english.mjs <dict> <license> <baseZipVoiceDir> <stageZipVoiceDir>` 生成 lexicon、english-words 并验证。 |
| KWS、VAD | [Sherpa Mandarin Zipformer KWS](https://github.com/k2-fsa/sherpa/blob/master/docs/source/onnx/kws/pretrained_models/index.rst) 按冻结 SHA 选文件，保留许可证与通知，重命名到 `voice/kws-wenetspeech`；本地关键词配置另外生成，不取设备资料。[Silero VAD 固定上游文件](https://github.com/snakers4/silero-vad/blob/63d4a2a7bfce8cd9bb39ed8fa0afcb5236d73e01/src/silero_vad/data/silero_vad.onnx)（MIT，2,204,103 B）与 r2 同一字节；SHA-256 `f6f4407b41e05e277e7f5cfd9b9ae957b1dfe763c6076a934734c0b448e09b31`，未验明不要替换冒充。 |
| WebSocket | 通过 npm 官方包仅取 `ws@8.23.2`（MIT，不执行包脚本），展开到 `vendor/ws`，含许可证；19 个文件由布局脚本逐份校验。 |
| 宿主 | [DeepSeek Windows x64 安装项](https://download.deepseek.com/dsh-desk/bin/win-x64/stable/deepseek-harness-0.3.0-rc.4-win-x64.exe)，先按下面固定值验证文件和签名。先用独立测试配置加载插件，不修改既有日用配置。 |

### 官方来源精确补录

- **KWS 固定输入。** [官方 Sherpa KWS 说明](https://k2-fsa.github.io/sherpa/onnx/kws/pretrained_models/)与 [WenetSpeech 3.3M 原归档](https://github.com/k2-fsa/sherpa-onnx/releases/download/kws-models/sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01.tar.bz2)是获取入口；[供应方固定 revision](https://modelscope.cn/models/pkufool/sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01/files?Revision=f360c3af05b218887669bf03d69d63042a1cd4e6)的四个文件元数据与 r2 逐项一致。归档 SHA 未证实，**按展开件逐个验**。归档中三个 `*-epoch-12-avg-2-chunk-16-left-64.int8.onnx` 分别重命名为下表文件；`keywords.txt` 属于项目输入，不是上游文件。

  | 部署文件 | 字节 | SHA-256 |
  | --- | ---: | --- |
  | `encoder.int8.onnx` | 4,807,159 | `017af32f2c0138f931d05fbc009ee864295e910aff304f77d2f563815fc834fb` |
  | `decoder.int8.onnx` | 181,025 | `fe53b8d6a07bc5373d1770649025a5a985c8fb3dab70323386a1b73aacba0546` |
  | `joiner.int8.onnx` | 65,208 | `431de10b554f134ef8af320feea2db337e641290449a3d3f6cb6e5f5fd2c9c3d` |
  | `tokens.txt` | 1,627 | `72316508d9119696145abc6f1f8cdc46287535c34e5ce7e595f845cb1499cf2e` |

- **Windows 签名宿主。** [DeepSeek x64 更新源](https://download.deepseek.com/dsh-desk/feeds/win-x64/stable.yml)公布的 [DSH 0.3.0-rc.4 EXE](https://download.deepseek.com/dsh-desk/bin/win-x64/stable/deepseek-harness-0.3.0-rc.4-win-x64.exe) 为 312,770,288 B；发布者 SHA-512 `bf5ef14186bcc44253f8c718ec3e0f266acc3bf473f91da1e38ee002d1026353953bc016875d2dcc5a8429cf48e375e18bbb94e6bf4c5e96b3c8664402196cd8`。本轮核了源与 HTTP 文件元数据，未下载或重新安装；下载后先验 SHA-512 及 Authenticode。GitHub RC.4 页面是代码／证明，不提供这个 EXE。

## 验证边界与交接

- 已验证：基线版本与精确源差；固定参考输入三份一致；中性渲染静态解析，除图片和提示音两处声明外，与 r2 渲染器逐字节一致；40 份已有依赖/参考文件、四份现有下载文件通过 SHA 核验。现有签名 DSH 录得离线模拟语音链路通过，未使用真实麦克风、私人对话或联网模型。
- 还没验证：新克隆下载和展开所有输入、完整 Windows native 清洁重编、用中性渲染进入签名宿主、新机器设备/听感/联网模型。完成后分别记录 source commit、依赖清单、编译环境、宿主测试、设备实测与可回退记录。
- 不提交原图、提示音、权重、自动生成安装包、动态库、私人配置/对话/日志、旧阶段工作树；这不是以 Git 为大文件备份。若只需要行为一致，可接受中性图，但不能把结果描述为原包逐字节复刻。
