# AGENTS.md · VoxDesk

本文件只存硬规定与指针，不重复别处的流程或标准。

## 规定 1：不读本地其他仓库

- 只从本仓库 `D:\VoxDesk` 内取上下文：文件、日志、测试输出。
- 不得读取本地其他目录或仓库的文档与代码来补上下文，包括同级项目、示例仓、旧版本仓。
- 唯一例外：用户在本次会话里显式引用（`@路径`）的文件，只读被引用的那一个；不顺着它的目录继续翻。
- 需要仓库外的知识时，用公开网络检索，不问本地其他仓。

## 文档取舍原则

- 文档只存决策与规范，不复制代码现状——**现状以代码为唯一事实依据**。
- 低价值文档（含中等偏下有用）直接删除，靠 git 历史追溯。
- 只并入现有文件，不新建事实区。

## 文档地图

见 `README.md` 的「文档地图（阅读顺序）」节：GLOSSARY → `docs/adr/` → `docs/spec/` → `docs/design/` → `docs/tickets.md` → 两条 CHANGELOG。

## 指针

- **术语**：根 `GLOSSARY.md` 是唯一术语表；消费规则见 `docs/agents/domain.md`。
- **ADR**：`docs/adr/` 是唯一活线（0001、0002，续号 0003）；ID 永不复用；推翻生效 ADR → 新开 ADR 取代，不改写旧结论。
- **票板**：`docs/tickets.md`；`.scratch/` 仅本地脚手架（gitignored），见 `docs/agents/issue-tracker.md`。
- **规范改动**：改正文 → `docs/CHANGELOG.md` 顶部追加条目 → 显式 `git add` → 提交；MINOR 及以上打 annotated tag。
- **提交格式**（规范线）：`<type>(<scope>): 中文摘要 [vX.Y.Z] @ ISO8601`（Asia/Shanghai）；一次 commit 只做一件事；禁止 `git add -A` / `git add .`。
- **两条版本线不合并**：根 `CHANGELOG.md` 记代码（w0.x）；`docs/CHANGELOG.md` 记规范（vX.Y.Z）；历史条目永不改写。
