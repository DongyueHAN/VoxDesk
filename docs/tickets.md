# 票板

三条线并行开发，各自的 worktree：`memory-line`（A 线）、`tts-line`（B 线）、`llm-line`（C 线）。每张票一个干净窗口，交付前必须 **197 条既有测试保持绿**。

## M1 里程碑验收

对它连说三次"别用列表"，第三轮起回答不再用列表；重启进程后规矩仍在；对一条回答点「不喜欢」并选"太长"，同类问题的回答变短；问它"我上次说过什么"，它调用回忆工具并答对。同期 TTS 默认走 GPT-SoVITS 的参考音色，**把它关掉之后对话仍然可用**（回落系统音色）。

## 票面

| ID | 标题 | 线 | 阻塞边 | 主要触碰 |
|---|---|---|---|---|
| A1 | 事件日志与投影 | A | — | 新 events 模块、`voice_app.py` 落事件 |
| A2 | 尾注信号面 | A | A1、C2（软） | `static/app.js`、`static/app.css`、`server.py` 路由、新 signals 模块 |
| A3 | 分类器 | A | A2 | 新 classifier 模块、`llm.py` 窄调用 |
| A4 | 晋升与版本 | A | A3 | 新 promote 模块、`server.py` 路由、`voice_app.py` 边界钩子 |
| A5 | 编译注入 | A | A4（软） | `prompts.py`、`voice_app._build_messages` |
| A6 | 回忆工具 | A | A1 | `prompts.py` 工具声明、新 recall 模块 |
| A7 | 技能库 | A | A5 | 新 skills 模块、`prompts.py` 索引 |
| B1 | HttpEngine 适配器 | B | — | 新 `tts/.../http_engine.py`、`tts/.../__init__.py`、`tests/test_tts_seam.py` |
| B2 | 引擎选择与配置 | B | B1 | 新 config 模块、`server.py:40` |
| B3 | 托管与降级 | B | B2 | 新 supervisor 模块、`server.py main()`、`voice_app.warmup` |
| C1 | 模板注册与密钥解析 | C | — | `llm.py` 工厂区、新 templates 数据、`providers.py` 工厂 |
| C2 | usage 归一化与落库 | C | C1 | `llm.py` 响应解析、`voice_app.py` 落库字段、`store.py` 字段 |
| G1 | 注释门脚本 | 共享 | — | 新 `scripts/check_comments.py`、质量门入口 |

## A 线

**A1 事件日志与投影**：每轮对话消息追加为事件，投影出时间线与全文索引。验收：能按关键词与时间取回指定消息。这是 A6 的数据基础，也是第一张不依赖任何 UI 的票。

**A2 尾注信号面**：把现有 `msg-tools` 从「复制 / 重播」扩展到六个按钮，删掉分享；「不喜欢」弹出属性纠正窗口，属性**多选**，一个都没选但有文本时由分类器猜一个或多个属性；点击写入信号事件；额度按钮显示 tokens，缓存命中仅在归一化字段存在时显示（软依赖 C2，可先只显 tokens）。验收：点一次「不喜欢」并选属性，能在库里查到一条带属性的事件。

**A3 分类器**：信号事件 → 候选（属性、目标子系统、建议文本、置信度）。它只做分类，不做评审。验收：一条"别用列表"的事件产出目标为 Policy 的候选。

**A4 晋升与版本**：在会话边界晋升，产出可回退的快照与 diff，每条 Policy 可单独停用，回退只能由用户发起。验收：晋升后注入文本含新规则，回退后不含。

**A5 编译注入**：把 `current` 拼成 system 前缀并真正接进聊天路径；`mode` 映射到 Persona 卡。验收：golden set 里"别用列表"那条断言由红转绿。

**A6 回忆工具**：把检索做成 `recall(query)` 工具，另提供每轮注入的开关。验收：问"我上次说过什么"时工具被调用且答对。

**A7 技能库**：技能索引常驻、正文按需取用。验收：新增一个技能文件后，模型能按需取到它的正文。

## B 线

**B1 HttpEngine 适配器**：实现 `synth(text, out_path)`，调用 `POST /tts` 取回 wav；采样率由引擎自报，同步放宽 22050 的断言。验收：假 HTTP 服务下产出有效 wav，且调用方未 import 具体引擎。

**B2 引擎选择与配置**：`make_engine` 增 `http` 分支与配置项（地址、参考音频、提示文本、超时），权重钉死 v5 三个绝对路径（见 spec），`server.py:40` 从配置读，SAPI 与 Piper 保留。验收：改配置即可在三后端间切换。

**B3 托管与降级**：主程序拉起独立运行时、健康检查、崩溃重启、退出清理；预热失败不阻塞启动并回落 SAPI。验收：把外部服务关掉，Web 仍能启动并完成一轮对话。

## C 线

**C1 模板注册与密钥解析**：五个模板（openai / claude / qwen / deepseek / glm）作为数据注册；OpenAI 兼容族共用一套实现，claude 独立 adapter；key 走 `.env`，当前选择走配置。验收：假 HTTP 下五个模板各完成一轮对话且请求形状正确；DeepSeek 默认路径逐字不变。

**C2 usage 归一化与落库**：响应 usage 归一化为 tokens 三键加可选 `cache_hit_tokens`，字段缺失不产出该键；归一化结果落进会话消息字段。验收：带缓存字段的假响应落库后可读到 `cache_hit_tokens`，不带的读不到；A2 的额度按钮据此显隐。

## 共享门

**G1 注释门脚本**：确定性检查源码不含注释（Python 的 COMMENT token 与 docstring，js/css/html/ps1 的注释 token），接进质量门。不阻塞开发，但**阻塞第一次跨历史合并**：合并结果必须过门。纪律与实测结局见 `docs/design/comment-free-merges.md`。

## 碰撞面

两条线都会碰 `server.py` 与 `voice_app.py`。分工约定：

- A 线只改 `server.py` 的**路由分发区**、`voice_app.py` 的 `_build_messages` 与消息落库处。
- B 线只改 `server.py` 的**引擎构造区**（`make_engine` 那一行）与 `voice_app.warmup`。
- C 线只改 `llm.py` 与 `providers.py` 的**工厂区**；A3 分类器经 `providers.get_llm` 取客户端，不碰 `llm.py` 内部。
- 冲突时后开工的线 rebase；同一文件的两处改动不得交叉。

## 状态

全部 `proposed`，等待批准后开工。A5 对 A4 是**软依赖**：可以先用人工预置的 `current` 数据把编译与注入跑通，不必等晋升机制完成。
