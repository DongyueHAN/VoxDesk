# 大肥鱼桌宠素材

原作者 **YunYueSama** · 原仓库 [YunYueSama/codex-deepseek-pet](https://github.com/YunYueSama/codex-deepseek-pet)

本目录供桌宠界面开发选用，未更改 VoxDesk 默认形象。原图集按原文件保留。头像、图标、姿态组合、口型和气泡预览为本地改编。请一并保留[完整许可](LICENSE)和[素材说明](ASSET_LICENSE.md)。第三方参考、商标等权利按原说明处理。本目录不含社区参考原图。

![动作总览](preview/gallery.png)

## 图集索引

编号从 0 开始，按从左至右、从上至下排列。四张 WebP 图集每行 4 格，每格 512 × 512 像素。

| 素材 | 用法 |
| --- | --- |
| [idle-front.png](idle-front.png) | 横向两格，0 静态待机，1 休息 |
| [expressions.webp](expressions.webp) | 0 空闲，1 倾听，2 原版回答，3 被打断或待确认 |
| [dense-wave.webp](dense-wave.webp) | 0–19 挥手序列，参考间隔 65 ms |
| [work-think.webp](work-think.webp) | 3 睁眼托腮，4 闭眼点头 |
| [work-feedback.webp](work-feedback.webp) | 2 异常反馈，10 摸头 |
| [portrait.png](portrait.png) · [pet.ico](pet.ico) | 头像及 Windows 快捷方式图标 |

[方案对照](preview/alternatives.png)中的 C 为当前选用方案。回答时用托腮第 3 帧，随播放音量驱动口型。恢复播放时约 530 ms 内轻点一次头，中段切换第 4 帧，随后回到第 3 帧。帧内口型中心分别约为 (208, 244) 和 (211, 246)。点头不延迟播放。

[预览目录](preview)含透明窗口截图、八种动作、旧版回答及恢复动作对照。气泡为演示文案。
