# Engineering Baseline

This document records the project-level runtime and tooling decisions. Keep it aligned with CI and Dockerfiles.

## Frontend

Baseline:

| Item | Decision |
| --- | --- |
| Runtime | Node.js 24 LTS |
| Package manager | npm with `package-lock.json` |
| Framework | Umi Max / Ant Design Pro |
| UI library | antd 6 + Ant Design ProComponents 3.x |
| Language | TypeScript 6.x |

`antd` is not the compatibility blocker for Node.js 24 LTS or TypeScript 6.x. The current risk surface is the Umi Max and lint toolchain, especially transitive `@umijs/lint` and `@typescript-eslint` versions. Treat build and lint output as the source of truth when upgrading.

Required validation after frontend dependency or runtime changes:

```bash
cd frontend
npm ci
npm run lint
npm test
npx max setup
npm run type-check
npm run build
```

Frontend lint is a required CI gate and uses the Umi-provided ESLint/stylelint presets in `.eslintrc.cjs` and `.stylelintrc.cjs`.

## Backend

Baseline:

| Item | Decision |
| --- | --- |
| Runtime | Python 3.12+ |
| Environment and dependency runner | uv |
| Lint | ruff |
| Type check | ty |
| Tests | pytest |

Backend validation commands:

```bash
uv sync --project backend --extra dev
uv run --project backend --extra dev ruff check backend/app backend/tests backend/migrations scripts
uv run --project backend --extra dev ty check backend/app
cd backend && uv run --project . --extra dev alembic upgrade head
uv run --project backend --extra dev pytest backend/tests -q
```

CI must use the same command family. Do not add a parallel pip-only install path for backend checks unless it is a temporary diagnostic.

Backend Docker images must also install runtime dependencies with `uv sync --locked` from `backend/uv.lock`. Keep `pip install` out of the production Dockerfile unless it is a short-lived diagnostic with a clear removal plan.

Alembic is the production schema path. CI runs `alembic upgrade head` against a PostgreSQL service with `AUTO_CREATE_TABLES=false`; release workloads must not rely on automatic table creation.

## Mutation Testing

Mutation testing is a nightly-only supplement to the four CI gates; it is never a pre-commit or PR gate. `docs/mutation-testing.md` records the pilot scope, commands, measured results, and known pitfalls.

| Item | Decision |
| --- | --- |
| Tool | mutmut 2.x (`mutmut<3`) through the backend `mutation` extra; 3.x no longer writes `.mutmut-cache` |
| Install | `uv sync --project backend --extra dev --extra mutation --locked`; `--extra dev` alone does not install it |
| Toolchain | the 6 scripts under `scripts/` (`mutation-baseline.mjs`, `parse-stryker-report.mjs`, `parse_mutmut_report.py`, `mutmut_nightly.py`, `create-mutation-issues.mjs`, `nightly-mutation-runner.sh`) are distributed verbatim from the lazypack-discipline `mutation-testing` recipe (v1.2.0); upgrade by re-copying, never by editing in place |
| Config | `setup.cfg` (`[mutmut]`) and `pytest-mutation.ini` at the repository root; mutmut 2.x only reads the current directory |
| Baseline | `.mutation-baseline.json` is committed and only ratchets upward; re-init it whenever the mutate scope changes |

## GitHub Actions

Baseline:

| Item | Decision |
| --- | --- |
| JavaScript action runtime | Node.js 24 |
| Checkout | `actions/checkout@v7` |
| Python setup | `actions/setup-python@v7` |
| Node setup | `actions/setup-node@v7` |
| uv setup | `astral-sh/setup-uv@v10.4.2` |
| Helm setup | `azure/setup-helm@v5` |
| Kubectl setup | `azure/setup-kubectl@v5.2.0` |
| Docker build actions | `docker/setup-buildx-action@v4`, `docker/login-action@v4`, `docker/build-push-action@v7` |

Workflows set `FORCE_JAVASCRIPT_ACTIONS_TO_NODE24=true` so GitHub-hosted and self-hosted jobs exercise the same Node 24 JavaScript action runtime baseline. This is separate from the frontend application runtime selected by `actions/setup-node`.

Dependabot is enabled for GitHub Actions, frontend npm dependencies, backend uv dependencies, and backend/frontend Docker base images. TypeScript is intentionally held below 7 because the project baseline is TypeScript 6.x. Docker base image updates are also held to the runtime baseline: Node.js stays on 24.x and Python stays on 3.12.x until this document, CI, Dockerfiles, and smoke gates are deliberately moved together.

## Compatibility Policy

- Runtime baselines are explicit: Node.js 24 LTS for frontend and Python 3.12+ for backend.
- UI compatibility is validated at the Umi Max build/lint layer, not by `antd` peer dependencies alone.
- CI action versions are part of the baseline; do not downgrade an action to a Node 20 runtime to work around a transient CI issue.
- Python static typing starts with `backend/app`; broaden `ty` coverage only after the current gate stays clean.
- Lockfiles are part of the baseline: keep `frontend/package-lock.json` and `backend/uv.lock` in sync with dependency changes.
