# 第三方来源与许可声明（execution-playbooks）

本目录包含按 **方案 B（萃取式吸收）** 从两个 MIT 许可开源上游改写与精简的执行方法层模板资产，供 `/lazypack-setup` 按需装配到目标仓库中。所有随包资产均不含付费专有内容、私人业务源码、厂商模型硬编码面板或自动合并指令。

## 1. 上游来源 A：`cursor/plugins`（`pstack` 目录）

- **上游仓库**：`https://github.com/cursor/plugins`
- **参考路径**：`pstack` 插件目录
- **参考版本**：`0.15.49`（MIT License）
- **状态注记**：本仓离线制作配方时依据上游 `0.15.49` 结构与方法论萃取改写；未在此离线副本中锁定上游 commit SHA，后续上游演进应通过只读漂移核对并由维护者评估，不自动覆盖本仓受控副本。

## 2. 上游来源 B：`michael-denyer/pstack-claude`

- **上游仓库**：`https://github.com/michael-denyer/pstack-claude`
- **参考版本**：`0.9.160`（MIT License）
- **状态注记**：参考其跨宿主方法层拆解、24 条工程行为原则分类与子代理/验证技能设计，并按 `lazypack-discipline` 固定层与 `lazypack-unit/1` 契约进行中文工程化重构。

## 3. 本目录改写与舍弃边界

### 随包改写/衍生资产清单（目标仓落盘路径）

- `.agents/playbooks/NOTICE.md`（来源 `NOTICE.md`，本许可与溯源声明）
- `.agents/playbooks/investigation.md`
- `.agents/playbooks/bug-fix.md`
- `.agents/playbooks/feature.md`
- `.agents/playbooks/refactoring.md`
- `.agents/playbooks/multi-phase-plan.md`
- `.agents/playbooks/autonomous-run.md`
- `.agents/playbooks/session-pickup.md`
- `.agents/playbooks/pause-safely.md`
- `.agents/playbooks/babysit.md`（仅保留 `check` / `threads-only` 只读与线程跟进）
- `.agents/playbooks/opening-a-pr.md`（同时适配 GitHub PR 与企业 GitLab MR）
- `docs/agents/execution-principles.md`（24 条工程行为原则「短索引 + 按需叶」单文件）
- `docs/agents/subagent-contract.md`（改写自 `worker.md` 的子代理执行契约）
- `docs/agents/engine-tool-map.md`（多宿主/多引擎等价工具映射表）
- `.agents/skills/verify-app-template/SKILL.md`（项目本地验证技能生成器与维护流程）
- `.agents/skills/verify-app-template/features/README.md`（验证场景映射结构说明）
- `scripts/check_playbooks.mjs`（本仓原创，仅使用 Node 标准库的静态校验器）

### 明确舍弃项（不从上游引入）

1. 每写手独立 worktree（与固定层「少用 worktree」及同仓防写撞车冲突）。
2. 自动合入流与栈式自动合并（禁止代理自行执行合并或开启自动合并）。
3. 硬编码厂商模型路由面板（改为继承当前宿主默认配置，异构复审交由协调者或异构代理配置）。
4. 常驻会话启动注入钩子（保持常驻 `AGENTS.md` / `CLAUDE.md` +0 字节增量，改由显式点名按需读取）。
5. 取代规划者的「不规划」立场（Playbook 仅消费经规划者与前置技能确认的规格和票据）。
6. 单一 IDE 专属云端代理或循环命令（改为引用 `docs/agents/engine-tool-map.md` 中的宿主等价原语）。

## 4. MIT 许可正文

### 4.1 `cursor/plugins`（`pstack`）

```text
MIT License

Copyright (c) Cursor / cursor/plugins contributors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

### 4.2 `michael-denyer/pstack-claude`

```text
MIT License

Copyright (c) Michael Denyer and pstack-claude contributors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```
