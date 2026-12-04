---
name: refactoring
description: Restructure code safely in small behavior-preserving steps guarded by characterization tests.
when: Reorganize modules, extract shared helpers, or simplify complex paths without altering external contracts.
extends: investigation
---

# 行为守恒重构流程（`refactoring`）

本 Playbook 继承 [只读调查流程](./investigation.md)，用于在不改变既有对外行为和公开契约的前提下改善代码结构、消除重复或厘清模块边界。

按需原则（遵循先索引后读叶规则）：
- [P05 映射影响半径](../../docs/agents/execution-principles.md#p05-map-blast-radius)
- [P16 保护公开契约](../../docs/agents/execution-principles.md#p16-preserve-public-contracts)
- [P18 重构与行为分离](../../docs/agents/execution-principles.md#p18-separate-refactor-from-behavior)

---

## 1. 行为基线锁定

1. 先梳理全部调用方、导出符号、异常类型、退出码及既有测试对当前实现的依赖。
2. 在改动结构之前跑通现有测试与门禁，记为绿色基线；若关键分支缺少保护，先补充**特征测试（characterization tests）**锁定现有输出与边界错误，再开始结构移动。

## 2. 分步重构纪律

1. **严禁混合行为变更**：纯重构阶段不顺手改变业务语义、不修改外部返回值格式、不改写无关接口默认行为。若必须同步增加新特性或修 bug，拆成先重构后变更的两个清晰步骤（各走一次门禁检查点）。
2. **小步可回滚**：每次提取公共助手、拆分长函数或合并分支后，保持模块即可编译、可运行测试；不让仓库长时间处于半拆毁状态。
3. **只读清理同步**：更新受影响的内部导入路径与文档链接，保留原有无关注释与契约说明。

## 3. 收口核对

1. 确认所有既有公开入口行为与原有测试全部不经修改（或仅因合法内部路径调整且经核实后）继续通过。
2. 跑通完整本地门禁与 `git diff --check`，核实 diff 清晰反映结构简化而非混杂语义漂移，然后转入 [opening-a-pr](./opening-a-pr.md)。
