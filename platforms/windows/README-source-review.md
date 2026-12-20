# Windows DSH 开发基线

以 [Windows 源码 a6930ec](https://github.com/DongyueHAN/vox-assistant-plugin/tree/a6930ecf338db034294c17925d4c0ebc3922d78e/platforms/windows) 为来源，保留 GPL-3.0-only 许可及原有声明。VoxDesk 在 2026-12-20 修改了插件入口、模型调用、语音服务、前端、配置和构建。插件使用独立 ID voxdesk-dsh。请在独立宿主配置中测试，避免和原插件同时加载桌面组件。

## 构建约束

- 宿主契约以 [DSH 0.3.0-rc.4](https://github.com/deepseek-ai/deepseek-harness/tree/22a53e17f6b4c38096bfa655da76c46f2f9887b3/packages/llm/llm/src) 为准。由宿主提供注册模型和授权。插件不接受用户密钥。模型切换后需重新确认。使用 [ws 8.23.2](https://www.npmjs.com/package/ws/v/8.23.2)，MIT，分发时保留版权和许可。开发插件需要能访问本仓库的 Python 环境，入口见根 README。
- 记忆、上下文组装、工具执行和会话持久化统一归 VoxDesk。插件侧只保存 UI 偏好与授权，运行中持有当前会话标识。回放回执仅控制音频。禁止引入独立对话存储、旧记录迁移或二次拼接历史。拒绝未经授权的模型替换和远程请求。
- 本地语音依赖由开发者独立配置。参考[构建清单](https://github.com/DongyueHAN/vox-assistant-plugin/blob/a6930ecf338db034294c17925d4c0ebc3922d78e/docs/windows-clean-rebuild.md)和[模型来源与校验值](https://github.com/DongyueHAN/vox-assistant-plugin/blob/314b01416a43bb1885201deadc4495332bc2c31e/docs/windows-models.md)。在 MSVC x64 开发环境中配置 SHERPA_ROOT、ORT_INCLUDE、ORT_LIB_DIR 后运行下列命令。

~~~powershell
cargo build --locked --release --bins --target x86_64-pc-windows-msvc --manifest-path platforms/windows/native/Cargo.toml
~~~

将已验证的 xiaoziears.exe、xiaozitts.exe 和对应 DLL 放入 arch/plugin/voice/native。按清单单独准备 ASR、KWS、VAD、ZipVoice、Vocos、英文词表与获授权的本地声线。仓库不分发模型、语音样本、宿主或 SDK。回环测试只验证协议及对话行为。原生构建、宿主装载、真实模型及设备听感分别验收。

默认预览使用内置图标。仅在获授权时，在本地单独准备[桌面素材 cd8f353](https://github.com/DongyueHAN/vox-assistant-plugin/tree/cd8f353b36d73528e64e1f0098ae630be52c2798/assets/ui-media)。将两张 WebP 和三段 Windows PCM 放在同一个目录，并提供以文件名为键、SHA-256 小写十六进制为值的 manifest.json。把 XIAOZI_ARCH_RENDER_ASSETS 指向该目录后构建。素材和生成的客户端都不提交。
