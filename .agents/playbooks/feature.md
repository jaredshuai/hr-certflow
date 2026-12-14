---
name: feature
description: Implement an approved specification and ticket slice within single-iteration bounds and verify end-to-end.
when: Deliver a new capability or enhancement backed by an approved issue, specification, or recipe contract.
extends: investigation
---

# 特性实施执行流程（`feature`）

本 Playbook 继承 [只读调查流程](./investigation.md)，用于消费**已确认**的工单、规格或配方契约，在单迭代门禁边界内完成设计落地、测试覆盖与真实表面验证。

> **职责边界**：本流程**不替代**项目固定层中的规划者职责与上游前置规划技能（`grill-with-docs → to-spec → to-tickets`）。如发现产品目标未定稿、关键验收标准缺失或存在架构分歧，立即停止实施并交回规划者澄清。

按需原则（遵循先索引后读叶规则）：
- [P04 消费已确认规格](../../docs/agents/execution-principles.md#p04-consume-approved-spec)
- [P06 复用既有接缝](../../docs/agents/execution-principles.md#p06-reuse-existing-seams)
- [P08 保持范围有界](../../docs/agents/execution-principles.md#p08-keep-scope-bounded)
- [P16 保护公开契约](../../docs/agents/execution-principles.md#p16-preserve-public-contracts)

---

## 1. 规格核对与单迭代边界检查

1. 核对来源票据/规格中的**目标产物、硬边界、兼容性要求与验收判据**。
2. 在动手编码前指明本轮 diff 收口时的门禁对应项（可测层的行为断言，或迭代层的构建与类型断言）；若无法对应到明确可测/可类型检查边界，退回拆小后再做。
3. 若任务横跨多个相对独立的大阶段，先切至 [multi-phase-plan](./multi-phase-plan.md) 划分阶段检查点。

## 2. 接缝优先设计与实现

1. 通过父级 [investigation](./investigation.md) 摸清仓库既有助手、模板、校验器与测试夹具，优先复用既有管线与工具模式，绝不重复造第二套平行机制。
2. 对可测逻辑（解析、校验、状态机、变换）优先采用测试先行的增量循环：先补正向与预期失败断言，再写实现直到通过。
3. 保持公开接口、已有默认参数及向后兼容路径稳定；为新增分支与错误态提供清晰可机检的诊断信息。

## 3. 验证与真实表面核验

1. 运行本特性新增测试（含正常用例与预期失败用例）及仓库全量本地门禁。
2. 若目标仓库已配置 `.agents/skills/verify-<app>/SKILL.md`，或本次引入可运行入口且已获授权，按 [verify-app-template](../skills/verify-app-template/SKILL.md) 执行真实运行表面验证（严禁削弱验证旅程；未在真实运行表面执行过只标为草稿/未验证）。
3. 同步与本次 diff 直接相关的文档、清单或登记行，随后进入 [opening-a-pr](./opening-a-pr.md)。
