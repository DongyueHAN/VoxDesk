# Issue tracker · local markdown

本仓用**本地 markdown** 作 issue tracker（`gh` 未安装；solo 项目）。`to-spec` / `to-tickets` / `implement` / `code-review` 读写这里。

- **位置**：`.scratch/<feature-slug>/`（`spec.md` + `issues/<NN>-<slug>.md`）。`.scratch/` 已 gitignore——工作脚手架，不入库。
- **spec**：`.scratch/<feature>/spec.md`（`to-spec` 产出，模板见该 skill）。
- **ticket**：`.scratch/<feature>/issues/<NN>-<slug>.md`，从 `01` 按依赖序编号（blockers first）。每票含：`What to build` / `Blocked by` / `Status: ready-for-agent` / `Acceptance criteria`。
- **blocking edges**：文本 `Blocked by: <NN>`。**frontier** = blockers 全 done 的票；纯线性链则自上而下。
- **durable 决策**落 [docs/impl/DECISIONS.md](../impl/DECISIONS.md)（实现区 ADR）/ [docs/system/docs/adr/](../system/docs/adr/INDEX.md)（规范区 ADR），**不靠 `.scratch`**（脚手架可丢，决策可追溯）。
- **操作**：`to-spec` 写 spec → `to-tickets` 写 issues（quiz 用户批准）→ `implement` 逐票（每票 fresh window，`/clear` 间隔）→ `code-review` 对固定点 diff。
- 宽重构走 expand–contract（见 `to-tickets`）；不强行垂直切片。