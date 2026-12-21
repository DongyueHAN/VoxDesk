# Domain docs · 指针

| 类别 | 位置 | 说明 |
| --- | --- | --- |
| GLOSSARY | [GLOSSARY.md](../../GLOSSARY.md) | 唯一术语表：产品语言 + 工程词 |
| ADR | [docs/adr/](../adr/) | 唯一活线 0001–0009，续号 0010；标题清单见 README 文档地图 |
| 变更记录 | [CHANGELOG.md](../../CHANGELOG.md) | 唯一版本流水（版本线治理见 ADR-0005） |
| 票板 | [docs/tickets.md](../tickets.md) | `.scratch/<feature>/` 仅本地脚手架（gitignored），不承载 durable 决策 |

## Matt 技能的仓库配置

- 选择自定义跟踪方式。已确认的规格并入现有 `docs/spec/` 对应文件，正式任务只进 [票板](../tickets.md)。每张票写清可单独验证的行为、验收条件和阻塞票 ID。研究来源、原始轨迹和临时草稿留在 `.scratch/`。
- 分诊只表示接下来由谁处理。待分诊 `needs-triage`、缺信息 `needs-info`、可交给 Agent `ready-for-agent`、待人工决定 `ready-for-human`、不采纳 `wontfix`。进度独立记录，保留历史票号与状态。
- 评审时分别对照仓库规则和原始意图。先核查目标提交、入口和测试，再决定修复实现、调整契约或留票。单一领域上下文沿用上表，禁止把实验结果当作应用承诺。

**治理**：

- ID 永不复用、永不重排（ADR 编号与票 ID 一经分配，不作废重排）；推翻生效 ADR 须需求方批准（硬规定见 AGENTS.md）。
- 术语结晶即更新 GLOSSARY；规范决策落 `docs/adr/`。
- 旧两套 ADR（规范区 ADR-0001…0011、实现区 ADR-0001…0015）已于 2026-12-07 删除，追溯走 git 历史（基线 `4f8c632` 及之前）。
