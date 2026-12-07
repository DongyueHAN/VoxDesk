# Domain docs · 单仓两区

本仓单仓两区（规范 `ADR-0011`）。domain 文档**不另建**，指向现有：

| 类别 | 位置 | 说明 |
| --- | --- | --- |
| GLOSSARY | [docs/impl/GLOSSARY.md](../impl/GLOSSARY.md) | 模型 / 运行时 / 缩写 / 架构迭代术语 |
| 规范区 ADR | [docs/system/docs/adr/](../system/docs/adr/INDEX.md) | 统一索引 `INDEX.md`；`ADR-0001…0011` |
| 实现区 ADR | [docs/impl/DECISIONS.md](../impl/DECISIONS.md) | `ADR-0001…0014`（独立编号） |
| 规范（需求/架构/选型） | `docs/system/docs/` | 只写规范，不抄事实 |
| 事实（实测/接口/模块） | `docs/impl/` | 只写事实，不抄规范 |

**消歧**：两套 ADR 编号独立，引用写"区 + 编号"（规范 `ADR-0005` / 实现 `ADR-0005`），不写裸 `ADR-0005`。ID 永不复用、永不重排。

**消费规则**：设计/重构前读 GLOSSARY + 相关 ADR；**不重翻生效 ADR**（推翻 → 新开 ADR 取代 + 需求方批准）；术语结晶即更新 GLOSSARY（事实区），规范决策落规范区 ADR。
