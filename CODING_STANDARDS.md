<!-- lazypack:start block=coding-standards src=DECISIONS.md@0.7.0 gen=cee4751c0d95793d input=138ed50eca62cedc fp=538b79263891824f -->
# 编码标准与质量门禁 (CODING_STANDARDS)

> 派生自 lazypack-discipline 固定层 DECISIONS.md@0.7.0（依据 lazypack-setup 内置快照编译，来源内容标识: 6f537b1ef390cbbfa9cea245fc615cb5f727fe2b；离线事实源查阅 lazypack-setup/references/DECISIONS.md）§6。

## 1. 原则与职责

1. **工具能查的，不写进散文**：格式化、语法校验、类型检查由工具执行，本标准不重复复述已被 linter/formatter 覆盖的细则。
2. **审查者执行标准**：本文件由审查者（Reviewer）在代码审查时严格执行；执行者（Implementer）编码时对照执行。
3. **对抗性双跑门禁**：执行者提交前跑门禁，审查者审查时同样必须跑门禁，通过对抗性审查压低两边都没跑的概率（§6.4）。

## 2. 质量双轨制 (§6.5)

- **可测层（Domain & Data Logic）**：
  - 核心领域逻辑、状态推导、数据清洗与算法等行为改动，**必须配套自动化测试断言**。
  - 严禁提交无断言或断言被注销的可测层逻辑。
- **迭代层（UI & Pages & Components）**：
  - 页面、样式、交互组件以语法/类型检查为底线。
  - 复杂推导逻辑应下沉到可测层进行单元测试，避免页面层堆砌难以自动化测试的隐式逻辑。

## 3. 文档跟着代码改 (§7)

- 执行者提交代码时，必须同步 diff 涉及的文档行（§7.1）。
- 需求方或维护者变更决议时，新决议先进 `grill-with-docs`，落 ADR 并更新产物登记册状态（§7.3）。
<!-- lazypack:end block=coding-standards -->

## 4. 项目层门禁槽位（hr-certflow，非受管区）

> 本区位于受管托管块之外，由项目维护，命令以仓内真实配置为准：`backend/pyproject.toml`（uv 项目；`dev` extra 带 ruff / ty / pytest）、`frontend/package.json`（npm、`max lint`、`tsc`、`node --test`）、`.github/workflows/ci.yml`。本仓**不使用** pnpm / Biome / vitest：前端按 npm 受限分支保留现有命令，不迁移包管理器。接线授权来自引入本文件的 lazypack Phase 1a 试点 PR。耗时为 2026-11-29 Linux 本机实测（uv 缓存已热，Node 24.22.2，各跑两次），仅供量级参考。

| 槽位 | 命令 | 实测 | pre-commit hook | CI（权威门禁） |
|---|---|---|---|---|
| format | 未接线 | `ruff format --check`：32 个文件待格式化、69 个已格式化；接入即阻断全部提交 | ✗（`missing`） | ✗ |
| lint（后端） | `uv run --project backend --extra dev ruff check backend/app backend/tests backend/migrations scripts` | 0.04 s | ✓ | ✓ |
| lint（前端） | `cd frontend && npm run lint`（`max lint`：Umi 的 ESLint + stylelint 预设） | 1.5 s | ✓ 条件运行（见下） | ✓ |
| type（后端） | `uv run --project backend --extra dev ty check backend/app` | 0.12 s | ✓ | ✓ |
| type（前端） | `cd frontend && npm run type-check`（`tsc --noEmit`，需先 `npx max setup` 生成 `src/.umi`） | 1.7 s | ✓ 条件运行 | ✓（CI 先跑 `npx max setup`） |
| test（前端） | `cd frontend && npm test`（`node --test "tests/*.test.mjs"`） | 0.2 s，77 用例全过 | ✓ 条件运行 | ✓ |
| test（后端） | `uv run --project backend --extra dev pytest backend/tests -q` | 7.4–7.8 s（360 passed / 94 skipped） | **✗ 未接入本地 hook** | ✓（PostgreSQL 服务 + helm + `alembic upgrade head`） |
| build | `cd frontend && npm run build` | 未实测 | ✗ | ✓ |
| 部署产物 | `python scripts/validate_deploy_artifacts.py`、`helm lint` / `helm template` | — | ✗ | ✓ |
| 镜像 | `docker build`（API / Web） | — | ✗ | ✓ |
| 变异测试 | mutmut 2.x | 文档记载约 4.5 分钟 | ✗ | ✓ 仅夜跑，不进 PR 门禁 |

「条件运行」= 仅当暂存区含 `frontend/` 改动且本机已安装 `frontend/node_modules` 时运行（type-check 另需 `frontend/src/.umi`）；否则打印 skipped 及原因，不失败。hook 里的前端命令用 `npm --prefix frontend run <script>` 适配工作目录（已适配，非逐字原样）。无前端改动时 hook 约 0.2 s；有前端改动时约 3.5 s。条件不满足时槽位命令打印 `[hr-certflow] … skipped` 后以 0 退出，模板随后仍会打印 `✅ … check passed`——该行只表示槽位命令退出 0，不代表前端检查运行过，以 skipped 行为准（模板受管，无法在槽内改报 skipped）。

**后端 pytest 未接入本地 hook（如实说明）**：全量 7.4–7.8 s，约为其余门禁总和的两倍；且结果依赖环境——无 `DATABASE_URL` 时 86 个 DB 用例 skip，无 helm CLI 时 8 个 Helm 渲染用例 skip，shell 继承 `CI=true` 而本机没有 helm 时这 8 个用例直接失败。DB 用例的 fixture 会清理目标库的表，把全量测试隐式跑在提交钩子里有误伤共享库的风险。hook 里的绿灯会造成虚假覆盖感，因此留在 CI，并要求推送前手动执行一次。接入本地 hook 须另开实施票并先解决上述环境依赖。

### 4.1 启用与绕过

- 启用（本地配置，不随仓库提交）：`git config core.hooksPath .githooks`。
- 未启用时 hook 不生效；这不等于门禁通过，CI 仍是权威。
- 紧急绕过用 git 原生 `git commit --no-verify`，并在 PR 说明原因。

### 4.2 后端约定

- Python 一律经 `uv`（`uv sync --project backend --extra dev`）；不新增 pip 并行安装路径。
- ruff 配置在 `backend/pyproject.toml`（`line-length = 120`、`target-version = "py312"`、规则 `E,F,I,UP,B`，忽略 `B008`）。
- `ty` 范围当前为 `backend/app`；扩大范围前先保持现有门禁为绿。
- Alembic 是生产 schema 路径；`AUTO_CREATE_TABLES=true` 仅 `APP_ENV=local` 允许。
- DB 用例的 fixture 会清理目标库中的表：绝不把 `DATABASE_URL` 指向共享库或真实库；没有一次性数据库时让它 skip 并如实报告。

### 4.3 前端约定

- Node.js 24（`engines.node: ">=24 <25"`）、npm + `package-lock.json`（不用 pnpm / yarn）、TypeScript 6.x。
- lint 走 Umi 预设（`.eslintrc.cjs`、`.stylelintrc.cjs`），不另起一套 ESLint 配置。
- 单测用 Node 内置 `node --test`，文件放 `frontend/tests/*.test.mjs`，经 `register-umijs-loader.mjs` 加载 TS 源码。
- `src/.umi*` 为生成物，不提交；type-check 前先 `npx max setup`。
- 依赖变更必须同步 `frontend/package-lock.json` 与 `backend/uv.lock`。

### 4.4 公开仓红线

本仓库是 GitHub 公开仓：源码、注释、文档、提交信息与 PR 描述中不得出现内网地址、凭据、token、kubeconfig、Redis URL；验证类脚本只允许使用合成测试数据。
