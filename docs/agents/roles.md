<!-- lazypack:start block=agent-roles src=DECISIONS.md@0.7.0 gen=cee4751c0d95793d input=138ed50eca62cedc fp=e0f6a31aa8062cef -->
# 角色与 Skill 映射表 (docs/agents/roles.md)

> 派生自 lazypack-discipline 固定层 DECISIONS.md@0.7.0（依据 lazypack-setup 内置快照编译，来源内容标识: 6f537b1ef390cbbfa9cea245fc615cb5f727fe2b；离线事实源查阅 lazypack-setup/references/DECISIONS.md）§3。
> 角色是跨项目不变的固定层；角色到具体 Skill 的映射是可换的适配层。换 Skill 只改本表。

## 1. 角色职责与防撞车边界

防撞车边界法则：同一时刻两个角色不得写入同一类文件。

| 角色 | 输入 | 输出 | 允许写（防撞车边界） |
|---|---|---|---|
| **规划者** (Planner) | 用户意图 + 调查者报告 | 规格、票据、ADR / CONTEXT 更新 | 文档、Issue；**严禁碰业务代码** |
| **调查者** (Investigator) | 规划者提出的具体问题 | 事实简报（附出处引用） | **只读**；严禁写入任何文件 |
| **执行者** (Implementer) | 单张已明确的实现票 | 代码提交（含 diff 涉及的文档行） | 代码、测试、与本 diff 直接相关的文档行 |
| **审查者** (Reviewer) | 代码 diff + 票据 + 编码标准 | 审查报告（通过 / 退回修改清单） | **只写审查意见**；严禁擅改代码 |
| **书记员** (Scribe) | 阶段性提交历史 + 全部文档 | 文档修补提交 | `docs/`、`CONTEXT.md`、`CHANGELOG.md`；**不碰代码** |
| **清道夫** (Sweeper) | 已关闭票据、已合并分支、登记册 | 清理无效临时目录、归档旧产物 | **只删和移动**已过时产物，不新增功能 |

书记员维护 `CHANGELOG.md` 时使用随包派发的 `scripts/changelog.mjs`：`release --version <x.y.z>` 在发版时把提交历史编译为新版本区段，`check` 校验结构；条目来自提交，不手写。

## 2. 角色到 Skill 映射

> 状态说明规则：依据只读探测到的实际证据填写，严格区分四种正交维度：技能已安装证据、实际可调用证据、门禁接线状态与图谱建立状态，不彼此替代。种子模板中未经当前环境核验的技能状态默认标记为 [未验证]，严禁在未获实测调用证据前断言工具可用或全部就绪。

| 角色 | 当前分配的 Skill / 工具 | 状态说明（2026-11-29 装配会话实测，其它宿主环境未核验） |
|---|---|---|
| **规划者** | `grill-with-docs` → `to-spec` → `to-tickets` | 技能目录存在于本机 `~/.agents/skills`，但装配会话的技能清单未加载，未实测调用 [未验证] |
| **调查者** | `/understand-codebase`、`/research` | 两个 skill 已在装配会话技能清单中（已安装）；其依赖的 codegraph / codebase-memory / fast-context MCP 未在该会话加载，本 checkout 无 `.codegraph/` 索引目录，未实测调用 [部分依赖未验证/图谱未建] |
| **执行者** | `implement`（内部配合 `tdd`）；交付前跑项目本地 `verify-hr-certflow`；按需读取匹配的 `.agents/playbooks/<name>.md` 及其 `extends` 父链，并按 `docs/agents/execution-principles.md` 锚点加载原则叶 | `implement` 未加载、`tdd` 已安装，二者均未实测调用 [未验证]；`verify-hr-certflow` 的 Doctor 与 Drive 在引入它的 PR 中实跑通过 [已就绪]；Playbook 资产已装配，静态校验与本票按需验证均已实跑通过 |
| **审查者** | `code-review` | `code-review` 已安装，未实测调用；门禁复跑依赖本地 hook 是否启用 [未验证] |
| **书记员** | `retro` 文档部分 | `retro` 未在装配会话加载（本机仅 zcode 技能目录有定义），按条文人工执行 [人工执行] |
| **清道夫** | 暂无专用 skill，依据 DECISIONS §4.1 执行 | 暂无专用 skill，规则/人工执行 (发版前事件驱动调用) [人工执行] |

## 4. 项目层实施票收尾指引

> 本指引规范执行者交付实施票与审查者核验时的收尾格式。沿用项目既有任务跟踪系统（如 Issue 评论或交付摘要），不另建台账，已有摘要直接补齐。发布、关票与提交依既有授权执行，本指引不授予额外权限。

### 4.1 收尾记录格式

- **对应变更**：已提交写提交哈希或引用；未提交注明 `未提交` 并给出本地 diff 或交付产物位置（严禁为填格式擅自提交）。
- **逐项验收表**（按原票验收条目逐项对应，占位符按实填写）：

| 验收项 | 状态 | 验证范围与证据位置 | 未验证/不适用原因、下一动作与责任人 |
|---|---|---|---|
| `<条目 1>` | `已验证通过` \| `已验证失败` \| `未验证` \| `不适用` | `<说明范围：自动化/假对象或真机/人工实测；附日志、断言或路径>` | `<未通过/未验证注明原因、后续动作与责任人（未指定写待指派）；通过留空>` |

### 4.2 验收与纪律契约

1. **证据范围**：说明验证范围，区分自动化/假对象测试与真实环境/人工实测。门禁通过不替代业务验收，票据处于 CLOSED 亦不替代验收证据；仅针对票据适用项核验，不强求无关环境测试。
2. **诚实待验**：必需项失败或未验证时结论标明待验收，严禁宣称全部完成。需求调整须引用户明确裁定，严禁自行转为不适用；未指定责任人写“待指派”，不虚构承诺。
3. **父子票结构**：父规格收尾增加子票结果、跨模块验收与遗留事项汇总。子票关闭不自动关停父票，亦不自动重开旧票。
<!-- lazypack:end block=agent-roles -->

## 项目层附注（非受管区）

- **本仓的提交流程**：功能分支 + PR + GitHub Actions CI（`.github/workflows/ci.yml`），由维护者合并；`main` 未设分支保护，合并前在 PR 检查页确认 CI 全绿。工单位置与操作见 `docs/agents/issue-tracker.md`。
- **门禁接线状态**：`.githooks/pre-commit` 已随仓库交付，是否生效取决于每个 clone 的本地配置 `git config core.hooksPath .githooks`（该配置不提交）。槽位、耗时与未接入项见 `CODING_STANDARDS.md` §4。
- **词汇表的家**：本仓用 `GLOSSARY.md`（见 `docs/agents/domain.md`），对应固定层条文里的 `CONTEXT.md`。
- **变更记录工具**：块内提到的 `scripts/changelog.mjs` 与 `CHANGELOG.md` 在本仓尚未播种；播种前不手写变更记录（见 `RELEASE.md` §2.4）。
- **访谈材料留存（§3）**：留存策略尚未经维护者裁定（pending：未配置、零写入），故本文件暂不渲染 §3，编号自 §2 直接跳到 §4；裁定后重跑 `/lazypack-setup` 补入。
- **多 AI 讨论章程**：改固定层条文须走 §9，执行规程见 [section9-discussion-protocol.md](section9-discussion-protocol.md)；条文以 `lazypack-discipline` 仓库 `docs/DECISIONS.md` 为准。
- **章程文件在本仓的适用边界**：`section9-discussion-protocol.md` 是 lazypack-setup 模板的原样副本；其中「直接推送 `main`」与「主持人清理遗留文件」两类步骤在本仓不适用——提交一律走功能分支 + PR 由维护者合并，工作区文件只列清单交维护者确认，不直接删除。
