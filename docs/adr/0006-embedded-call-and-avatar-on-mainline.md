# ADR-0006 · 通话页与皮套人并入主线（陪伴 = 内嵌全双工通话）

- 状态：accepted
- 日期：2026-12-08T17:0x+08:00
- 关联：ADR-0012（Provider seam）、v1 档案 `project/voxdesk-call/VERSION-v1.md`（duplex-voice-agent 仓 tag v1.0）

## 背景

v1（w0.11–w0.16）在独立工作副本里做出了「陪伴模式 = 主页面内嵌豆包式语音电话 + Live2D 皮套人」，
已真机验收。主线（w0.9 M1 / v3.3.1）的陪伴仍是像素表情台 + 按住说话。用户要求第二版
**以主线为基座**把通话与皮套人加上去，而不是继续维护分叉。

## 决策

1. **陪伴开关 = 选界面，不新增页面**：`state.view`（text | companion）与 `state.mode`（会话人格）解耦。
   陪伴视图 `.companion-view` 绝对定位填顶栏以下主区域，`window.VoxCall.mount({layout:'embedded'})`
   挂进 `#companionCallHost`；像素表情台 `#companionStage` 在陪伴态隐藏。
   进陪伴**不自动拨号**；挂断**留在陪伴 idle**；「返回文字/通用」才销毁组件并打开该通 transcript。
2. **通话传输**：`call_ws.py` 独立 WS 端口（默认 8801，`--call-port` / `--no-call`），与 HTTP 同进程；
   `call_session.py` 复用主线 `VoiceApp.transcribe / chat_stream / synth_wav`，不另造编排。
3. **流式 seam 扩展**：`LLMProvider.complete_stream` 进 Protocol；`OpenAIChat.stream_chat`（SSE）＋
   `DeepSeekLLM.complete_stream`（transport 无流式时降级整段一次 yield）＋ `NullLLM` / `call_dev.EchoLLM`
   实现。`VoiceApp.chat_stream` 固定 `web=False`（通话不联网）、失败删新建会话、`_persist(speak=False)`、
   metrics 带 `first_token_ms`。**不新增第二套 LLM 入口**（ADR-0012 单入口约束保持）。
4. **emotion 词表统一**：`_classify_emotion` 输出 neutral/happy/confused/angry/surprised，与
   `avatar.EMOTIONS` / 前端 FACES / Live2D expression 名一致（v1 w0.14 的坑：旧 positive/neutral/negative
   三值匹配不到 expression，皮套人永远中性）。主线三处断言同步改 happy。
5. **Mac 开发机可跑**：`VOXDESK_TTS=say` 显式选 `SayEngine`（零模型）；`VOXDESK_LLM=echo` 演示模式；
   `VOXDESK_DATA_DIR` 隔离数据目录（e2e 不碰真实 data，避免活跃 30 条上限误报）。
   **不做平台自动兜底**——组合根契约测试（默认 http / 未就绪降级 sapi）跨平台保持原断言；
   Windows 专属测试（GSV yaml 钉 Windows 绝对路径 ×3、SAPI 降级 ×1）加 `skipUnless(win32)`；
   `tts` 包对 `sapi` / `winsound` 改懒导入（PEP 562 懒导出保持旧调用点）。
   单测 `main()` 一律 `--no-call`，不绑真实 WS 端口。
6. **许可边界**：Cubism Core（专有）与 fan-art 生成的 moc3/纹理/sprite **不入库**（.gitignore）；
   vendor 的 pixi / pixi-live2d-display 为 MIT 可入库；rig 工具链（Al2d GPL）仅本地运行，脚本入档不含产物。

## 后果

- 主线 M1 功能（连续对话 / auto-turn / 尾注信号 / 晋升 / recall / 技能 / 重生成）全部保留；
  陪伴态屏蔽 F2/F3 与连续对话（麦克风互斥），Escape 语义三分支（通话中=挂断留陪伴 / 陪伴 idle=回文字 / 文字=停播）。
- 皮套人资产独立验收后两条 cp 安装（`runtime/.` ＋ 改名入口 `model3.json`，第二条不能省）。
- 校验（Mac）：全量 804 跑 / 793 过 / 11 平台跳过；通话 e2e 三轮（真链路 / VAD 打断 / 客户端打断）PASS；
  headless 截图见 `docs/` 资产与本地归档。Windows 交付路径未在本机验证（登记为风险）。
