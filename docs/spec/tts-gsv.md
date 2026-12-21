# Spec：GPT-SoVITS 后端与 TTS 生命周期

## 适用范围与 Windows 小紫契约

下文 GPT-SoVITS 的 HTTP、预热和 SAPI 回退约定限定于 Web 入口。Windows 插件的本机 ZipVoice 路径单独验收。两者共用 [角色与任务边界](conditioning.md#角色任务与历史的边界) 和 [音频授权规则](../adr/0009-audio-leave-machine-explicit-opt-in.md)。

- 启用本地声线前验证模型、获授权的参考音频、逐字稿与参数配置。缺失或不支持的配置须提示用户，保留文字对话，禁止静默上传或冒充原声线。是否切到其他声线由 VOICE-01 决定。
- 分开验收合成语速、步数、参考音频处理与输出增益、柔化。未支持的音调或音质参数不得显示为生效。切角色后不得播放旧角色缓存。配置解析、模拟音频回环和真机听测分别登记。

## 问题（立项时点；现状以代码为唯一事实依据）

音色只有内置的 SAPI 与 Piper 两种。目标是把音色换成 GPT-SoVITS v5（`D:\Models\GPT-SoVITS-v5-20261006`），同时不破坏现有的引擎接口——调用方一行都不用改。

GPT-SoVITS 自带一个 CPython 3.12 + torch 的独立运行时，与本仓的 3.11 环境不通，因此只能以本地 HTTP 服务的方式接入（`api_v2.py`，默认端口 9880）。

## 方案

在现有的 `TTSEngine` 协议下新增第三个实现，调用 `POST /tts` 取回 wav 落盘；由配置决定用哪个引擎；由主程序托管那个独立运行时的进程。

- 引擎接口不变：`signature`、`voices()`、`synth(text, out_path) -> None`。
- 失败可降级：GPT-SoVITS 不可用时回落 SAPI，对话照常进行。
- 参考音频与逐字稿由用户提供，路径进配置；素材要求与操作步骤见 `tts/README.md`「定制音色」（本 spec 只定契约）。

## User stories

1. 默认音色来自我提供的参考音频，而调用方代码没有任何改动。
2. GPT-SoVITS 服务没起来时，我仍然能和它对话——只是声音变成系统音色，并且界面上看得出降级了。
3. 改配置就能在三个后端之间切换，不需要改代码、不需要重新安装依赖。

## 钉死的权重（v5，不跟随升级）

配置写绝对路径，指向 `D:\Models\GPT-SoVITS-v5-20261006` 内现有文件，不自动换权重、不跟随目录升级：

- GPT：`GPT_SoVITS\pretrained_models\s1v3.ckpt`
- SoVITS：`GPT_SoVITS\pretrained_models\gsv-v5-pretrained\s2Gv5turbo.pth`（默认，速度优先）；同目录 `s2Gv5dev.pth` 为备选
- 声码器：`GPT_SoVITS\pretrained_models\gsv-v5-pretrained\vocoder.pth`

它自带的 `GPT_SoVITS\configs\tts_infer.yaml` 里 `custom` 段出厂默认是 v2ProPlus，接入时必须改成 v5 并指向上面三个文件。换版本等于改配置加重新验收，不是运行时行为。

## 实现决策

- **采样率由引擎自报**，下游只校验"文件有效且可播放"。现有测试里 22050Hz 的硬断言随之放宽。
- 合成仍是同步写 wav，不引入流式；HTTP 超时必须显式设置，避免慢服务占死全局 TTS 锁。
- `signature` 包含服务地址、参考音频标识与提示文本，作为缓存键；否则换音色后仍会命中旧缓存。
- 启动预热失败**不阻塞** Web 服务启动，只标记为未就绪并回退。
- 服务生命周期由主程序托管：拉起、健康检查、崩溃重启、退出时清理子进程。
- 权重钉死 v5，见「钉死的权重」；出厂 yaml 默认 v2ProPlus，接入时改一次。

## 测试决策

- 用**假 HTTP 服务**钉住契约：请求字段、wav 字节回写、非 200 响应、超时、连接拒绝。
- 保持"不 import 具体引擎"的既有断言，确保适配器真的在缝后面。
- 进程托管器用假命令测试拉起、健康检查失败、退出清理，不依赖真实模型。
- **真麦克风、真音色、真延迟留人工验证**，在测试报告里明确标注为未自动验证。

## Out of scope

流式合成、GPU 调优、多音色并发切换、参考音频的自动生成、把 GPT-SoVITS 打进本仓依赖。
