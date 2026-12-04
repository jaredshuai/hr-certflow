---
name: multi-phase-plan
description: Execute multi-stage approved work serially with explicit phase checkpoints and bounded subagent tasks.
when: Coordinate work that spans multiple sequential stages, layers, or subsystems under a single approved plan.
---

# 多阶段串行实施流程（`multi-phase-plan`）

本 Playbook 指导多阶段任务的分解推进与阶段检查点控制，默认**同仓串行写盘**（不引入每写手独立 worktree，避免与固定层防撞车规则冲突）。

按需原则（遵循先索引后读叶规则）：
- [P04 消费已确认规格](../../docs/agents/execution-principles.md#p04-consume-approved-spec)
- [P09 显式阶段检查点](../../docs/agents/execution-principles.md#p09-explicit-phase-checkpoints)
- [P19 按完整基线委派](../../docs/agents/execution-principles.md#p19-delegate-with-complete-bar)
- [P22 保持交接现场整洁](../../docs/agents/execution-principles.md#p22-clean-handoff-state)

相关契约：[子代理执行契约](../../docs/agents/subagent-contract.md)、[工具映射表](../../docs/agents/engine-tool-map.md)。

---

## 1. 阶段切分原则

1. 每个阶段必须对应一个**独立可核验的增量里程碑**（如：只读盘点 → 核心资产/模块 → 接线与静态校验 → 回归测试与清单刷新），阶段之间依赖顺序明确。
2. 严禁为并行写入而为每个写手单独拉出多个写入 worktree；只读调查或只读独立复审可以并发，实际代码/配置修改按串行写入阶段推进。
3. 若计划本身尚未确定或执行中发现计划假设不成立，立即停止并交回规划者重规划，不临场偏离既定边界。

## 2. 阶段推进与检查点（Checkpoint）

在每个阶段结束时执行检查点核验，**当前阶段未绿不得进入下一阶段**：

1. 核对本阶段计划产出路径是否齐全且符合命名与格式规范；
2. 运行本阶段对应的最小闭环校验（单元测试、静态检查或契约校验）；
3. 核对无未预期的跨界修改（如 L0 固定层、全局配置或非授权目录）。

## 3. 子代理派发规则（若需委托）

1. 仅当任务存在明确、自洽的只读调研或有界子切片时才委派子代理，且严格遵守 [子代理执行契约](../../docs/agents/subagent-contract.md)。
2. 派工提示词必须一次性给出完整范围、硬边界、验收命令与停机条件（kickoff bar 即全部 bar）。
3. 回收子代理产物后，主代理/协调者仍须亲自复核关键文件与门禁命令输出，不凭转述直接声称已验证。

## 4. 续跑与收口路由

- 在已获明确授权下无停顿连续推进全部阶段 → [autonomous-run](./autonomous-run.md)
- 遇到外部阻塞或上下文临界需要安全中断 → [pause-safely](./pause-safely.md)
- 新会话恢复尚未完成的多阶段任务 → [session-pickup](./session-pickup.md)
