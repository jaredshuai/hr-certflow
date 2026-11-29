# hr-certflow verification map

Recipes for verifying user-facing behavior of HR CertFlow without Docker, PostgreSQL or real services. Read this index, then the matching feature file.

## Baseline preconditions

- Repository root, backend venv installed (`uv sync --project backend --extra dev`), `verify.py doctor` passing. Its sentinel environment (`APP_ENV=local`, fixed dev operator, `DATABASE_URL` on closed port `127.0.0.1:1`) keeps every recipe DB-free and PII-free.
- Synthetic data only: the fixtures in `scripts/verify.py` (`V001`, `合成员工乙`, `CT-SYN-01`). Never real employee numbers, names, certificate numbers or files; never an instance you did not start or one launched from a shell with real credentials.

## Driving conventions

- In-process by default; `--base-url http://127.0.0.1:<port>` for an instance started per `../SKILL.md`. Paths and messages are literal; no recipe mutates state; evidence stays in `.tmp/verify/<run-id>/`.
- Verified = every step PASS in one run. `<feature>.json` holds each step's request, status, `x-request-id`, body and checks; `summary.md` is the pasteable proof. Report a FAIL with its step id, never through another path. Gates (ruff, ty, pytest, npm) are separate evidence.

## Features

- [Service health and operator identity](./service-health-and-identity.md)
- [Master-data import validation](./master-data-import-validation.md)
- Frontend auth gate, redirects and request headers (no file): `cd frontend && npm test` on Node.js 24 after `npm ci`; loads the TS sources through `tests/register-umijs-loader.mjs`, no backend needed. Expect exit 0 and `ℹ fail 0`. Unit proof only.

Not driven here: upload → extraction → review → ledger → reminders and dashboard need PostgreSQL and S3; see the DB-backed cases in `backend/tests/` and `hr-scenario-evidence.yml` (`docs/release-runbook.md`).
