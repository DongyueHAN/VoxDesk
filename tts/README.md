# tts · 第一个切片

> **S0 已跑通**（2026-11-04）：机器能念中文，且能合成到 WAV 落盘。
> **S1 已跑通**（2026-11-04）：分句 + 缓存 + 队列 + 打断，四项验收全过。
> **S2 已跑通**（2026-11-05）：加 `PiperEngine`，**`service.py` 一行未改**。
> **B2 已接入**（2026-12-08）：TTS 后端由配置选择（默认 `http` = GSV 参考音色）；
> 真音色未验收——缺用户提供的参考音频 wav + 逐字稿。
> **B3 已接入**（2026-12-08）：主程序托管 GSV 进程（拉起/就绪/崩溃重启/退出清理），
> 预热失败不阻塞启动，GSV 不可用时自动回落 SAPI。真 GSV 已用**合成参考音频**
> 跑通「托管→真合成→停止」；用户真音色仍未验收（缺用户参考音频）。

| 项 | 值 |
| --- | --- |
| 冲刺 | S0 出声 → S1 可交付 → **S2 换引擎**（见文档仓 `docs/12-process.md`） |
| 引擎 | **Piper（`piper1-gpl` 1.8.0，ONNX）** 上线；SAPI 保留作对照 |
| 解释器 | Python 3.11.17（uv 管理，落在 `D:\uv-python\`） |
| 依赖 | `pywin32==312`、`piper-tts==1.8.0`、`onnxruntime==1.31.1`；开发 `pytest==9.2.0` |
| 模型 | `models/zh_CN-huayan-medium.onnx`（60 MB，22.05 kHz），gitignore 不提交 |
| 测试 | 13 个单测（切句 + 队列/缓存），`uv run pytest -q` |

---

## 已实现的 C4 图

**这张图的第一条规则：图里出现 = 代码里存在。** 计划中但没写的东西不进图，只进 §3.4 的表。
S2 完成后，`PiperEngine` 从 §3.4 的表里消失、出现在下面两张图里——这就是"图随代码长"。

### 3.1 `CTX-07` · 上下文（已实现）

它跟谁打交道。**没有网络节点、没有云端**，因为现在真的没有。

```mermaid
%% diagram: CTX-07 TTS 切片上下文（已实现） | updated: 2026-11-05
flowchart LR
    CALL["调用方<br/>scripts/say.py · accept_s1.py"]
    TTS["TTS 切片<br/>voxdesk_tts · Python 3.11"]
    SAPI["Windows SAPI 5<br/>SpVoice / SpFileStream（COM）"]
    WINMM["Windows 音频<br/>winsound.PlaySound（winmm）"]
    SPK(["扬声器"])
    DISK[("本地磁盘<br/>cache/ · out/ · models/")]

    CALL -->|"speak() / stop()"| TTS
    TTS -->|"合成请求（COM，仅 SAPI）"| SAPI
    SAPI -->|"WAV · PCM 22.05kHz"| DISK
    TTS -->|"读取 WAV"| DISK
    TTS -->|"异步播放 / purge"| WINMM
    WINMM --> SPK
```

**读法**：两个 Windows 子系统分工明确——**SAPI 只负责合成**（写 WAV），**winmm 只负责播放**。
把它们画成一条线是错的，这也是 S1 打断能做成的前提：播放受我们自己的线程控制。

> **为什么 L1 里没有 Piper**：Piper 是**进程内库**（onnxruntime 推理），不是外部系统。
> C4 的上下文图只画"进程之外的依赖"，Piper 出现在下一层的容器图里。

### 3.2 `C4-07` · 运行容器（已实现）

进程与线程边界。整个切片是**一个 `python.exe` 进程**，没有服务、没有端口。

```mermaid
%% diagram: C4-07 TTS 切片容器（已实现） | updated: 2026-11-05
flowchart TB
    subgraph PROC["python.exe · 单进程 · .venv"]
        CLI["CLI 线程<br/>say.py / accept_s1.py"]
        SVC["TTSService<br/>队列 · 换代 · 缓存键"]
        SYN["tts-synth 线程"]
        PLAY["tts-play 线程"]
        ORT["onnxruntime<br/>（进程内推理）"]
    end
    subgraph OS["Windows 本机子系统"]
        SAPI["SAPI 5（COM）"]
        WINMM["winmm"]
    end
    CACHE[("cache/*.wav")]
    SPK(["扬声器"])

    CLI -->|"speak() 立刻返回"| SVC
    SVC -->|"投递分段"| SYN
    SYN -->|"SapiEngine"| SAPI
    SYN -->|"PiperEngine"| ORT
    SAPI -->|"写文件"| CACHE
    ORT -->|"写文件"| CACHE
    SYN -->|"WAV 路径"| PLAY
    PLAY -->|"WavPlayer.play"| WINMM
    WINMM --> SPK
    SVC -.->|"stop()：换代 + 清空 + purge"| PLAY
```

**读法**：三个线程各司其职——CLI 只投递，`tts-synth` 只合成，`tts-play` 只播放。
`stop()` 不阻塞等待，它改代号（generation）让队列里的旧任务自然作废。
**新引擎没有新增进程、没有新增端口**：`onnxruntime` 就在 `tts-synth` 线程里跑。

### 3.3 `C3-07` · 代码组件（已实现）

模块与类，以及那个可替换点——现在它下面挂了**两个**实现。

```mermaid
%% diagram: C3-07 TTS 切片组件（已实现） | updated: 2026-11-05
flowchart LR
    subgraph PURE["纯函数 · 可单测"]
        SPL["splitter.split<br/>句末断 → 合并短句 → 超长硬切"]
    end
    subgraph SERVICE["service.py（S2 未改动）"]
        SVC["TTSService"]
        Q1["合成队列"]
        Q2["播放队列"]
        GEN["换代计数<br/>_gen + 1"]
        KEY["缓存键<br/>sha1(engine.signature + text)"]
    end
    subgraph ADAPTER["适配层 · 可替换点"]
        ENG{{"TTSEngine 协议<br/>voices() · synth()"}}
        SAPI_E["SapiEngine<br/>pywin32 COM"]
        PIPE_E["PiperEngine<br/>onnxruntime · 60MB"]
        PLY["WavPlayer"]
    end

    SPL -->|"list[str]"| SVC
    SVC --> GEN
    SVC --> KEY
    SVC --> Q1
    Q1 -->|"text + wav 路径"| SAPI_E
    Q1 -->|"text + wav 路径"| PIPE_E
    SAPI_E --> Q2
    PIPE_E --> Q2
    Q2 --> PLY
    ENG -.->|"被实现"| SAPI_E
    ENG -.->|"被实现"| PIPE_E
```

**读法**：六边形是 `TTSEngine` 协议，下面挂两个实心节点——这就是 S2 的全部意义。
`Q1` 到两个引擎的箭头是**同一个队列**：引擎换了，队列、缓存、播放、打断全都不用动。

### 3.4 未实现（刻意不画）

| 计划 | 属于 | 会出现在图里的条件 |
| --- | --- | --- |
| 流式合成 `synth_chunks()` | M6 | 接 CosyVoice 时才需要（`docs/09` §3.3） |
| 与 `CMP-02` 会话网关的对接 | M2 | 上层打通后，`TTSService.speak()` 变成 `IF-05` 的一个实现 |
| 缓存淘汰策略 | M2 之后 | 缓存目录真的涨到影响磁盘时 |
| GPU 推理（`use_cuda=True`） | 待定 | 装 `onnxruntime-gpu` 并实测**确实更快**之后 |

> 这张表是"想法的坟场"：想加功能先写在这里，等真写完了再挪进图。

---

## 实测

### S2 引擎对比（同一段文本、同一套 `TTSService`）

| 引擎 | 模型加载 | 合成耗时 | 音频时长 | 实时因子 | 首音（冷） | 打断 | 二次播放 | 体积 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **SAPI** | — | 0.08 s | 9.12 s | 0.009 | 103 ms | 13.5 ms | 1 命中 / 0 合成 | 0（系统自带） |
| **Piper** | 2.23 s | 0.157 s | 6.06 s | **0.026** | 169 ms | 16.8 ms | 1 命中 / 0 合成 | **60 MB** |

两点值得记：

- **同一段中文，Piper 只要 6.06 s，SAPI 要 9.12 s**——SAPI 的默认语速明显偏慢
- **模型加载 2.23 s 是一次性成本**：`make_engine(..., warmup=True)` 在服务启动时加载，
  不把它算进"首音"；否则第一句话会是 2.4 s

### 验收（`scripts/accept_s1.py`，两个引擎各跑一遍）

| 项 | SAPI | Piper |
| --- | --- | --- |
| B-1 分句 | 445 字 → 10 段，最长 46 | 同左（纯函数，与引擎无关） |
| B-2 首音 | 91 ms | **56 ms** |
| B-3 打断 | 38.8 ms | **12.2 ms** |
| B-4 缓存 | 二轮合成 0 段 | 同左 |

### 离线（`C-1`）

把 `HTTP_PROXY / HTTPS_PROXY / ALL_PROXY` 全部指向一个死端口（`127.0.0.1:1`）后合成：

```
offline synth ok  0.099s  audio 2.62s
```

模型在本地、推理在本地、播放走 winmm——**没有任何一处需要网络**。

## 怎么跑

```powershell
cd D:\VoxDesk\tts
uv sync

# SAPI（对照）
uv run python scripts/speak_once.py --voice "Huihui"

# Piper（上线引擎）
uv run python scripts/say.py --engine piper --text "第一句。第二句。第三句。" --stats

# 长文本 + 中途打断
uv run python scripts/say.py --engine piper --file note.txt --stop-after 1.5

# 验收（两个引擎各跑一遍）
uv run python scripts/accept_s1.py --engine sapi
uv run python scripts/accept_s1.py --engine piper

# A/B 基准（出上面那张表）
uv run python scripts/bench_engines.py

# 单测（不出声）
uv run pytest -q
```

## 切换 TTS 后端（B2 配置）

三个后端由**配置**选择，不改代码、不重装依赖：`http`（GPT-SoVITS v5 本地服务，默认）、
`piper`、`sapi`。配置默认读仓根 `data/tts_config.json`（gitignored；不存在则用内置默认），
键名就是 `voxdesk_tts.config.TTSConfig` 的字段名：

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

- `engine` ∈ `http` / `piper` / `sapi`；改完重启 `server.py` 即生效（票面验收：三后端切换）。
- 优先级：显式参数 > 环境变量 > JSON > 内置默认。少量环境变量覆盖：
  `VOXDESK_TTS_ENGINE`、`VOXDESK_TTS_HTTP_BASE_URL`、`VOXDESK_TTS_REF_AUDIO`、
  `VOXDESK_TTS_PROMPT_TEXT`、`VOXDESK_TTS_TIMEOUT`。
- 坏 JSON / 未知键 / 非法引擎值**直接报错**（不静默落回旧引擎）；`python -c` /
  单测里可 `TTSConfig().describe()` 查看生效配置。
- `http` 的权重钉死 v5（见 `docs/spec/tts-gsv.md`）：GPT `s1v3.ckpt`、SoVITS
  `gsv-v5-pretrained/s2Gv5turbo.pth`（`gsv_version: v5dev` 时派生 `s2Gv5dev.pth`），
  声码器由 GSV 按 version 自动取。托管 YAML 由 `TTSConfig.gsv_yaml_text()` 生成到
  `data/gsv/tts_infer.yaml`——服务端启动会重写它，所以必须留在可写目录。
- `http` 缺 `ref_audio_path` / `prompt_text` 时 `TTSConfig.engine_ready()` 为 False
  （用户尚未提供参考音频的现状）：组合根不崩，也不拉起 GSV，直接降级到系统音色
  （B3 托管/降级）。

> 真 GSV 合成未验证（2026-12-08）：缺用户提供的参考音频 wav + 逐字稿；HTTP 契约由
> `tests/test_http_engine.py` 的假服务钉住，配置/权重路径由 `tests/test_tts_config.py` 钉住。

## GSV 托管与降级（B3）

`engine: http` 时由主程序（`server.py`）负责 GPT-SoVITS 独立运行时的生命周期，
日常不用先手动开服务：

- **先探端口再决定**：`127.0.0.1:<gsv_port>` 已被占用 → 协议探测
  （`POST /tts {}` 期望 `400 {"message":"ref_audio_path is required"}`，零推理）。
  健康则标记 `external` 复用、不 spawn；不健康则 `failed` 并降级——避免白等一次
  完整模型加载才拿到退出码 3（GSV 事实笔记 §6.2）。
- **托管启动**：未占用 → 写托管 YAML（默认 `data/gsv/tts_infer.yaml`，服务端启动会
  重写它，**必须可写**）→ spawn
  `runtime\python.exe -I api_v2.py -a 127.0.0.1 -p <port> -c <yaml>` → 轮询
  TCP connect（`gsv_start_timeout` 默认 120s；冷启动实测 ~57-61s）→ 就绪后再做
  一次协议探测。失败杀进程标 `failed`，**不抛异常**（调用方决定降级）。
- **崩溃重启**：运行中退出 → 有限次退避重启（`gsv_restart_limit`，默认 3）；
  退出码 3（端口占用）不热循环，先查端口；超限 `failed`。
- **日志**：stdout/stderr 用线程按 **GBK**（`-I` 下是 cp936）`errors=replace` 解码，
  保留截断 tail 供诊断，不阻塞主流程。
- **退出清理**：`terminate → wait(5s) → kill`（Windows 无子进程需清理），
  主程序退出时显式 stop，另有 `atexit` 兜底。
- **不拉起的情形**：`engine_ready()` 为 False（缺 `ref_audio_path`/`prompt_text`，
  用户尚未提供参考音频的现状）时不拉起 GSV、直接降级，不干等超时；
  `gsv_autostart=false` 时不托管（用已在运行的外部服务）。
- **降级包装**（`fallback.py`，`fallback_enabled` 默认 true）：GSV 首次失败后
  **永久**切 SAPI（v1 不自动回切，避免每句都等 HTTP 超时）；`signature` 随之变成
  SAPI 的——缓存键必须变，否则命中旧音色缓存；`voices()`/`loaded` 跟随活跃引擎。
- **预热失败不阻塞**：`voice_app.warmup()` 按 ASR/TTS 分段容错，`server.prepare()`
  打印 `[startup]` 警告后照常启动 Web。
- `/api/health` 新增（只读）：`tts_engine`（活跃引擎）、`tts_degraded`、
  `tts_service`（托管器 `state/pid/port/restarts/last_error/log_tail`）；
  `/api/health` 的 `tts_loaded` 跟随活跃引擎。

配置补充（`data/tts_config.json` 键名 = `TTSConfig` 字段）：
`fallback_enabled`、`gsv_autostart`、`gsv_port`、`gsv_start_timeout`、
`gsv_restart_limit`、`gsv_yaml_path`、`gsv_runtime_python`、`gsv_api_script` 等。

### 真机验证（2026-12-08，`D:\Models\GPT-SoVITS-v5-20261006`，RTX 4060 Laptop）

用 SAPI 不可用（本会话无音频驱动）时的替代方案：临时生成 5s/16kHz 单声道参考音频，
临时配置 `TTSConfig(ref_audio_path=<临时>, prompt_text="这是用于测试的参考音频。")`：

| 项 | 实测 |
| --- | --- |
| `GSVSupervisor.start()` | `running`，约 **26s**（热缓存；冷启动 ~57-61s），pid 有值、restarts=0 |
| 托管 YAML | 写在可写目录（非模型目录出厂文件），服务端正常改写 |
| 首次 `HttpEngine.synth` | **16.65s** → 0.44s 音频；含首句 prompt 缓存 + CUDA graph 捕获 |
| 第二次 `synth` | **2.97s** → 4.68s 音频（GSV 服务端日志：`3.455 0.063 2.383 1.619`） |
| 输出 WAV | **48000 Hz / mono / 16-bit**（v5 自报采样率），`RIFF/WAVE` 合法 |
| `stop()` | **0.19s**，pid 归 null，端口释放、无子进程残留 |
| 关服务后降级 | `FallbackTTSEngine`：真 HttpEngine 失败 → `degraded=true`、原因含超时、走 fallback 出 wav |
| Web 全链路 | 默认配置（缺参考音频）：Web **315ms 启动**（ASR/TTS 预热失败只告警），一轮对话文字正常、`tts_error` 说明 SAPI 不可用；配置真 GSV 后：`tts_service.state=running`、chat `tts_ms≈12.9s`、音频 48kHz 11.92s、退出后 GSV 进程消失 |

> 未验证：**用户真音色**（缺用户参考音频 wav + 逐字稿）；**真 SAPI 降级**（本会话
> 无音频驱动，`SpVoice.AudioOutputStream` 报 0x8004503A，降级链路以 fake fallback
> + 真 HttpEngine 失败验证）。
> 环境备注：本会话沙箱禁止「工作区 python 拉起的孙进程」写工作区外路径，而 GSV 的
> numba 缓存默认写模型目录；真机验证时用 `NUMBA_CACHE_DIR` 指到可写目录绕行。
> 真实交互会话里模型目录可写（直接命令行启动实测通过），产品代码不需要该绕行。

## 结构

```
tts/
├─ src/voxdesk_tts/
│  ├─ splitter.py   切句：句末断 → 合并短句 → 超长硬切（纯函数，最好测）
│  ├─ config.py     TTSConfig：JSON/环境变量/默认值 + 三后端选择 + GSV 托管配置（B2）
│  ├─ engine.py     TTSEngine 协议 + SapiEngine + PiperEngine + make_engine()
│  ├─ fallback.py   FallbackTTSEngine：GSV 失败后永久回落 SAPI（B3）
│  ├─ supervisor.py GSVSupervisor：拉起/就绪探测/崩溃重启/退出清理（B3）
│  ├─ http_engine.py HttpEngine：GSV api_v2 的 HTTP 适配器（B1）
│  ├─ player.py     WavPlayer：异步播放 + 10ms 轮询取消
│  ├─ service.py    队列 + 缓存 + 换代（generation）+ 统计（S2 未改动）
│  ├─ sapi.py       COM 封装（枚举 / 朗读 / 合成）
│  └─ console.py    UTF-8 控制台
├─ scripts/         probe_voices / speak_once / to_wav / say / accept_s1 / bench_engines
├─ tests/           test_splitter.py（9 个）+ test_service.py（4 个）
├─ models/          Piper 模型（gitignore，需手动下载）
├─ cache/           合成缓存（gitignore）
└─ out/             临时产物（gitignore）
```

## 四个设计选择（都不是随手写的）

### 1. 换代（generation）而不是"取消任务"

每次 `speak()` 把 `_gen + 1`，队列里的旧任务带着旧代号。播放线程看到代号不匹配就丢弃。
好处：`stop()` 不需要真去取消一个正在合成的任务（SAPI 没有取消接口），结果自然作废。

### 2. 合成线程与播放线程分开

播放第一段的同时，第二段已经在合成。所以句与句之间没有"合成 - 播放 - 合成"的空档。

### 3. 打断用"异步播放 + 轮询"，不是"同步播放 + SND_PURGE"

文档 `09` §7 的骨架写的是同步播放 + 另线程 `SND_PURGE`。**实测这条路走不通**：

```
同步播放，0.5s 时从另一线程 SND_PURGE
→ PlaySound 阻塞时长 4.55s（音频全长 4.40s），压根没停
```

原因：`SND_PURGE` 只停**调用线程自己**的发声。所以改成异步播放 + 10ms 轮询取消标志，
在**同一个线程**里 purge，实测静音延迟 12–39ms。

### 4. 缓存键里必须带 `engine.signature`

SAPI 与 Piper 的签名不同（`sapi|...` vs `piper|zh_CN-huayan-medium|...`），
所以换引擎后**不会读到旧引擎的音频**。这不是巧合，是 S1 就写死的规则。

## 两个踩过的坑

1. **`Win32 exception occurred releasing IUnknown`**：SAPI 是 COM，`SpVoice` 必须在 `CoUninitialize()` 之前释放。解法：把所有 COM 引用关进 `_collect` / `_speak` / `_synth` 的栈帧。
2. **中文乱码**：Python 默认 cp936 输出、PowerShell 按 UTF-8 解码。解法：`enable_utf8()`。

## 已知限制

| 限制 | 影响 | 何时解决 |
| --- | --- | --- |
| Piper `zh_CN-huayan` 只有一个女声 | 无男声、无法换音色 | 找其他 voice 或接 CosyVoice（M6） |
| 没有流式合成接口 | 单段最长 50 字，仍要等这一段合成完 | M6 接 CosyVoice 前 |
| `stop()` 后不保留"已播到哪" | 只能重播整段 | M2 接对话时不重要（一句话级别） |
| Piper 是 GPL-3.0 | 开源分发需评估 | 换 CosyVoice（Apache-2.0）或 MeloTTS（MIT） |

## 下一步（S3 = M1 端侧前端）

`sounddevice` 回调 → 队列 → Silero VAD 端点；RNNoise 带 bypass；PTT 热键。
TTS 这边挂着的只有一件事：**M6 用 CosyVoice 取代 Piper**（设计见文档仓 `docs/09`）。
