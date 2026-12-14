---
name: investigation
description: Read-only root-cause investigation and evidence gathering before changing code.
when: Diagnose an unfamiliar failure, trace control/data flow, or scope a change before editing.
---

# 只读调查与根因收敛（`investigation`）

本 Playbook 是调查类与实施类流程的基础步骤：在改写任何文件之前，先通过只读证据锁清问题现象、代码路径、契约约束与影响半径。

按需原则（先核对 [原则短索引](../../docs/agents/execution-principles.md#1-短索引按需检索入口)，再按锚点读取命中叶正文）：
- [P01 先读后动](../../docs/agents/execution-principles.md#p01-read-before-acting)
- [P02 以实证收口](../../docs/agents/execution-principles.md#p02-verify-with-evidence)
- [P05 映射影响半径](../../docs/agents/execution-principles.md#p05-map-blast-radius)
- [P07 尽早暴露歧义](../../docs/agents/execution-principles.md#p07-surface-ambiguity-early)

运行时与工具对齐见 [多引擎工具映射表](../../docs/agents/engine-tool-map.md)。

---

## 1. 输入与只读边界

- 明确待回答的具体问题、复现线索、目标分支/提交及仓库既有的只读索引（如可用时的项目代码图谱或静态检索工具）。
- **只读阶段不修改源码**，不为了"试试看"而随手改配置或破坏现场；若必须运行探测命令，优先使用无副作用的只读命令。

## 2. 执行步骤

1. **核实实时工作区状态**：确认当前分支、近期提交历史与未提交改动，区分已有脏现场与待查问题。
2. **定位权威定义与入口**：按项目入口（如 `AGENTS.md` / `CLAUDE.md`、`docs/ARTIFACTS.md`、`docs/agents/issue-tracker.md`）查找相关规格、契约与测试夹具，再读目标符号实现。
3. **追踪调用链与边界条件**：从入口向数据落盘/返回端追踪完整路径，重点核对错误分支、退出码、并发假设、平台差异（POSIX / Windows 换行与路径）及隐藏前提。
4. **验证或证伪假设**：设计最小只读探针或既有复现测试，把"推测原因"收敛为"直接观测到的代码行 + 输出证据"。
5. **映射影响半径与歧义**：列出所有下游调用方、契约测试与文档引用；若发现互斥规格或架构未决项，停下并写明选项交回决策，不凭猜测直接改代码。

## 3. 输出清单（Done Criteria）

- 根因或结构事实描述（精确到文件路径、符号名与实际观察输出）；
- 受影响模块与既有门禁/测试清单；
- 区分「已实证事实」与「尚未验证假设」；
- 明确的下一步路由：
  - 缺陷修复 → [bug-fix](./bug-fix.md)
  - 已定稿特性实施 → [feature](./feature.md)
  - 纯结构整理 → [refactoring](./refactoring.md)
  - 需要停机交接 → [pause-safely](./pause-safely.md)
