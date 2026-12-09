# Domain docs · 指针

| 类别 | 位置 | 说明 |
| --- | --- | --- |
| GLOSSARY | [GLOSSARY.md](../../GLOSSARY.md) | 唯一术语表：产品语言 + 工程词 |
| ADR | [docs/adr/](../adr/) | 唯一活线：0001 单文件 SQLite CQRS、0002 会话边界学习、0003 事件库旁路与旧 JSON 共存、0004 隐式信号与判断器边界、0005 单一变更记录与统一版本线、0006 受控演示默认值与 BYOK 透传形态、0007 借 OpenViking 范式自实现数据架构；续号 0008 |
| 变更记录 | [CHANGELOG.md](../../CHANGELOG.md) | 唯一版本流水（统一 `vX.Y.Z` 线，ADR-0005；历史 w/旧 v 线随文件保留） |
| 票板 | [docs/tickets.md](../tickets.md) | `.scratch/` 仅本地脚手架，不入库 |

**治理**：

- ID 永不复用、永不重排（ADR 编号与票 ID 一经分配，不作废重排）。
- 不重翻生效 ADR：推翻 → 新开 ADR 取代 + 需求方批准，不改写旧结论。
- 术语结晶即更新 GLOSSARY；规范决策落 `docs/adr/`。
- 旧两套 ADR（规范区 ADR-0001…0011、实现区 ADR-0001…0015）已于 2026-12-07 删除，追溯走 git 历史（基线 `4f8c632` 及之前）。
