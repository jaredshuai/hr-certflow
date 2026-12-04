---
name: babysit
description: Monitor an open PR/MR in check (read-only) or threads-only (verify and reply/fix review threads) mode without ever merging.
when: Inspect CI checks, conflict status, or review threads on an existing PR/MR and address verified review feedback.
---

# PR / MR 巡检与评审线程跟进（`babysit`）

本 Playbook 严格限定为 **`check`（只读状态巡检）** 与 **`threads-only`（验证并修复/回复评审线程）** 两种模式，同时支持 GitHub PR 与企业 GitLab MR。

> **刚性红线（严禁自动合并）**：
> - **绝对禁止**由代理执行合并请求动作或开启平台的自动合并功能。
> - PR / MR 的合入只能由人类维护者或显式锁定的协调者授权操作；本流程在检查通过、评审线程收口后即汇报状态并停止。

按需原则（遵循先索引后读叶规则）：
- [P11 诚实报告状态](../../docs/agents/execution-principles.md#p11-honest-failure-reporting)
- [P12 逐条验证审查意见](../../docs/agents/execution-principles.md#p12-verify-review-claims)
- [P20 严禁自主合并](../../docs/agents/execution-principles.md#p20-no-auto-merge)
- [P24 平台中立交付](../../docs/agents/execution-principles.md#p24-platform-neutral-delivery)

托管平台 CLI 对齐见 [工具映射表](../../docs/agents/engine-tool-map.md#3-代码托管平台-cli-适配pr--mr)。

---

## 模式一：`check`（纯只读巡检，默认）

只收集并核对事实，**不对仓库或远端线程做任何写操作**：

1. 通过 `git remote get-url origin` 识别托管平台（GitHub 或 GitLab）。
2. 只读查询目标 PR/MR 的基础信息：当前 HEAD SHA、是否与目标基线冲突（mergeable 状态）、远端 CI 各作业状态（通过 / 失败 / 运行中 / 跳过）以及未解决的评审线程列表。
3. 如发现 CI 失败，拉取失败作业日志摘要，定位真实失败测试或校验命令。
4. 输出结构化巡检报告（平台、PR/MR 编号、HEAD SHA、CI 逐项状态、冲突状态、未关闭评审数量），随后结束，不触发合入或自动合入。

## 模式二：`threads-only`（逐条核验并跟进评审线程）

在已获授权修改当前分支以回应评审意见时使用：

1. **提取与核对每条未解决评审**：逐条读取评论对应的文件、行号与源码真实实现，按以下三类客观分类：
   - **真实缺陷/契约缺口**：确有依据，按 [bug-fix](./bug-fix.md) 做最小修复并补充回归断言；
   - **与规格/产品边界冲突或误报**：保留源码与契约依据（如 L0 固定层或产品愿景限制），向评审线程给出有据回复，不盲从改坏既有约束；
   - **需维护者决策的扩展需求**：转交维护者裁决，不擅自扩权落地。
2. **修复后全量重跑门禁**：所有采纳修改落盘后，在本地重跑适用门禁与静态检查，确保全绿后再推送新提交（禁止强推覆盖他人评审历史，除非协调者明确要求）。
3. **诚实回复线程**：仅在本地重跑确认通过后回复对应评审线程，附实际修复提交短 SHA 与已实跑验证命令；不得提前回复"已修复"。
4. **守住红线**：全部线程收口且 CI 转绿后，交由人类维护者决定何时合入；若在跟进中遇到权限不足或架构分歧，转入 [pause-safely](./pause-safely.md)。
