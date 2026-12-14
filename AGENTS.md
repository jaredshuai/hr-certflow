# HR CertFlow Agent Guide

HR CertFlow is the internal HR certificate lifecycle system of record. Future
work in this repository must optimize for a complete day-to-day HR operations
product, not an MVP/demo, AI showcase, or one-off script workflow.

## Agent skills

### Issue tracker

本仓库的 issue 存放在 GitHub Issues（`jaredshuai/hr-certflow`），用 `gh` CLI 操作，支持子 issue 与原生阻塞依赖。外部 PR 不纳入 triage 队列。见 `docs/agents/issue-tracker.md`。

### Triage labels

使用五个默认标签（`needs-triage`、`needs-info`、`ready-for-agent`、`ready-for-human`、`wontfix`）。见 `docs/agents/triage-labels.md`。

### Domain docs

单上下文布局：仓库根目录一个 `GLOSSARY.md` 和一个 `docs/adr/`，前后端共用。见 `docs/agents/domain.md`。

### MCP exploration cookbook

跨代码库实测收敛的 4 MCP / 18 工具用法与陷阱速查。见
`docs/agents/mcp-cookbook.md`；本仓路由与高频要点按需查阅 `docs/agents/mcp-exploration-guide.md`。

## Hard Boundaries

- Work only inside `D:\codespace\hr-certflow` unless the user explicitly names
  another path.
- Do not modify `D:\infra` or deployment infrastructure by hand unless the user
  explicitly asks.
- Do not output secrets, kubeconfigs, Redis URLs, passwords, tokens, signed
  URLs, or infra credentials.
- Preserve dirty worktrees. Never reset, checkout, or discard unrelated changes.
- Keep business truth in FastAPI/PostgreSQL.
- Treat Dify only as an AI extraction provider. Dify must not own review state,
  certificate state, reminder state, audit state, or workflow decisions.
- Treat object storage as S3-compatible; do not hard-code production behavior to
  one vendor.
- Keep Paperless-ngx, RAGFlow, n8n, and Temporal outside the core product path
  unless explicitly requested.

## Runtime Rules

- Also follow `C:\Users\jared\.codex\RTK.md` when running shell commands in
  this workspace.
- Prefix shell commands with `rtk` when available so long outputs are filtered
  before they enter the agent context. If a tool wrapper cannot execute through
  `rtk`, use the wrapper normally and keep output scoped.
- Use Conventional Commits for git commit messages, for example
  `feat: add certificate expiry drill-down`, `fix: persist failed extraction
  status`, or `docs: update release evidence checklist`.

## Product North Star

- `docs/delivery-north-star.md` is the final complete-product contract.
- `docs/delivery-gap-register.md` is the active gap checklist. If it conflicts
  with the North Star, correct the gap register.
- Do not describe the target as an MVP. Older MVP wording is historical scaffold
  context only.
- The product is not complete until HR can operate the full loop without
  developer intervention: employee/type management, upload confirmation, Dify
  extraction, human review, formal certificate ledger, replacement history,
  reminder simulation/dispatch, feedback closure, dashboard drill-down, reports,
  exports, and audit traceability.
- Local implementation is not enough for North Star completion. Completion also
  requires promoted dev/release evidence through the existing GitHub
  Actions/GitOps path, including Web/API smoke, Celery/Redis smoke, and an
  end-to-end HR scenario.

## Product Rules

- HR review is required before AI output becomes formal certificate data.
- New certificates replace old records by status/linkage, not by destructive
  overwrite.
- State changes that affect HR decisions must be auditable.
- Failed states must be persisted, visible, and recoverable through the product
  workflow.
- Dashboard/report numbers must come from FastAPI/PostgreSQL business state and
  drill down to source records; do not use frontend-only approximations for
  business truth.
- Visible coworker-facing UI copy should be Chinese.
- Technical URL slugs, route IDs, component names, and internal identifiers
  should stay ASCII/English unless there is a strong reason otherwise.

## Preferred Implementation Shape

- Backend: FastAPI, SQLAlchemy 2.x, Pydantic v2, Celery.
- Frontend: Ant Design Pro / Umi Max, AntD, and ProComponents.
- Data visualization: use AntV for charts and dashboard visuals.
- Prefer mature library glue over handwritten UI/state plumbing:
  ProTable/ProList for data operations, ModalForm/DrawerForm/Steps/Result/Alert
  for workflows, AntD App/message APIs for feedback, and AntV for charts.
- Do not add a new dependency when an existing AntD/ProComponents/AntV capability
  solves the problem cleanly.
- Keep custom code focused on business mapping, validation, API integration, and
  audit/trace behavior.
- 修改或新建前端页面、表单、鉴权初始化、监控配置或前端单测前，若已加载 `frontend-platform-pitfalls` 技能，按需查阅其避坑基线。

## Release And Verification

- Dev/release deployment must continue through the existing GitHub Actions and
  GitOps workflows. Do not manually patch infra or GitOps output to simulate a
  release.
- For backend changes, prefer running:

```bash
rtk uv sync --project backend --extra dev
rtk uv run --project backend --extra dev ruff check backend/app backend/tests backend/migrations scripts
rtk uv run --project backend --extra dev ty check backend/app
rtk uv run --project backend --extra dev pytest backend/tests -q
```

- For frontend changes, prefer running:

```bash
cd frontend
rtk npm ci
rtk npm run lint
rtk npm run build
```

- If `DATABASE_URL` is missing, DB-backed pytest cases may skip. Report skipped
  integration coverage honestly and do not treat it as full DB evidence.
- Use `rtk git diff --check` before finalizing broad edits.
- Mutation testing is a nightly-only quality layer, never a pre-commit or PR gate.
  `docs/mutation-testing.md` holds the pilot scope (audit and notification
  redaction), commands, measured results, and known pitfalls. mutmut is only
  installed by `uv sync --project backend --extra dev --extra mutation`.

<!-- CODEGRAPH_START -->
## CodeGraph And Fast Context Routing

涉及符号追踪、语义定位、MCP 选择或排障时，按需查阅 [docs/agents/mcp-exploration-guide.md](docs/agents/mcp-exploration-guide.md)。
<!-- CODEGRAPH_END -->

<!-- lazypack:start block=resident-discipline src=DECISIONS.md@0.7.0 gen=cee4751c0d95793d input=290a304bd63169bf fp=0e8a8af3a42d2b9e -->
## 工程纪律指针 (lazypack-discipline)

> 派生自 lazypack-discipline 固定层 DECISIONS.md@0.7.0（依据 lazypack-setup 内置快照编译，来源内容标识: 6f537b1ef390cbbfa9cea245fc615cb5f727fe2b；离线事实源查阅 lazypack-setup/references/DECISIONS.md）。本段为受管托管区，请勿手工破坏标记行。

- **纪律唯一事实源**：固定层规则跨项目不变。如需修改固定层，须走 [多 AI 讨论章程（§9）](docs/agents/section9-discussion-protocol.md)。
- **双角色门禁要求**：执行者和审查者都必须运行适用的质量门禁；未接线、不适用、运行失败等按事实报告，不宣称通过或已生效。
- **角色与职责**：查阅 [docs/agents/roles.md](docs/agents/roles.md)，遵循各角色防撞车边界与项目指引。
- **产物登记册**：查阅 [docs/ARTIFACTS.md](docs/ARTIFACTS.md)，一个东西只有一个家，未登记产物视为未决。
- **编码标准**：查阅 [CODING_STANDARDS.md](CODING_STANDARDS.md)，执行者与审查者共同对照执行。
- **发版纪律**：查阅 [RELEASE.md](RELEASE.md)，遵循 Conventional Commits 与 SemVer 版本映射。
<!-- lazypack:end block=resident-discipline -->
