---
name: autonomous-run
description: Advance an authorized multi-stage delivery to completion or an explicit boundary block without unnecessary stops.
when: Execute an approved, well-scoped task end-to-end across phases while respecting stop boundaries and explicit invocation rules.
extends: multi-phase-plan
---

# 已授权连续自主推进流程（`autonomous-run`）

本 Playbook 继承 [多阶段串行实施流程](./multi-phase-plan.md)，用于在已经确认的目标、验收范围和权限边界内持续推进任务，直到完成交付或遇到真实阻塞（对应「选对下一步 / 把上下文交过去 / 用完继续」的受控接续闭环）。

按需原则（遵循先索引后读叶规则）：
- [P02 以实证收口](../../docs/agents/execution-principles.md#p02-verify-with-evidence)
- [P10 遇越界立即停机](../../docs/agents/execution-principles.md#p10-stop-on-boundary-breach)
- [P11 诚实报告失败与未验证](../../docs/agents/execution-principles.md#p11-honest-failure-reporting)
- [P20 严禁自主合并](../../docs/agents/execution-principles.md#p20-no-auto-merge)

---

## 1. 授权前置与硬禁令

开始连续推进前必须确认以下四项红线：

1. **已获得明确派工与验收边界**：目标、分支、允许写范围与门禁命令已清楚；未授权目标直接拒绝推进。
2. **尊重显式调用标志**：遇到带 `disable-model-invocation: true` 的项目本地技能（如 [verify-app-template](../skills/verify-app-template/SKILL.md)），绝不绕过调用限制静默代跑未授权流程。
3. **严禁自动合并与自开 worktree**：不执行 PR/MR 合并或开启自动合并开关；不新建 `worktree-per-writer`；不修改用户全局 Skill 目录。
4. **继承宿主运行时原语**：如需周期唤醒或后台协同，参照 [工具映射表](../../docs/agents/engine-tool-map.md) 使用当前宿主原语，不写死单一 IDE 的私有命令或厂商模型面板。

## 2. 闭环推进循环

1. **选下一步**：按父级 [multi-phase-plan](./multi-phase-plan.md) 的阶段顺序检查下一未完成阶段与前置检查点。
2. **聚焦执行**：按任务性质选择对应叶子流程：
   - 根因未明 → [investigation](./investigation.md)
   - 缺陷修复 → [bug-fix](./bug-fix.md)
   - 已确认特性 → [feature](./feature.md)
   - 结构整理 → [refactoring](./refactoring.md)
3. **阶段门禁自检**：每个阶段完成后运行对应局部测试与静态检查；同一步骤连续两次失败且无新线索时，停止试探并重评估或停机上报。
4. **接续判断**：
   - 未到边界且当前阶段通过 → 直接衔接下一阶段；
   - 命中越界外部动作（删除、凭据、架构分歧、发布、权限缺失）或上下文接近容量上限 → 立即切换 [pause-safely](./pause-safely.md) 写出可核验交接清单；
   - 全部阶段通过全量本地门禁 → 转入 [opening-a-pr](./opening-a-pr.md) 提交并创建 PR/MR，并在提审后停止（如需只读巡检再走 [babysit](./babysit.md)）。
