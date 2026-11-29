# Service health and operator identity

Operators and the frontend need to know the API is alive, which environment answers, and who the current operator is. Locally that is the fixed development operator, labelled as not a logged-in person.

## Sub-features

- `probe-exact` — liveness probe `GET /_internal/healthz`: 204, no body.
- `health` — `GET /api/v1/health`: `status`, `service`, `environment`.
- `operator-identity` — `GET /api/v1/me`: the operator shown top-right.
- `request-id-echoed` — a caller-supplied `X-Request-ID` comes back unchanged.
- `db-sentinel-guard` — a DB-backed route fails closed against the sentinel database.

## How to get to it (user POV)

- Open the app: `src/app.tsx` waits for `/api/v1/me` before mounting business pages.
- kubelet probes `/_internal/healthz`.

## Driving it with verify.py

Preconditions:

- `verify.py doctor` passes; no database, Redis, S3 or Dify configured.

- **Run.** `verify.py drive service-health-and-identity`.
- **Probe / health.** `probe-exact` → 204, empty body. `health` → 200 `{"status":"ok","service":"HR CertFlow","environment":"local"}`.
- **Identity.** `operator-identity` → 200 `{"name":"dev-unauthenticated","source":"dev-unauthenticated","authenticated":false}`.
- **Request id.** `request-id-echoed` sends `X-Request-ID: verify-run-synthetic` and reads it back.
- **Sentinel guard.** `db-sentinel-guard` calls `GET /api/v1/employees` and gets 500 (the sentinel port refuses connections).

## Gotchas

- `authenticated:false` is expected locally; `true` needs a real SDK session, which this skill never uses.
- `/_internal/healthz/` redirects to the probe path; it cannot test auth exactness in local mode.
- Any other status in `db-sentinel-guard` means the sentinel was bypassed: stop and check the environment.
