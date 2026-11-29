<!-- lazypack:start block=artifacts-register src=DECISIONS.md@0.7.0 gen=cee4751c0d95793d input=80a947ace2b4e4dc fp=01fe66049cb00239 -->
# 产物登记册 (ARTIFACTS)

> 派生自 lazypack-discipline 固定层 DECISIONS.md@0.7.0（依据 lazypack-setup 内置快照编译，来源内容标识: 6f537b1ef390cbbfa9cea245fc615cb5f727fe2b；离线事实源查阅 lazypack-setup/references/DECISIONS.md）§4。
> 原则：一个东西只有一个家；能推导出来的不手写；有生命周期的写清何时死。

## 1. 产物状态词与流转规则

| 状态词 | 含义 | 流转约束 |
|---|---|---|
| `current` | 当前唯一的现行有效基准 | **在同一主题/用途的权威范围内全局唯一**（不同 feature 规格或多项有效 ADR 可各自主管对应主题的 current）。经明确确认存在替代关系的新产物标为 `current` 时，被替代旧产物方可标记为 `superseded` 并互指；未确认替代关系的不自动假定废弃 |
| `reference` | 外部素材、外部规范、参考设计 | 永久作为参照依据 |
| `exploration` | 探索方案、对比调研 | 仅供比对，不作为实现基准 |
| `superseded` | 已废弃或被取代的旧产物 | 状态变化本身不构成文件移动或删除授权；按材料类型、保留目的、有效引用及四步关卡（确认替代、核查引用、安全封存、登记更新）处理；setup 首期保持原位保留（preserve-existing），不执行自动 `git mv` 物理迁移；登记行同步更新互指新产物 |
| `pipeline` | 由源文件生成的派生品（图标、数据） | 登记源与生成器命令；严禁手工修改派生文件，重新运行 pipeline 生成 |
| `wip` | 正在编写或设计中的未决草案 | 完成后裁决为 `current` 或归档 |

> [!IMPORTANT]
> **未登记产物视为未决**：册上查不到的产物，先向维护者核实，严禁按文件名或创建日期猜测新旧！

## 2. 现存产物登记表

| 产物相对路径 | 类别 | 状态 | 来源/对应票/ADR | 说明 |
|---|---|---|---|---|
| `docs/agents/issue-tracker.md` | 任务跟踪 | `current` | setup-matt-pocock-skills（前置双检通过） | GitHub Issues（`jaredshuai/hr-certflow`）操作指引；外部前置依赖，自身无 lazypack 标记 |
| `CODING_STANDARDS.md` | 编码规范 | `current` | lazypack Phase 1a 试点 PR | 质量双轨制与审查者对抗性门禁；块外 §4 为本仓门禁槽位 |
| `RELEASE.md` | 发版规范 | `current` | lazypack Phase 1a 试点 PR | Conventional Commits 与 SemVer 发版纪律；平台段索引到 `docs/release-runbook.md` |
| `docs/agents/roles.md` | 角色映射 | `current` | lazypack Phase 1a 试点 PR | 六角色职责与防撞车边界；关票逐项验收表 |
<!-- lazypack:end block=artifacts-register -->

## 3. 项目自选材料与存量文档登记（非受管协作区）

> 本区由团队与 Agent 协同维护，位于受管托管区外部。遵循保留既有模式（preserve-existing），登记已存在各逻辑区域的实际原件、探索性想法池、访谈纪要归档或外部参考素材。八大逻辑区域（方向、需求与验收、设计与决策、规则与术语、工作与进度、现状与使用说明、验证与观察、来源材料）为逻辑导航，不强制预建八个物理目录。支持 path#anchor 细粒度定位；setup 重跑保持本区已有手工排版与字节不变：

| 产物相对路径 / 锚点 | 逻辑区域 | 状态 | 维护者 / 更新触发 | 来源 / 替代关系 / 依据说明 |
|---|---|---|---|---|
| `AGENTS.md` | 规则与术语 | `current` | 维护者 / 产品规则、验证命令或 MCP 路由变化时 | 常驻入口（`## Agent skills` 指向 issue-tracker）；文末为受管纪律指针块；硬边界与产品规则的事实源 |
| `README.md` | 现状与使用说明 | `current` | 维护者 / 本地启动、仓库布局或发布入口变化时 | 项目总览与本地检查命令；含历史 MVP 措辞（`AGENTS.md` 已声明为历史语境） |
| `GLOSSARY.md` | 规则与术语 | `current` | 规划者（`/domain-modeling`）/ 术语敲定或变更时 | 单上下文词汇表，前后端共用，只放词 |
| `DESIGN.md` | 规则与术语 | `current` | 前端维护者 / 视觉令牌或组件约定变化时 | 前端设计系统与页面指引 |
| `docs/agents/triage-labels.md` | 规则与术语 | `current` | 维护者 / 标签集合变化时 | 五个 triage 标签到本仓标签串的映射 |
| `docs/agents/domain.md` | 规则与术语 | `current` | 规划者 / 词汇表或 ADR 布局变化时 | 领域文档读取顺序；声明 `GLOSSARY.md` + `docs/adr/` 单上下文布局 |
| `docs/agents/mcp-cookbook.md` | 规则与术语 | `reference` | 维护者 / MCP 工具或版本变化时 | 4 MCP / 18 工具通用速查；`AGENTS.md` 已内联高频要点 |
| `docs/agents/section9-discussion-protocol.md` | 规则与术语 | `current` | 维护者 / 固定层讨论流程变化时（重跑 `/lazypack-setup` 更新） | §9 多 AI 讨论章程执行规程；`docs/agents/roles.md` 与 `AGENTS.md` 指向本文件 |
| `docs/engineering-baseline.md` | 规则与术语 | `current` | 维护者 / 运行时、依赖或 CI action 版本变化时 | Node.js 24 / TypeScript 6 / Python 3.12 / uv / ruff / ty / pytest 基线，须与 CI 和 Dockerfile 对齐 |
| `docs/architecture.md` | 设计与决策 | `current` | 规划者 / 架构边界或技术选型变化时 | 架构决策记录：组件边界、核心流程、状态机 |
| `docs/adr/0001-app-owned-oidc-with-authz-sdk.md` | 设计与决策 | `current` | 规划者 / 登录与授权方案变更时 | ADR-0001（accepted）：应用自持 OIDC 会话 + 授权 SDK，dev 可绕过登录；新增 ADR 逐个登记 |
| `docs/external-services.md` | 设计与决策 | `current` | 维护者 / OSS、Dify 或外部服务契约变化时 | 对象存储与 AI 工作流中心的运行时契约 |
| `docs/delivery-north-star.md` | 方向 | `current` | 维护者 / 产品完成标准变化时 | 最终完整产品契约；与 gap register 冲突时以本文件为准 |
| `docs/delivery-gap-register.md` | 工作与进度 | `current` | 执行者 / 每次交付后 | 对照 North Star 的差距清单与完成证据规则 |
| `docs/remediation-backlog.md` | 工作与进度 | `current` | 执行者 / 整改项状态变化时 | 架构整改清单，逐项 `Status:` 行含交付 commit；2026-11-29 读数：10 项中 9 项已完成、1 项待观察 |
| `docs/project-overview.md` | 现状与使用说明 | `current` | 维护者 / 系统结构变化时 | 项目全景图解（C4 / ER / 流程 / 部署）；§六、§七 为 2026-06 时点快照，现行进度以 gap register 与 CI 为准 |
| `docs/release-runbook.md` | 现状与使用说明 | `current` | 维护者 / 发布流程或环境变化时 | dev/release 晋升、冒烟、回滚与取证的操作手册；`RELEASE.md` 平台段指向本文件 |
| `docs/shared-k3s-onboarding.md` | 现状与使用说明 | `current` | 维护者 + infra / 平台接入变化时 | shared-k3s 接入交接单：项目侧与 infra 侧职责 |
| `docs/mutation-testing.md` | 验证与观察 | `current` | 维护者 / 变异范围、工具版本或夜跑流程变化时 | 夜跑变异测试手册；配套产物：`setup.cfg` `[mutmut]`、`pytest-mutation.ini`、`.mutation-baseline.json`、`scripts/` 下 mutation 脚本、`.github/workflows/nightly-mutation-py.yml` |
| `docs/setup/` | 验证与观察 | `current` | 维护者 / 夜跑调度方式变化时 | 变异测试夜跑的 systemd timer / service 与 crontab 模板 |
| `.githooks/pre-commit` | 验证与观察 | `current` | 维护者 / 门禁命令变化时 | 提交前门禁脚本（含受管块）；每个 clone 需本地 `git config core.hooksPath .githooks` 才生效 |
| `.agents/skills/verify-hr-certflow/` | 验证与观察 | `current` | 执行者与审查者 / 路由、测试或验证入口变化时 | 项目本地验证技能（Launch / Doctor / Drive / Evidence / Cleanup / Helpers）；仅使用合成数据 |
| `ai-workflows/README.md` | 规则与术语 | `current` | 维护者 / 工作流定义落盘规则变化时 | Dify 工作流定义的存放规则；目录下尚无工作流定义 |
| `backend/vendor/` | 来源材料 | `reference` | 维护者 / 上游 SDK 版本升级时 | `jxccs-access` 与 `authorization-client-python` 的 vendor 快照；来源 commit 见各目录 `VENDOR-SOURCE.txt`，不就地修改 |
