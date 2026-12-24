# Windows 从零装配小紫 r2（开发用）

手动语音可选 [自然全双工](windows-natural-duplex.md)。默认经典模式无需额外的 Python 推理环境或增强模型。

对应 Windows x64 `0.8.0-beta.5+win.rust.7.test.1`（r2），它是开发源码，**不是下载安装包**。默认构建**中性界面**。Git 只含源码、锁、构建脚本与合成测试；模型、字典原件、SDK/DLL、安装包、设备配置和历史对话不放入源码分支。分别记录源码、离线装配、原生编译、DSH 宿主和真机语音的验收结果。

## 1. 锁定源码，先做不用模型的检查

在新 Windows x64 工作目录打开 PowerShell：

```powershell
git clone -c core.autocrlf=false --single-branch --branch develop https://github.com/DongyueHAN/vox-assistant-plugin.git vox-assistant-plugin
Set-Location vox-assistant-plugin
git rev-parse HEAD
node scripts/check-development-source.mjs --platform=windows
node tools/windows/test-public-rules.mjs
python -B tools/windows/test_offline_inputs.py
```

建议使用 [Node.js 24.14.0](https://nodejs.org/download/release/v24.14.0/) 和 Python 3.11+；插件运行声明 Node ≥20，已有项目检查也用过 Node 24.15.0。以上仅验证规则、协议、合成夹具和中性渲染代码，不联网下载模型、不运行 DSH、不测试麦克风或听感。先记录实际源码 SHA；[94a6908](https://github.com/DongyueHAN/vox-assistant-plugin/tree/94a6908f6d123bacce5f9f985edc9996e1267615) 是历史 r2 公开源码基线，增量中的词表修复不是已经部署的原 r2。

## 2. 把官方输入准备到新的外部缓存

以下从仓库根运行。它们用仓库外的新临时目录；磁盘空间须足以同时容纳缓存、展开目录和编译结果。不要用旧版安装目录，不要把这些内容加进 Git：

```powershell
$runRoot = Join-Path ([System.IO.Path]::GetTempPath()) ("vox-win-r2-" + [guid]::NewGuid().ToString("N"))
$downloads = Join-Path $runRoot 'downloads'
$crateCache = Join-Path $runRoot 'crates'
New-Item -ItemType Directory -Path $runRoot, $downloads, $crateCache | Out-Null
node tools/windows/fetch-win-inputs.mjs plan
```

1. 只有在 [ZipVoice CC BY-NC 条款](https://huggingface.co/k2-fsa/ZipVoice#4-license)适用于本次用途时，才运行 `node tools/windows/fetch-win-inputs.mjs fetch $downloads --accept-noncommercial`。它下载并校验 **8 项**：Sherpa-ONNX Core 2.0.3 x64 wheel、ONNX Runtime 1.28.2 x64 CPU SDK、SenseVoice INT8、ZipVoice Distill INT8、Vocos 及已授权的三件声线输入。已有合规缓存用 `node tools/windows/fetch-win-inputs.mjs verify $downloads`；其中任一不符时不要组合不同版本。
2. [补充输入清单](../tools/windows/win-source-input-pins.json)未被上一步自动下载。按表加入同一 `$downloads`，不要留后缀或额外嵌套目录：

   | 项目 | 缓存中要求的名字及校验 |
   | --- | --- |
   | Silero VAD | `silero_vad.onnx`，用 JSON 的固定链接和 SHA-256 |
   | WenetSpeech KWS | JSON 中 `kws.files[].original` 的原名，三个 `*-epoch-12-avg-2-chunk-16-left-64.int8.onnx` 加 `tokens.txt`；按四个文件的 SHA 各自核对，不拿未固定 SHA 的上游归档代替成员校验 |
   | KWS 许可 | 同一 KWS 上游发行版的原始 `LICENSE`，保存为 `kws-LICENSE`，SHA-256 `cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30`；如果取不到匹配许可，停止，不以同名文件替代 |
   | CMUdict | 同一固定提交的 `cmu-cmudict.dict` 与 `cmu-LICENSE`，用 JSON 中两项 SHA |
   | WebSocket | 从 npm 官方发行包取 `ws-8.23.2.tgz`：`npm pack ws@8.23.2 --ignore-scripts --pack-destination $downloads`；准备器会从中校验并取 19 个发行文件（含 MIT 许可） |

3. **只有需要原生编译时**才另备 `Cargo.lock` 的 16 份原始 `.crate`。在已装 Rust/Cargo 1.100.1 的开发终端，可由标准 Cargo 预取到本次隔离缓存：

   ```powershell
   $previousCargoHome = $env:CARGO_HOME
   try {
     $env:CARGO_HOME = Join-Path $runRoot 'cargo-download'
     cargo +1.100.1 fetch --locked --target x86_64-pc-windows-msvc --manifest-path platforms/windows/native/Cargo.toml
     if ($LASTEXITCODE -ne 0) { throw 'Cargo dependency fetch failed' }
     Get-ChildItem -LiteralPath (Join-Path $env:CARGO_HOME 'registry/cache') -Filter '*.crate' -File -Recurse |
       Copy-Item -Destination $crateCache
   } finally {
     $env:CARGO_HOME = $previousCargoHome
   }
   ```

   离线工具只接受锁文件列出的原名和摘要，构建不去网络。没有编译要求时，跳过整个第 3 步，不需要 crate 缓存。官方模型来源及条款另见[模型清单](windows-models.md)与[第三方说明](../platforms/windows/arch/plugin/THIRD-PARTY.md)。

## 3. 离线装配：先做输入与界面，再做原生编译

两项都在新目录输出，不能重复沿用同一个输出目录。`PYTHONDONTWRITEBYTECODE` 只设在当前 PowerShell 窗口，防止 Python 子进程在检出中留缓存。

```powershell
$env:PYTHONDONTWRITEBYTECODE = '1'
$sourceWork = Join-Path $runRoot 'sources-check'
python -B tools/windows/build-win-offline.py --downloads $downloads --new-work $sourceWork --sources-only
if ($LASTEXITCODE -ne 0) { throw 'Source/input assembly failed' }
Get-Content -LiteralPath (Join-Path $sourceWork 'assembly/ASSEMBLY-NOT-AN-INSTALLATION.json')
```

这里的 `--sources-only` 是**跳过原生编译**，并非不需要外部模型：仍会使用第 2 节准备的缓存，生成中性渲染器、英语词典、默认唤醒词并检查 40 个依赖/声线槽位。回执的 `pending` 会列出缺少两份 Rust 工作器。只验证纯源码请用第 1 节。原 r2 在模块加载时读取 `english-words.txt`，导致缺词表时连聊天初始化也可能失败。当前源码候选把检查移到授权后的启动语音/唤醒阶段，缺失或损坏时只阻断语音且不启动工作器；文字路径的 32 项模拟回归不等于真实 DSH 通过。仍需独立装配来取得完整语音组件，不能只拷贝 JS 就当作可加载插件。

要生成两份新 Windows 原生工作器，使用 x64 Developer PowerShell，确保 `rustc` 和 `cargo` 是 `1.100.1-x86_64-pc-windows-msvc`，且 `VCToolsVersion` 为 `14.44.35207`、`WindowsSDKVersion` 为 `10.0.22621.0`（变量可带尾斜线）。在这个终端使用上一步缓存变量，或重新指向同一外部缓存，另给新的工作目录：

```powershell
$nativeWork = Join-Path $runRoot 'native-check'
python -B tools/windows/build-win-offline.py --downloads $downloads --crate-cache $crateCache --new-work $nativeWork
if ($LASTEXITCODE -ne 0) { throw 'Offline native build or assembly failed' }
Get-Content -LiteralPath (Join-Path $nativeWork 'assembly/ASSEMBLY-NOT-AN-INSTALLATION.json')
```

然后看 `assembly/plugin` 和回执。Fish Edition 唤醒词为“你好大肥鱼”，原生事件标签保留“小紫小紫”，装配器从项目源代码生成并核对模型音素，不复制旧配置。`packagePrepared: true` 仅表示组包布局通过，**不表示 DSH 已加载**；`hostTested` 和 `installed` 仍是 `false`。不要把产物推 Git，不要覆盖日用插件。

## 4. 可选：单独生成已获授权的原界面渲染器

[固定公开素材提交](https://github.com/DongyueHAN/vox-assistant-plugin/tree/cd8f353b36d73528e64e1f0098ae630be52c2798/assets/ui-media)仅批准了两张共用原图、三段 **Windows r2** 原提示音；[Mac 的另外三段原提示音](https://github.com/DongyueHAN/vox-assistant-plugin/tree/198becebe7f86f58fb31659bb05d2d05568ac616/assets/ui-media/macos)属于另一组固定输入，不在这条 Windows 准备命令中。它们与[单独批准的声线参考三件](https://github.com/DongyueHAN/vox-assistant-plugin/tree/00cf91dfeaf7419e1b2f0fc19965a831906ced17/assets/macos-voice)不同，也不因项目代码 GPL 获得再分发许可。

```powershell
$ui = Join-Path $runRoot 'approved-win-ui'
$client = Join-Path $runRoot 'client-reviewed-ui.js'
node tools/shared/prepare-ui-media.mjs windows $ui
if ($LASTEXITCODE -ne 0) { throw 'Reviewed UI media preparation failed' }
$previousRenderAssets = $env:XIAOZI_ARCH_RENDER_ASSETS
$previousClientOut = $env:XIAOZI_ARCH_CLIENT_OUT
try {
  $env:XIAOZI_ARCH_RENDER_ASSETS = $ui
  $env:XIAOZI_ARCH_CLIENT_OUT = $client
  node platforms/windows/arch/build-client.mjs
  if ($LASTEXITCODE -ne 0) { throw 'Reviewed UI renderer generation failed' }
  node platforms/windows/arch/build-client.mjs --check
  if ($LASTEXITCODE -ne 0) { throw 'Reviewed UI renderer check failed' }
} finally {
  $env:XIAOZI_ARCH_RENDER_ASSETS = $previousRenderAssets
  $env:XIAOZI_ARCH_CLIENT_OUT = $previousClientOut
}
```

若手头已有上述固定素材提交的检出，可在 `prepare-ui-media.mjs` 命令后加 `--offline-from <该检出的 assets/ui-media 目录>`，仍校验全部五份。**现行 `build-win-offline.py` 不接受原素材参数，始终组装中性渲染器；这里单独输出 JS，不会改 `assembly/plugin`、发布或安装。**

## 5. 真机验收仍要单独做

- 已有证据是中性渲染生成、固定本地缓存的模型/声线布局复验和历史 Win r2 的隔离宿主模拟，不等于新电脑干净重编。曾在两个隔离位置遇到 Windows 错误码 5，Cargo 无法创建 `target/release`，此轮没有新 PE；用正常可写的开发终端复做，不降低系统安全设置。
- 同事使用**自己**的官方 DSH、账号和授权。历史宿主为 Windows x64 `0.3.0-rc.4`；[固定官方 URL/SHA-512](../tools/windows/win-source-input-pins.json)还需下载后核对实际哈希和 Authenticode。不把 EXE、宿主截图或账户配置加入 Git；不自动安装或覆盖日用版。
- 记录源 SHA、缓存来源/哈希、工具链、两份 PE 的新结果、签名 DSH 插件加载、麦克风/扬声器、长对话、听感与回退。文本对话模型由使用者在自己的 DSH 授权范围内选择；本地引擎输入与此不同。不凭模拟或声线输入相同宣称签名宿主、听感或原包字节一致。
