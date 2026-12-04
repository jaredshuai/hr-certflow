# 多宿主 / 多引擎工具映射表（Engine Tool Map）

本文件用于把 [`.agents/playbooks/`](../../.agents/playbooks/investigation.md) 中平台中立的执行意图映射到不同 AI 编码宿主与编排运行时，确保同一套项目层方法资产在多引擎间一致工作。

**核心边界**：
- 所有资产仅落盘在**目标项目仓库内**（`.agents/`、`docs/agents/`、`scripts/`），**零改动任何用户级全局 Skill 目录**。
- 本映射表只描述按运行时对齐的工具与目录约定，**不硬编码特定厂商模型面板**，亦**不注册常驻 SessionStart Hook**。

---

## 1. 宿主等价能力映射

| 执行意图 | Claude Code | Cursor | Codex / OpenAI CLI | Antigravity / Orca 多代理 |
|---|---|---|---|---|
| 读取文件与局部行段 | `Read` | `Read` | `read_file` / shell 只读查看 | `read_file`（指定 `StartLine` / `EndLine`） |
| 代码与文本检索 | `Grep` / `Glob` | `Grep` / `Glob` | `rg` / `grep` | `run_command` (`rg`) / 仓库既有图谱 MCP |
| 精确文本编辑与新建 | `Edit` / `Write` | `StrReplace` / `Write` | `apply_patch` | `edit_file` / `write_file` |
| 运行本地门禁与脚本 | `Bash` | `Shell` | `shell` | `run_command` |
| 派生有界子任务 | `Agent` / `Task` | 子代理派发工具 | 子代理 / 协调派工原语 | `invoke_subagent` 或 `orca orchestration worker-start` |
| 子代理禁止的人工弹窗 | `AskUserQuestion`（子代理禁用） | 人工交互确认框（子代理禁用） | 人工确认提示（子代理禁用） | `ask_question`（子代理禁用） |
| 子代理上报阻塞与交接 | 返回结构化结果给主会话 | 回传父代理结构化报告 | 返回协调者最终汇总 | `orca orchestration ask` / `send --type escalation` / `worker_done` |
| 定时/唤醒自动化原语 | 宿主定时或外部 CI 触发 | 宿主内置后台任务/触发器 | 外部 CI / 编排任务调度 | `schedule` 工具或协调者唤醒机制 |
| 独立/异构代码评审 | 继承宿主默认评审或外部 PR Bot | 宿主默认独立会话或 PR Bot | 独立 `code-review` 会话或 PR Bot | 独立 `self` 会话 / 仓库既有 PR 审查工作流 |

> **模型选择原则**：不从上游照搬写死的厂商模型名称或评分面板。执行与评审代理默认**继承当前宿主/协调者配置的模型**；需要独立视角时，通过独立只读会话或异构评审工作流完成，而非在 Playbook 中硬编码具体模型 ID。

---

## 2. 项目级目录与激活规约

| 资产类别 | 项目内标准路径 | 激活方式与边界 |
|---|---|---|
| 执行 Playbook | `.agents/playbooks/*.md` | **显式按需点名激活**（按任务类型仅读取匹配的一份 Playbook 及其 `extends` 父链，无常驻上下文注入） |
| 原则单文件 | `docs/agents/execution-principles.md` | 先读顶部短索引，再按锚点读取命中叶正文；仅允许引用已读取的条目（见 [原则文件](./execution-principles.md#1-短索引按需检索入口)） |
| 子代理契约 | `docs/agents/subagent-contract.md` | 协调者派工与子代理开工必读，见 [子代理契约](./subagent-contract.md) |
| 项目验证技能模板 | `.agents/skills/verify-app-template/SKILL.md` | 带 `disable-model-invocation: true`，**尊重禁止隐式自动触发**，供维护者或执行者按需生成 `.agents/skills/verify-<app>/` |
| Playbook 静态检查器 | `scripts/check_playbooks.mjs` | 仅用 Node 标准库，只读静态检查，支持 CI、本地手动运行与 `setup_helper.mjs verify` 调用 |

---

## 3. 代码托管平台 CLI 适配（PR / MR）

| 操作 | GitHub（`github.com`） | 企业 GitLab / 自建 GitLab |
|---|---|---|
| 判定方式 | `git remote get-url --push --all origin` 指向 GitHub 主机 | `git remote get-url --push --all origin` 指向 GitLab 主机 |
| 创建评审请求 | `gh pr create` | `glab mr create` 或 `git push -o merge_request.create -o merge_request.title=... -o merge_request.description=...` |
| 查看状态与 CI（只读） | `gh pr view` / `gh pr checks` | `glab mr view` / `glab ci status` |
| 读取与回复评审线程 | `gh api` / `gh pr comment` | `glab mr note` / GitLab API |
| 合并与自动合并策略 | **严禁执行**（须维护者/协调者显式授权或锁 SHA） | **严禁执行**（须维护者/协调者显式授权或锁 SHA） |

参见：[提交与开 PR/MR Playbook](../../.agents/playbooks/opening-a-pr.md)、[只读巡检与线程跟进 Playbook](../../.agents/playbooks/babysit.md)。
