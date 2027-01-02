# HR CertFlow

HR CertFlow is the internal HR certificate lifecycle system of record. It keeps business truth in FastAPI and PostgreSQL, stores certificate files in S3-compatible object storage, uses Dify for multimodal structured extraction, and runs expiry reminders with Celery Beat (or an optional managed k3s CronJob).

## Architecture

```text
Ant Design Pro frontend
    -> FastAPI business API
    -> PostgreSQL + Redis
    -> S3-compatible object storage
    -> Dify workflow for certificate extraction
    -> Celery Beat / worker (or managed k3s CronJob) for reminders
    -> WeCom / Feishu / DingTalk / email notifications
```

Paperless-ngx, RAGFlow, n8n, and Temporal remain intentionally outside the core product path:

- Paperless-ngx: optional archive/OCR/search layer after the business record is confirmed.
- RAGFlow: optional future knowledge-base layer for policies, training material, and standards.
- n8n: optional visual notification orchestration, never the source of business state.
- Temporal: optional long-running workflow engine when reminder lifecycles become complex.

See [docs/architecture.md](docs/architecture.md) for the architecture decision record.
See [docs/engineering-baseline.md](docs/engineering-baseline.md) for the Node.js, TypeScript, uv, ruff, ty, and pytest baseline.
See [docs/external-services.md](docs/external-services.md) for the Alibaba Cloud OSS, local cache, and shared Dify workflow-center contracts.
See [docs/release-runbook.md](docs/release-runbook.md) for dev/release promotion, smoke, rollback, and no-secret operating rules.

## Repository Layout

```text
backend/      FastAPI API, SQLAlchemy models, Dify/S3/notification adapters, Celery tasks
frontend/     Ant Design Pro / Umi Max application shell and HR workflow pages
authz/        Authorization manifest (`authorization-manifest.json`) for jxccs-access PEP
deploy/       Namespaced Helm chart, dev/release GitOps values, and shared-k3s onboarding input
scripts/      Smoke, evidence collection, deploy validation, playbook check, and mutation helpers
docs/         Architecture, north star, gap register, and operating runbooks
ai-workflows/ Source-controlled workflow definitions exported from Dify
```

## Local Development

Copy the environment example first:

```bash
cp .env.example .env
```

Backend checks use uv:

```bash
uv sync --project backend --extra dev
uv run --project backend --extra dev ruff check backend/app backend/tests backend/migrations scripts
uv run --project backend --extra dev ty check backend/app
uv run --project backend --extra dev pytest backend/tests -q
```

Frontend checks use Node.js 24 LTS:

```bash
cd frontend
npm ci
npm run lint
npm test
npx max setup
npm run type-check
npm run build
```

Production should point S3 settings at the approved shared Alibaba Cloud OSS
bucket, with project and environment isolation through object key prefixes.
Certificate originals and AI raw-response snapshots are durable data in OSS;
pod-local storage may only be a TTL cache that can be rebuilt from OSS.

## shared-k3s Deployment

Project-side Kubernetes artifacts live under `deploy/`:

```text
deploy/helm/hr-certflow        Namespaced Helm chart
deploy/gitops/dev/values.yaml  Dev GitOps values
deploy/gitops/release/values.yaml Release GitOps values
deploy/shared-k3s/onboarding-request.yaml Infra onboarding input
```

Expected shared-k3s URLs:

- Dev: http://10.34.200.180/hr-certflow-dev/
- Release: http://10.34.200.180/hr-certflow/

Smoke targets:

- Web: `GET /hr-certflow-dev/` or `GET /hr-certflow/`
- API probe: `python scripts/smoke_api_probe.py --namespace <namespace>`, which
  checks the cluster-internal `/_internal/healthz` path through the Kubernetes
  API proxy and falls back to Deployment readiness when proxy access is absent
- `/api/v1/health` remains session-protected in dev and release (both enable
  `jxccs-access`) and is not an unauthenticated smoke endpoint.
- `GET /_internal/metrics` is an optional Prometheus text endpoint. It stays
  unregistered to callers unless `METRICS_ENABLED=true`, and an empty
  `METRICS_ALLOWED_CIDRS` denies every source. The public Ingress does not
  route this path. The release runbook lists the cluster-side switches.
- OpenTelemetry tracing is optional and off by default. It needs both
  `OTEL_ENABLED=true` and an OTLP endpoint (`OTEL_EXPORTER_OTLP_ENDPOINT`, or a
  full `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT`); the Helm chart exposes the same
  switches under `otel.enabled` / `otel.otlpEndpoint` and emits no `OTEL_*`
  variables from public defaults.

### Managed Certificate Expiry CronJob (optional, off by default)

The daily 08:00 certificate expiry scan can run through a managed k3s CronJob
instead of Celery Beat. Defaults preserve the existing deployment:

- `CERT_EXPIRY_CRONJOB_EXTERNAL_ENABLED=false` keeps the Celery Beat
  `daily-certificate-expiry-scan` schedule. Setting it to `true` removes that
  Beat entry (keeping `fail-stale-parsing-documents`) so the external CronJob
  cannot double-run the scan.
- `COMPANY_SCHEDULER_TRIGGER_TOKEN` is a runtime secret key; the internal
  trigger endpoint fails closed while it is unset and compares the Bearer token
  in constant time.
- `POST /_internal/scheduler/certificate-expiry-scan/trigger` is reachable only
  through the cluster-internal API Service. The public Ingress never routes
  `/_internal` paths. Requests validate the standard `X-Job-Run-Id`,
  `X-Idempotency-Key` (or `X-Job-Idempotency-Key`), `X-CronJob-Name` (or
  `X-Job-Name`), `X-Trigger-Type` (or `X-Job-Trigger-Type`) and
  `X-Scheduled-At` (or `X-Job-Scheduled-At`) headers, and record every run in
  the business-PG `scheduler_job_run` ledger (Alembic `0010`).
- Terminal idempotency-key replay returns the persisted result without
  re-running; a leftover `PENDING` row can be reclaimed by the same key;
  concurrent or same-key `RUNNING` requests return `202 SKIPPED`; the scan
  renews its lease while running and a zero-row `finish` update returns `500`.
- Helm `certificateExpiryCronJob.enabled=false` by default. Enabling it
  requires `certExpiryCronJobExternalEnabled=true` (or
  `config.CERT_EXPIRY_CRONJOB_EXTERNAL_ENABLED=true`), renders the three-layer
  `company-scheduler` labels and standard annotations, and uses the
  `0 8 * * *` `Asia/Shanghai` schedule with `concurrencyPolicy: Forbid`.
  The trigger image defaults to the public `python:3.12-slim` placeholder; a
  deployment-side values overlay should pin the internal mirror by digest.
  This chart renders zero NetworkPolicy objects; infra pre-provisions the
  minimal unidirectional trigger-to-API policy.

The chart assumes infra has already provisioned:

- `hr-certflow-dev` and `hr-certflow-release`
- `hr-certflow-runtime-secrets`
- `ghcr-pull-secret`
- namespace-scoped runtime service account `hr-certflow-runtime`
- AppProject allowlist for this repo and the two namespaces

Redis note: shared-k3s Redis connection details are injected by infra through runtime secrets. Dev/release use per-environment standalone Redis broker/result backends plus different `CELERY_NAMESPACE`, `CELERY_QUEUE`, and key prefixes. Do not deploy either environment on the default queue `celery`.

Release packaging uses:

- API image: `ghcr.io/jaredshuai/hr-certflow-api:<tag>`
- Web image: `ghcr.io/jaredshuai/hr-certflow-web:<tag>`

CI and promotion workflows are in `.github/workflows/`. The release workflow builds images, updates GitOps values, and runs shared-k3s smoke when `SHARED_K3S_SMOKE_ENABLED=true`; it does not create platform resources or secrets. The `Promote Existing Image` workflow updates GitOps values for an existing GHCR tag without rebuilding or repushing images, which is the preferred path for release promotion after dev smoke and for rollback. The `Shared k3s Smoke` workflow reruns the same live smoke for an existing image tag without rebuilding or pushing images.
The shared-k3s smoke gate waits for API/Web/Worker/Beat deployments to reach the promoted image tag, then runs HTTP checks and Celery/Redis smoke through temporary Kubernetes Jobs.
End-to-end release automation is enabled through the platform release Argo CD Application's automated sync. Runtime secrets still stay platform-owned.

See [docs/shared-k3s-onboarding.md](docs/shared-k3s-onboarding.md) for the full onboarding handoff.
See [docs/release-runbook.md](docs/release-runbook.md) for the release operating procedure.

## Core Business Boundary

FastAPI and PostgreSQL own all business state:

- employee identity and employment status
- certificate type rules
- certificate validity and replacement history
- AI extraction review state
- reminder task state machine
- HR feedback
- audit log and scheduler job run ledger

Dify is the shared AI workflow-center target. It only returns structured extraction candidates. Its output must be reviewed by HR before creating or updating an `employee_certificate`.

## Product North Star And Current Gaps

- See [docs/delivery-north-star.md](docs/delivery-north-star.md) for the complete-product contract.
- See [docs/delivery-gap-register.md](docs/delivery-gap-register.md) for the active gap checklist and delivery evidence status.
