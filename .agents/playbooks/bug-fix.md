---
name: bug-fix
description: Reproduce a defect with a failing test or check, apply the minimal root-cause fix, and verify cleanly.
when: Fix a confirmed bug, regression, failing gate, or edge-case defect with reproducible evidence.
extends: investigation
---

# 缺陷修复执行流程（`bug-fix`）

本 Playbook 继承 [只读调查流程](./investigation.md)，适用于已确认缺陷或回归问题的定位、回归锁死、最小修复与门禁收口。

按需原则（遵循先索引后读叶规则）：
- [P13 不确定即拒放](../../docs/agents/execution-principles.md#p13-fail-closed-on-uncertainty)
- [P14 修复前先复现](../../docs/agents/execution-principles.md#p14-reproduce-before-fixing)
- [P15 保持最小 Diff](../../docs/agents/execution-principles.md#p15-minimal-diff-discipline)
- [P17 严禁削弱验证](../../docs/agents/execution-principles.md#p17-no-weakening-verification)

---

## 1. 复现与回归锁死（Red）

1. 完成父级 [investigation](./investigation.md) 的只读定位，明确为何现状会失败、正确行为的契约依据在哪里。
2. 优先在仓库既有测试框架或静态校验器中编写**最小失败回归用例**（或预期失败夹具用例），直接运行并确认其因为**该缺陷本身**而失败（而非因为测试拼写或环境问题失败）。
3. 若缺陷属于外部运行时故障且本机无法模拟，先确认已有等价失败信号记录；无法复现时禁止盲目猜改，转入 [pause-safely](./pause-safely.md) 说明缺失前提。

## 2. 最小根因修复（Green）

1. 修复**根本原因**而非仅遮盖表面症状（不靠吞异常、加宽容兜底分支或跳过校验来"变绿"）。
2. 控制 Diff 范围严格限定在与根因直接相关的模块与配套文档行，不做无关重构或顺手格式化。
3. 如涉及状态机、路径安全或输入解析，确保不确定分支保持 fail-closed，同步检查边界输入（空值、越界路径、CRLF/LF、多平台差异）。

## 3. 验证与交付准备

1. **最后一次编辑完成后**，依次运行回归用例、项目全套本地门禁（format / lint / type / test / 静态契约检查）以及适用的真实运行表面验证（见 [验证技能模板](../skills/verify-app-template/SKILL.md)）。
2. 检查受影响的契约、文档或登记册是否需要同步，保留现有无关注释。
3. 核对 `git diff` 与 `git status` 无临时调试残留，然后进入 [opening-a-pr](./opening-a-pr.md) 或按协调者要求交付。
