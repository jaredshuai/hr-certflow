---
name: pause-safely
description: Stop cleanly at a boundary or blocker and leave a verifiable, honest handoff state without destructive cleanup.
when: Pause work due to a boundary breach, blocker, unresolved ambiguity, or session budget limit.
---

# 安全停机与可核验交接流程（`pause-safely`）

当任务遇到权限/授权边界、阻塞缺陷、架构歧义或上下文预算上限时，使用本 Playbook 安全冻结现场并生成让下一位会话或人类维护者可以直接复核接力的交接说明。

按需原则（遵循先索引后读叶规则）：
- [P10 遇越界立即停机](../../docs/agents/execution-principles.md#p10-stop-on-boundary-breach)
- [P11 诚实报告失败与未验证](../../docs/agents/execution-principles.md#p11-honest-failure-reporting)
- [P22 保持交接现场整洁](../../docs/agents/execution-principles.md#p22-clean-handoff-state)
- [P23 非破坏性 Git](../../docs/agents/execution-principles.md#p23-non-destructive-git)

---

## 1. 停机前现场清理与保护

1. **严禁破坏性 Git 操作**：不使用强制丢弃未提交改动的命令清理工作区；若本轮写了明显半成品调试桩且确实不应保留，仅精确撤销自己刚写入的无关调试语句并再次检查 `git status`。
2. **清理临时草稿**：删除自己在本轮创建的无用调试输出；如保留中间状态，写明精确路径与用途（符合项目工作区策略，不把本机仓外绝对路径当作长期索引写进仓库文档）。
3. **仅运行安全只读检查**：触及 [P10 边界](../../docs/agents/execution-principles.md#p10-stop-on-boundary-breach) 停机后，只运行只读 Git 状态检查（`git status`、`git diff --stat`、`git diff --cached --stat`）以及当前任务中**明确已获授权的只读静态检查**；**严禁**执行可能写文件、联网或访问凭据的任意测试命令，其余未运行的测试一律如实标为「未验证」（如已有只读检查失败，直接记录真实失败，不为了凑绿改弱断言）。

## 2. 必须交付的五项交接事实

停机报告或协调者升级消息中须包含以下五项可核对事实：

1. **当前 ref 与工作区现状**：当前分支名或 ref 状态（若未处于具名分支上，明确标注 `detached HEAD`）、最近提交 SHA、已改/新增文件路径清单（用仓内相对路径，不复制整文件正文）。
2. **已亲自验证的命令与真实结果**：逐条列出最后一次改动后实际运行过的命令、退出码与关键计数；明确标出失败命令。
3. **精确阻塞点 / 停机原因**：卡在哪一条边界、缺失哪一项前提或出现哪两组相互冲突的权威表述，附上具体文件与行号或错误输出摘要。
4. **未验证与未完成清单**：明确列出尚未修改或尚未运行测试的部分，严禁把跳过项或历史结果写成已完成。
5. **推荐恢复动作**：下一轮接力者应如何决策或从 [session-pickup](./session-pickup.md) 哪一步继续。
