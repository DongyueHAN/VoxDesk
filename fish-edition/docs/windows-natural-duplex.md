# Windows 自然全双工（实验性）

适用于 Windows x64 手动开启的 DSH 模型语音。经典模式默认开启，唤醒、Mac 和历史记录协议沿用原有路径。增强模式按面板实例选择，不迁移用户偏好。没有增强环境也能安装插件。

## 架构

```text
DSH 语音设置及授权 → 原有 WebSocket → service.mjs → Rust / SenseVoice 终稿
                                         │             ↑ 有界投票
                                         │     duplex/worker.mjs ⇄ Python 子进程
                                         │                     Paraformer + Smart Turn
                                         ↓
                       controller.mjs 汇总候选，interruption.mjs 判断插话
                                         ↓
                       原工作权限与模型路由 → ZipVoice → 播放完成回执
                                         ↓
                       录音与播放时钟分离，支持暂停和原位恢复
```

- 只有手动开麦请求携带 `duplex: "natural"`。主机从启动环境获取路径，客户端不能指定可执行文件。启动配置在原有授权检查前从消息剥离，原模型名、同意字段、工作能力和播放编号不变。
- 只在语音工作器启用期间用本机 stdin/stdout 交换按行分隔的 JSON。Rust 输出 16 kHz 单声道 32 ms PCM 帧、语音概率、序号与输入标识。Python 按序返回部分文本和 WAIT/SUBMIT。评分线程至多保留一份待算前缀。过期或跨段结果不作为提交凭证，最终分段由原生端裁定。
- 启动超时 10 秒。积压达到 12 帧、未完成请求超时、协议异常或子进程退出时停止增强处理，沿用原生语音并提示。重开语音重试。模型文件只读，运行时不下载模型或保存录音。
- 续说规则与工作保护分开。连续普通补充可合并。单段、合并句和去标点后的组合都复查本机路由与长度。敏感、过长或边界不可靠的组合不自动外发。附和、噪声和命中回声可恢复。明确停止立即取消，普通问题等可用终稿。关键词可能误判，已发出的模型请求可能计费。
- 在挂载结果上调用 `subscribeVoice(listener)`，用返回值退订。快照包含 state、turn、listening、paused、level、caption 和时间 at。聆听与播放可并存。字幕仅限本地界面使用，不写遥测。

## 构建与启用

1. 按 [Windows 离线构建](windows-portable-rebuild.md) 准备独立下载和 crate 缓存、工具链、全新输出目录并编译两个原生程序。建议短英文检出路径、Git core.autocrlf=false、Node 24.14.0。旧版原生程序不能提供新帧协议，必须配套更新。KWS 归档成员与清单不符时使用固定版本逐文件校验。默认中性界面不含原图和提示音。
2. 将生成的 `assembly/plugin` 作为本地源码包交给 DSH 的开发配置加载。其 package.json 指向 cordis.patch.yml、lib/index.js 和 lib/client.js。不要修改已安装的 DSH 应用文件。开发验证可在首次启动新 DSH_HOME 并退出后，将整包放在该环境 profiles/desktop/node_modules/dsh-purple-companion-p1a 下，在该配置的 package.json 中给 dependencies 增加同名本地 file: 依赖，在 dsh.profile.bundles **末尾**追加同名包，保留已有项目。仅对空白隔离配置使用此方法。正式分发、更新和卸载由上游维护者按原发布流程处理。
3. 仅需经典模式时至此结束。增强模式使用外置 CPython 3.13 x64 虚拟环境。以下命令从仓库根执行，安装前请自行核对依赖与模型的使用条件。

```powershell
$homeDir = Join-Path $env:LOCALAPPDATA 'VoxNaturalRuntime'
py -3.13 -m venv $homeDir
$python = Join-Path $homeDir 'Scripts/python.exe'
& $python -m pip install --only-binary=:all: -r tools/windows/duplex-requirements.txt
$models = Join-Path $homeDir 'models'
New-Item -ItemType Directory -Force -Path $models
```

4. 将下列模型文件放在 models 根目录。可用上游文件页下载，或从合规的离线介质复制。逐文件 SHA-256 见 [inference.py](../platforms/windows/arch/plugin/voice/duplex/inference.py) 的 PINS。文件内容不符时停止加载，勿改摘要绕过检查。

| 模型来源 | 文件 |
| --- | --- |
| [Sherpa-ONNX 流式中英 Paraformer](https://huggingface.co/csukuangfj/sherpa-onnx-streaming-paraformer-bilingual-zh-en/tree/main) | encoder.int8.onnx、decoder.int8.onnx、tokens.txt |
| [Pipecat Smart Turn v3](https://huggingface.co/pipecat-ai/smart-turn-v3/tree/main) | smart-turn-v3.2-cpu.onnx |

5. 将以下环境变量设在启动隔离桌面的进程中。预检通过会输出 ready 并在输入结束后退出。切换模式前先结束当前语音。展开小紫的模型设置，选择 DSH 已授权、可用的模型和“自然全双工（实验性）”，再手动开麦。该模式不提供模型账户。

```powershell
$env:VOX_DUPLEX_HOME = $homeDir
'' | & $python -I -B -u -X utf8 platforms/windows/arch/plugin/voice/duplex/worker.py $models
```

## 复测与回退

```powershell
node scripts/check-development-source.mjs --platform=windows
node tools/windows/test-public-rules.mjs
python -B tools/windows/test_offline_inputs.py
node --test tests/windows-duplex.test.mjs
node tests/windows-duplex-smoke.mjs (Join-Path $nativeWork 'assembly/plugin')
```

最后一项使用打包后的真实引擎合成输入，回环 WebSocket 和测试模型。检查经典、缺少增强环境、设置了 VOX_DUPLEX_HOME 时的增强识别、工作查询、合成及匹配的历史回执。不需要线上凭据。另需独立验证真实 DSH 模型、声卡、长时回声、设备切换和唤醒。

回退时结束语音，改用经典模式。彻底禁用可从启动环境移除 VOX_DUPLEX_HOME 并重启。回退插件请整体换回先前构建，不混用新旧二进制。保留独立的模型目录、工作区与历史数据。

## 来源和审查边界

自研源码按 GPL-3.0-only 贡献。外置依赖的来源、版本、模型和再分发边界见 [NOTICE](../NOTICE.md)。本变更不附模型、宿主、参考音或 Python 运行环境。

## 复现与审查

在隔离配置用手动语音测试，每个省略号处停顿约一秒。经典模式可能分段发送或要求复核。自然模式下观察转写、发送次数和播放进度。

- “我有个疑惑……如果冬天不开暖气……室内会不会结冰呢”应保留顺序，合成一个问题。填充词仅在判断时忽略。终稿倒序到达仍按开口顺序处理。
- “推荐一条徒步路线……时间不要超过两小时……不对，改成一小时吧”应保留修正。已开始生成时使用更严格的续说条件。独立话题仍可要求确认。
- 播报中附和或短暂噪声后应继续原回答，疑似追问先让出播放，明确说“停”应取消。用本地模拟工作查询检查没有模型请求或问答写入。
- 结束语音后用缺失模型的独立环境重开，确认提示降级且经典语音可用。规则测试不代表真人准确率，外放回声、长时间会话和慢设备需单独验证。
