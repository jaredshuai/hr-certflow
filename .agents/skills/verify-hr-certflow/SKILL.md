---
name: verify-hr-certflow
description: Verify hr-certflow (FastAPI + Ant Design Pro/Umi Max) the way a user or operator does — launch, doctor, drive, evidence, cleanup. Use to accept a change before a PR or when the app looks off. Synthetic data only; never touches real databases, PII, credentials or internal hosts; no Docker.
---

# verify-hr-certflow

Interview basis (2026-11-29): `backend/app/api/routes/`, the repo's harness `fastapi.testclient.TestClient` (`backend/tests/`) and `frontend/tests/*.test.mjs` (`node --test`). Promoted-environment checks stay in CI (`hr-scenario-evidence.yml`, `scripts/smoke_*.py`; see `docs/release-runbook.md`).

## Red lines

- hr-certflow holds HR certificate PII: synthetic data only. Never aim a run at a real database, a promoted environment, or a shell holding real credentials; do not `source .env`.
- `scripts/verify.py` forces a sentinel environment before importing `app` (`APP_ENV=local`, `AUTH_REQUIRED=false`, no SDK, no auto-create, `DATABASE_URL`/`REDIS_URL` → closed port `127.0.0.1:1`, S3/Dify/webhook/SMTP empty). Inherited values are overridden; only names are reported. `db-sentinel-guard` proves a DB-backed route fails closed (500).
- pytest DB cases `TRUNCATE` tables in whatever `DATABASE_URL` points to: run pytest with it unset (they skip) or on a throwaway DB. Inherited `CI=true` turns the 8 helm-render skips into failures without helm.
- No secrets, tokens, signed URLs or personal data in evidence.

## Launch

Default is in-process: `drive` imports `create_app()` and calls it through `TestClient` under the sentinel environment — no socket, server or Docker. Ready = `doctor` passes. Socket mode drives the same features over HTTP; start it from a shell without exported service credentials:

```sh
RUN=.tmp/verify/manual-$(date +%Y%m%d%H%M%S); mkdir -p "$RUN"
env -u CI APP_ENV=local AUTH_REQUIRED=false APP_ID= AUTO_CREATE_TABLES=false TRUSTED_PROXY_CIDRS= \
  DATABASE_URL='postgresql+psycopg://verify:verify@127.0.0.1:1/verify_sentinel' REDIS_URL='redis://127.0.0.1:1/0' \
  uv run --project backend --extra dev uvicorn app.main:app --host 127.0.0.1 --port 18463 >"$RUN/uvicorn.log" 2>&1 &
echo $! >"$RUN/instance.pid"   # ready once GET http://127.0.0.1:18463/_internal/healthz returns 204
```

Full HR flows (upload → extraction → review → ledger → reminders → dashboard) need PostgreSQL and S3 and are **not driven here**: DB-backed pytest (CI) and `hr-scenario-evidence.yml` cover them.

## Doctor

`uv run --project backend --extra dev python .agents/skills/verify-hr-certflow/scripts/verify.py doctor` — read-only: repo root, venv Python ≥3.12, gate tools on PATH, sentinel settings, evidence dir gitignored, `/api/v1/health`, `/api/v1/me`. Run first whenever anything looks off. Exit 0 = pass.

## Drive

```sh
V="uv run --project backend --extra dev python .agents/skills/verify-hr-certflow/scripts/verify.py drive"
$V service-health-and-identity master-data-import-validation     # in-process
$V --base-url http://127.0.0.1:18463 service-health-and-identity  # socket mode
(cd frontend && npm test)                                        # frontend unit suite
env -u CI -u DATABASE_URL uv run --project backend --extra dev pytest backend/tests -q -p no:cacheprovider  # backend suite
```

Recipes: `features/` (user view) and `FEATURES` in the helper. Exit 0 = all PASS, 1 = a check failed, 2 = unknown feature id. Gates (`ruff`, `ty`) are separate evidence.

## Evidence

`.tmp/verify/<run-id>/` (gitignored): `doctor.json`, `<feature>.json` (request, status, request id, body, per-step checks), `summary.md`. Paste `summary.md` into the PR; report FAIL/SKIP as such, never through another path.

## Cleanup

- In-process: nothing to tear down; evidence stays.
- Socket mode: `kill "$(cat "$RUN/instance.pid")"` — only the process you started, never `pkill uvicorn`; confirm healthz no longer answers.
- pytest/npm leave only ignored caches.

## Helpers

- `.agents/skills/verify-hr-certflow/scripts/verify.py` — the only script; writes nothing outside `.tmp/verify/<run-id>/`.
