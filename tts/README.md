# tts · 决策与配置规范

TTS 切片的**决策与配置规范**：为什么这样设计、配置怎么生效。代码现状以源码为唯一
事实依据，本文不复制代码结构。

> GSV v5 真机链路已验收（2026-12-08：托管启动、48kHz 单声道合法 WAV、退出无残留；
> 参考音频为 7.07s mp3 + 逐字稿）。GSV **没有内置音色**，音色由参考音频决定——方法见
> 下文「定制音色」。HTTP 契约与配置/权重路径由 `tests/test_http_engine.py`、
> `tests/test_tts_config.py` 用假服务钉住。

## 配置：三个后端由 `data/tts_config.json` 选择

三个后端 `http`（GPT-SoVITS v5 本地服务，默认）/ `piper` / `sapi` 都实现同一个
`TTSEngine` 协议（`signature` / `voices()` / `synth(text, out_path)`），调用方一行
不用改。换后端只是换配置，不改代码、不重装依赖；改完重启 `server.py` 生效（票面
验收口径：三后端切换）。

配置默认读仓根 `data/tts_config.json`（gitignored；不存在则用内置默认），键名就是
`voxdesk_tts.config.TTSConfig` 的字段名：

```json
{
  "engine": "http",
  "http_base_url": "http://127.0.0.1:9880",
  "ref_audio_path": "D:/voices/我的参考音频.wav",
  "prompt_text": "参考音频里逐字说出的那句话。",
  "timeout": 120.0,
  "piper_model": "D:/VoxDesk/tts/models/zh_CN-huayan-medium.onnx",
  "sapi_voice": "Huihui"
}
```

- **优先级**（高 → 低）：显式 `overrides`（代码注入，测试/脚本用）> 环境变量 >
  JSON > 内置默认。
- **环境变量覆盖**（少量、运维用）：`VOXDESK_TTS_ENGINE`、
  `VOXDESK_TTS_HTTP_BASE_URL`、`VOXDESK_TTS_REF_AUDIO`、`VOXDESK_TTS_PROMPT_TEXT`、
  `VOXDESK_TTS_TIMEOUT`。
- **坏配置直接报错**：非法 JSON / 未知键 / 非法引擎值一律抛 `ValueError`（带文件路径
  与字段名）——宁可启动失败，也不静默落回旧引擎。诊断时用 `TTSConfig().describe()`
  查看生效配置。
- **就绪判定**：`engine_ready()` 按配置判断引擎能否直接工作。`http` 需要
  `ref_audio_path` 与 `prompt_text` 都非空；缺参考音频时返回 False（用户尚未提供
  参考音频的现状），组合根不崩、不拉起 GSV，直接降级到系统音色。SAPI / Piper 配置
  层面恒就绪（模型加载由预热/首次合成负责）。

### `http`：钉死的 GSV v5 权重

`http` 的权重钉死 v5（`docs/spec/tts-gsv.md`），配置写绝对路径，指向模型根
`D:\Models\GPT-SoVITS-v5-20261006` 内的现有文件，不自动换权重、不跟随目录升级：

- GPT：`s1v3.ckpt`；
- SoVITS：`gsv-v5-pretrained/s2Gv5turbo.pth`（`gsv_version: v5dev` 时派生
  `s2Gv5dev.pth`）；
- 声码器：由 GSV 服务端按 version 自动取，不是配置字段（`vocoder.pth` 只读派生供
  诊断）。

托管 YAML 由 `TTSConfig.gsv_yaml_text()` 生成到 `data/gsv/tts_infer.yaml`——GSV
服务端启动会重写它，所以必须留在 VoxDesk 可写目录，不能指向模型目录里的出厂 YAML。

### `http`：定制音色（GPT-SoVITS 参考音频）

GPT-SoVITS 是零样本克隆（zero-shot）引擎，**没有内置音色**：v5 必须提供 3–10 秒参考
音频 + 逐字稿，音色、咬字与录音质感都来自这段参考音频。方法：

1. **准备素材**（3–10 秒）：清晰人声，尽量无背景音乐、无多段拼接；格式 wav / mp3 /
   flac / ogg（**m4a 不支持**），采样率与声道任意（服务端内部重采样），音量正常。
2. **准备逐字稿**：参考音频里逐字说出的那句话。v5 硬性要求 `prompt_text` 非空；
   不做逐字校验，但文本越接近越利于音色与发音迁移。
3. **存放**：放仓根 `data/voice/`（`data/` gitignored，音色素材不入库），例如
   `data/voice/my_voice.wav`。换音色请**换文件名**：GSV 的 prompt 缓存以参考音频
   路径为键，同路径原地覆盖不会重载（重启托管服务同样可以强制重载）。
4. **配置** `data/tts_config.json`（路径写绝对路径；其余键见上文）：

   ```json
   {
     "engine": "http",
     "ref_audio_path": "D:/VoxDesk/data/voice/my_voice.wav",
     "prompt_text": "参考音频里逐字说出的那句话。"
   }
   ```

5. **生效与验证**：重启 `server.py` → 主程序托管拉起 GSV（首启约 20–60s，占约
   ~2.5GB 内存 / 1.7GB 显存）→ 查 `/api/health`：`tts_engine=http`、
   `tts_degraded=false`、`tts_service.state=running`。首次合成较慢（含 CUDA graph
   捕获，约 10–16s），热句约 2–6s；输出为 v5 的 48kHz 单声道 WAV。

**没有现成参考音频时**：可用本地 Piper 先合成一段 3–10 秒中文，把合成文本当逐字稿，
作为临时默认音色（`data/voice/reference.wav` 这类）；或直接用 `engine: piper` /
`sapi` 系统音色。想要像某个角色/某个人的声音，只能靠对应的高质量参考音频。

> 音色属于 TTS，不属于 Persona/Policy（「音色不是性格」）：想改**说话方式**走
> Persona/Policy 的纠错流程；想改**声音**改这里的参考音频与后端配置。

## GSV 托管与降级契约（B3）

`engine: http` 时由主程序（`server.py`）托管 GPT-SoVITS 独立运行时的生命周期，日常
不用先手动开服务：

- **先探端口再决定**：`127.0.0.1:<gsv_port>` 已被占用 → 协议探测
  （`POST /tts {}` 期望 `400 {"message":"ref_audio_path is required"}`，零推理）。
  健康则标记 `external` 复用、不 spawn；不健康则 `failed` 并降级——避免白等一次完整
  模型加载才拿到「端口占用」的退出码。
- **托管启动**：未占用 → 写托管 YAML → spawn
  `runtime\python.exe -I api_v2.py -a 127.0.0.1 -p <port> -c <yaml>` → 轮询 TCP
  connect（`gsv_start_timeout` 默认 120s）→ listen 后再做一次协议探测。失败杀进程标
  `failed`，**不抛异常**（降级由调用方决定）。
- **崩溃重启**：运行中退出 → 有限次退避重启（`gsv_restart_limit`，默认 3）；退出码 3
  （端口占用）不热循环，先查端口；超限 `failed`。
- **日志**：子进程 stdout/stderr 是 GBK/cp936（`-I` 隐含 `-E`），读取线程按
  `errors="replace"` 解码，只保留截断 tail 供诊断，不阻塞主流程。
- **退出清理**：`terminate → wait(5s) → kill`；主程序退出时显式 stop，另有 `atexit`
  兜底。
- **不拉起的情形**：`engine_ready()` 为 False（缺 `ref_audio_path` / `prompt_text`，
  用户尚未提供参考音频的现状）时不拉起 GSV、直接降级；`gsv_autostart=false` 时不托管
  （用已在运行的外部服务）。
- **降级包装**（`fallback.py`，`fallback_enabled` 默认 true）：GSV 首次失败后**永久**
  切 SAPI（v1 不自动回切，避免每句都等 HTTP 超时）；`signature` 随活跃引擎变化，
  缓存键必须变，否则会命中旧音色缓存；`voices()` / `loaded` 跟随活跃引擎。
- **预热失败不阻塞**：`voice_app.warmup()` 按 ASR/TTS 分段容错，`server.prepare()`
  打印 `[startup]` 警告后照常启动 Web。
- **`/api/health`**（只读）：`tts_engine`（活跃引擎）、`tts_degraded`、
  `tts_service`（托管器 `state/pid/port/restarts/last_error/log_tail`）；
  `tts_loaded` 跟随活跃引擎。

托管/降级相关配置键（JSON 键名 = `TTSConfig` 字段）：`fallback_enabled`、
`gsv_autostart`、`gsv_port`、`gsv_start_timeout`、`gsv_restart_limit`、`gsv_yaml_path`、
`gsv_runtime_python`、`gsv_api_script` 等。

## 四个设计选择（都不是随手写的）

### 1. 换代（generation）而不是「取消任务」

每次 `speak()` 把 `_gen + 1`，队列里的旧任务带着旧代号，播放线程看到代号不匹配就
丢弃。好处：`stop()` 不需要真去取消一个正在合成的任务（SAPI 没有取消接口），结果
自然作废。

### 2. 合成线程与播放线程分开

播放第一段的同时，第二段已经在合成，句与句之间没有「合成 - 播放 - 合成」的空档。

### 3. 打断用「异步播放 + 轮询」，不是「同步播放 + SND_PURGE」

设计骨架原本写的是同步播放 + 另线程 `SND_PURGE`，这条路**走不通**：`SND_PURGE`
只停**调用线程自己**的发声。所以改成异步播放 + 10ms 轮询取消标志，在**同一个线程**
里 purge。

### 4. 缓存键里必须带 `engine.signature`

SAPI 与 Piper 的签名不同（`sapi|...` vs `piper|zh_CN-huayan-medium|...`），GSV 的
签名包含服务地址、参考音频标识与提示文本，所以换引擎或换音色后**不会读到旧音频**。
这不是巧合，是缓存规则从第一版起就写死的。

## 两个踩过的坑

1. **`Win32 exception occurred releasing IUnknown`**：SAPI 是 COM，`SpVoice` 必须在
   `CoUninitialize()` 之前释放。解法：把所有 COM 引用关进 `_collect` / `_speak` /
   `_synth` 的栈帧。
2. **中文乱码**：Python 默认 cp936 输出、PowerShell 按 UTF-8 解码。解法：
   `enable_utf8()`。

## 已知限制

| 限制 | 影响 | 何时解决 |
| --- | --- | --- |
| GPT-SoVITS 无内置音色，必须提供 3–10 秒参考音频 + 逐字稿 | 音色完全由素材决定 | 持续（见「定制音色」；无素材时降级 SAPI / Piper） |
| Piper `zh_CN-huayan` 只有一个女声 | 无男声、无法换音色 | 用 GSV 参考音色（见「定制音色」） |
| 没有流式合成接口 | 单段最长 50 字，仍要等这一段合成完 | M6 接 CosyVoice 前 |
| `stop()` 后不保留「已播到哪」 | 只能重播整段 | M2 接对话时不重要（一句话级别） |
| Piper 是 GPL-3.0 | 开源分发需评估 | 换 CosyVoice（Apache-2.0）或 MeloTTS（MIT） |

## 怎么跑

```powershell
# 在仓库根下
cd tts
uv sync

# SAPI（对照后端）
uv run python scripts/speak_once.py --voice "Huihui"

# Piper
uv run python scripts/say.py --engine piper --text "第一句。第二句。第三句。" --stats

# 长文本 + 中途打断
uv run python scripts/say.py --engine piper --file note.txt --stop-after 1.5

# 单测（不出声）
uv run pytest -q
```
