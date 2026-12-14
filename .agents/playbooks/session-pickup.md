---
name: session-pickup
description: Resume an in-progress task cleanly in a fresh session by verifying live disk and git facts first.
when: Pick up work after context compaction, handoff from another agent, or resuming on an existing branch.
---

# 会话接续与现场复核流程（`session-pickup`）

本 Playbook 用于在新会话、上下文压缩后恢复或跨代理接力时，通过「先查盘面事实、再按需加载最小上下文」快速且可靠地继续任务。

按需原则（遵循先索引后读叶规则）：
- [P01 先读后动](../../docs/agents/execution-principles.md#p01-read-before-acting)
- [P21 交接先核实实时事实](../../docs/agents/execution-principles.md#p21-verify-handoff-facts)
- [P23 非破坏性 Git](../../docs/agents/execution-principles.md#p23-non-destructive-git)

相关规范：[工具映射表](../../docs/agents/engine-tool-map.md)。

---

## 1. 盘面事实优先核验（禁止轻信二手摘要）

在修改任何文件之前，先按顺序采集当前工作区的第一手事实：

1. **Git 状态与分支**：运行 `git status`、`git branch --show-current`、`git log -n 5 --oneline`，确认所处分支、是否有未提交改动、以及远端跟踪状态。
2. **实际差异核对**：若有未暂存或已暂存修改，分别运行 `git diff --stat` 与 `git diff --cached --stat`，并查看对应的关键差异片段（`git diff` 与 `git diff --cached`），分清哪些属于当前任务推进成果，哪些属于外部未预期变更（遇外部改动严禁静默覆盖或用重置命令清除）。
3. **对照交接声明**：如果存在来自 [pause-safely](./pause-safely.md) 的交接记录或工单评论，逐项核实其声称的文件是否存在、已提交 SHA 是否匹配、所述门禁是否能在本会话重新复现。

## 2. 最小按需上下文加载

1. 只定位并读取与「当前尚未完成步骤」直接相关的 1 份执行 Playbook 及其 `extends` 父链。
2. 打开 [原则短索引](../../docs/agents/execution-principles.md#1-短索引按需检索入口)，仅按锚点读取当前任务命中的 2–4 条原则叶正文，不整文件全量背诵。
3. 若上轮已有未决提问或阻塞前提，先确认阻塞是否已解除；未解除则不硬改，直接上报或保持停机。

## 3. 接续执行路由

1. 基线清晰且前置条件满足 → 按剩余阶段进入 [autonomous-run](./autonomous-run.md) 或对应单任务 Playbook（[bug-fix](./bug-fix.md) / [feature](./feature.md) / [refactoring](./refactoring.md)）；
2. PR/MR 已创建并需核查远端状态 → [babysit](./babysit.md)；
3. 发现新的阻塞或前置矛盾 → [pause-safely](./pause-safely.md)。
