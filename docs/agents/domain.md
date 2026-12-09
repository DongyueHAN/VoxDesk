# Domain docs · 指针

| 类别 | 位置 | 说明 |
| --- | --- | --- |
| GLOSSARY | [GLOSSARY.md](../../GLOSSARY.md) | 唯一术语表：产品语言 + 工程词 |
| ADR | [docs/adr/](../adr/) | 唯一活线 0001–0009，续号 0010；标题清单见 README 文档地图 |
| 变更记录 | [CHANGELOG.md](../../CHANGELOG.md) | 唯一版本流水（版本线治理见 ADR-0005） |
| 票板 | [docs/tickets.md](../tickets.md) | `.scratch/<feature>/` 仅本地脚手架（gitignored），不承载 durable 决策 |

**治理**：

- ID 永不复用、永不重排（ADR 编号与票 ID 一经分配，不作废重排）；推翻生效 ADR 须需求方批准（硬规定见 AGENTS.md）。
- 术语结晶即更新 GLOSSARY；规范决策落 `docs/adr/`。
- 旧两套 ADR（规范区 ADR-0001…0011、实现区 ADR-0001…0015）已于 2026-12-07 删除，追溯走 git 历史（基线 `4f8c632` 及之前）。
