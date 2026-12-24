# Fish Edition · Windows

本目录保留大肥鱼桌宠和 DSH Windows 插件的完整集成源码，供独立构建和审查。沿用[小紫插件 256d864](https://github.com/DongyueHAN/vox-assistant-plugin/tree/256d864) 的 Windows 代码及 GPL-3.0-only，包含截至 9f110ea 的桌宠、自然全双工、唤醒和 C 方案动作。原 VoxDesk 入口保持不变。请勿在同一个 DSH 配置里同时加载两个语音插件。

[原画、署名及许可](../assets/whale/README.md) · [桌宠操作](fish/README.md) · [依赖声明](NOTICE.md) · [增强环境](docs/windows-natural-duplex.md)

![动作](../assets/whale/preview/gallery.png)

## 从源码体验

在本目录使用短英文路径和 Node 24。先按 [Windows 离线构建](docs/windows-portable-rebuild.md) 准备工具链及缓存。运行构建前执行下面的 PowerShell 命令。目录须为新的独立运行目录，已有安装请先备份。Electron 可用现有独立运行时或通过 npm 安装。

~~~powershell
$env:LOCAL_FISH_PORTRAIT = (Resolve-Path ../assets/whale/portrait.png).Path
$root = Join-Path $env:LOCALAPPDATA 'VoxAlpha21/Fish'
if (Test-Path $root) { throw 'Existing Fish runtime. Back up before installing.' }
New-Item -ItemType Directory "$root/app" | Out-Null
Copy-Item fish/* "$root/app"
Copy-Item ../assets/whale "$root/app/whale" -Recurse
npm install --prefix $root --no-save electron@41.10.7
Copy-Item "$root/node_modules/electron/dist" "$root/runtime" -Recurse
New-Item -ItemType File "$root/enabled" | Out-Null
& "$root/runtime/electron.exe" "$root/app/main.cjs" --preview
~~~

运行构建后，将 assembly/plugin 按增强环境说明加载到隔离 DSH 配置。组包会把通信模块一起放入 lib/bridge.mjs。启动 DSH 之前设置 VOX_DUPLEX_HOME。唤醒需要主动选择模型并确认。自然模式支持唤醒后连续追问、可恢复插话和 30 秒空闲回待命。C 方案的回答与恢复使用托腮、闭眼点头和音量驱动嘴型。

退出 DSH 后移走 enabled 标记并还原原插件，即可结束体验。fish/switch.ps1 依赖开发机单独准备的运行目录与中性版快照，不能作为通用安装器。编译产物、模型、凭据和历史记录不随仓库分发。

## 检查

~~~powershell
node scripts/check-development-source.mjs --platform=windows
node --test tests/windows-duplex.test.mjs
node tools/windows/test-public-rules.mjs
python -B tools/windows/test_offline_inputs.py
$plugin = Join-Path $nativeWork 'assembly/plugin'
node fish/check-wake.mjs $plugin $plugin
~~~

最后一项需要增强环境和组装好的 Windows 插件。它注入唤醒命中和转写事件，不使用真人麦克风或在线模型。桌宠启动时的界面与唤醒权限应另行真机验证。
