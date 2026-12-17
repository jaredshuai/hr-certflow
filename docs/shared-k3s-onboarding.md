# shared-k3s v1 Onboarding

## Project

- Project ID: `hr-certflow`
- Repo: `https://github.com/jaredshuai/hr-certflow.git`
- Namespaces: `hr-certflow-dev`, `hr-certflow-release`
- Dev URL: `http://10.34.200.180/hr-certflow-dev/`
- Release URL: `http://10.34.200.180/hr-certflow/`

## Runtime

- Backend: FastAPI on port `8000`
- Frontend: Umi Max / Ant Design Pro static web on port `80` in Kubernetes
- Worker: Celery worker
- Scheduler: Celery Beat
- Data dependencies: PostgreSQL, Redis, Alibaba Cloud OSS through the S3-compatible API
- External dependencies: shared Dify workflow center, WeCom/Feishu/DingTalk/email

## Identity And Authorization

Dev already uses the application-owned `jxccs-access` stack for step 3:

- OIDC issuer: `http://10.34.200.180/hydra-dev`
- Issuer key: `hydra-jiaxing-company`
- OIDC client ID: `hr-certflow-dev`
- Authorization Center decision API: `authorization-center-dev` runtime pods, TCP `8080`
- Manifest source: `authz/authorization-manifest.json`
- Session store: Redis-backed through `SESSION_STORE_URL` from
  `hr-certflow-runtime-secrets` (Redis database 1). `jxccs-access` selects
  `RedisSessionStore` when this URL is present; dev does not use the in-memory
  fallback

Release uses the same application-owned `jxccs-access` stack (Item #32 H1):

- OIDC issuer: `http://10.34.200.180/hydra`
- Issuer key: `hydra-jiaxing-company`
- OIDC client ID: `hr-certflow-release` (Hydra release `clients-release.json`)
- Authorization Center decision API: `authorization-center-release` runtime pods, TCP `8080`
- Session cookies are isolated by the SDK's `hr-certflow-release-*` names and
  the `/hr-certflow` path; `Secure=false` stays appropriate for the internal
  HTTP ingress

The API pod needs egress to Authorization Center and, through the Traefik pod,
to the Hydra issuer. The corresponding NetworkPolicy remains infra-owned. The
release cutover is complete: the application's own `/hr-certflow/auth/*` route
is the only login entry, and the transitional `oauth2-proxy` + actor-header
adapter chain must not be reintroduced (stripping client-supplied
`X-HR-Actor*` headers stays as defence in depth).

## Optional Managed Certificate Expiry CronJob

The daily 08:00 certificate expiry scan can be moved from Celery Beat to a
managed k3s CronJob. Both switches default off so existing deployments are
unchanged:

- `CERT_EXPIRY_CRONJOB_EXTERNAL_ENABLED=true` makes Celery Beat skip only the
  daily certificate expiry scan; `fail-stale-parsing-documents` stays scheduled.
- The internal trigger listens at `POST /_internal/scheduler/certificate-expiry-scan/trigger`
  on the cluster-internal API Service. The public Ingress never routes
  `/_internal` paths. It fails closed unless the runtime secret carries
  `COMPANY_SCHEDULER_TRIGGER_TOKEN`, and validates the standard scheduler
  headers before writing to the business-PG `scheduler_job_run` ledger
  (Alembic `0010`).
- Helm enables it with `certificateExpiryCronJob.enabled=true` plus
  `certExpiryCronJobExternalEnabled=true` (or
  `config.CERT_EXPIRY_CRONJOB_EXTERNAL_ENABLED=true`). The trigger image defaults
  to `python:3.12-slim`; deployment-side values should pin the internal mirror
  by digest. The chart renders no NetworkPolicy; infra pre-provisions the
  minimal unidirectional trigger-to-API policy and the runtime secret key.

## Smoke

- Backend probe: `GET /_internal/healthz`, cluster-internal and the exact path
  used by the Kubernetes readiness/liveness probes
- Dev web: `GET /hr-certflow-dev/`
- Release web: `GET /hr-certflow/`

`/api/v1/health` remains an application endpoint, but dev requests require a
valid `jxccs-access` business session. It must not be used as the unauthenticated
smoke path. `GET /_internal/metrics` is not a probe. It stays closed unless the
cluster injects `METRICS_ENABLED` and a scrape-source allowlist, and the public
Ingress does not route it. The deployed API smoke therefore runs
`scripts/smoke_api_probe.py` through the Kubernetes API proxy and falls back to
Deployment readiness when `services/proxy` is unavailable.

The Helm chart uses a namespaced Traefik `Middleware` to strip only the project
path prefix before requests reach FastAPI.

## Project-Owned Artifacts

- Helm chart: `deploy/helm/hr-certflow`
- Dev values: `deploy/gitops/dev/values.yaml`
- Release values: `deploy/gitops/release/values.yaml`
- Infra request: `deploy/shared-k3s/onboarding-request.yaml`
- CI: `.github/workflows/ci.yml`
- Build-and-promote: `.github/workflows/release.yml`
- Existing-image promotion and rollback: `.github/workflows/promote-existing-image.yml`
- Live smoke only: `.github/workflows/shared-k3s-smoke.yml`

## Infra-Owned Prerequisites

- `hr-certflow-runtime-secrets`
- `ghcr-pull-secret`
- PostgreSQL dev/release database and account
- Per-environment standalone Redis broker/result backend endpoint and credentials, injected only through runtime secrets.
- Alibaba Cloud OSS shared bucket and HR CertFlow prefix for dev and release
- Shared Dify endpoint, workflow id, and API key
- Notification webhook / SMTP credentials and HR recipient configuration
- Namespace-scoped observer/deployer kubeconfigs
- AppProject allowlist for only this repo and the two namespaces

Do not commit real runtime secrets to this repo.

## GitHub Repository Configuration

Recommended variables:

```text
DEV_WEB_URL=http://10.34.200.180/hr-certflow-dev/
RELEASE_WEB_URL=http://10.34.200.180/hr-certflow/
SHARED_K3S_SMOKE_ENABLED=true
```

If these GitHub repository variables already exist from an older onboarding pass, update them when the ingress paths change. Workflow defaults are only used when the variables are unset.

The release workflow can build and push GHCR images and update GitOps values. The existing-image workflow updates GitOps values for an already-published GHCR tag without rebuilding or repushing images; use it for release promotion after dev smoke and for rollback. Neither workflow creates namespaces, AppProject, Argo CD Applications, runtime secrets, or registry pull secrets.

When `SHARED_K3S_SMOKE_ENABLED=true`, the release workflow also runs on the shared-k3s deployer runner and expects a kubeconfig secret. It accepts either a generic `KUBECONFIG_B64` secret or environment-specific `DEV_KUBECONFIG_B64` / `RELEASE_KUBECONFIG_B64` secrets.

Release is automated through the `hr-certflow-release` Argo CD Application's automated sync. Project workflows commit release GitOps values, Argo CD converges the release namespace, and the same workflow runs smoke; no manual Argo CD sync is part of the normal path.

Release smoke gate:

```text
Build and push API/Web images
Update deploy/gitops/<env>/values.yaml
Wait until API/Web/Worker/Beat deployments use the promoted image tag
Wait for Kubernetes rollout status
Run HTTP web smoke and the cluster-internal /_internal/healthz API probe
Run Celery/Redis smoke in temporary Kubernetes Jobs
Delete temporary smoke Jobs
```

The workflow intentionally does not write Redis URLs, passwords, tokens, or kubeconfig contents to logs.

The project release procedure is documented in [release-runbook.md](release-runbook.md). Use it for dev promotion, release promotion, rollback, smoke evidence, and the temporary shared-k3s runner exception.

## Redis / Celery Isolation

Infra provides per-environment standalone Redis broker/result backends. The application still keeps Celery queue, routing, and key prefix values environment-specific so dev/release never share the default `celery` queue or naked Celery keys.

The Redis connection string is infra-owned and must not be committed to code, docs, examples, or GitHub workflows. Local and CI examples may only use this placeholder shape:

```text
REDIS_URL=redis://<redis-user>:<redis-password>@<redis-host>:6379/0
```

Required application-side isolation values:

| Environment | `APP_ENV` | `CELERY_NAMESPACE` | `CELERY_QUEUE` | `CELERY_ROUTING_KEY` | `CELERY_REDIS_HASH_TAG` | `CELERY_REDIS_PREFIX` |
| --- | --- | --- | --- | --- | --- | --- |
| dev | `dev` | `hr-certflow-dev` | `hr-certflow-dev` | `hr-certflow-dev` | `hr-certflow-dev` | `hr-certflow-dev:` |
| release | `release` | `hr-certflow-release` | `hr-certflow-release` | `hr-certflow-release` | `hr-certflow-release` | `hr-certflow-release:` |

Rules:

- Do not use the default Celery queue `celery`.
- Do not share one unqualified default `REDIS_URL` without setting the environment-specific Celery namespace variables above.
- `CELERY_BROKER_URL` and `CELERY_RESULT_BACKEND` may default to `REDIS_URL`, but queue/routing/prefix values must still be environment-specific.
- Celery worker command must include `-Q ${CELERY_QUEUE}` and a hostname containing `${CELERY_NAMESPACE}`.
- Celery worker command must include `--without-gossip --without-mingle --without-heartbeat`.
- Celery Beat uses a namespace-derived schedule file path under `/tmp`.

Smoke script commands run from an environment that already has the runtime secret/config variables injected. Do not pass a real Redis URL on the command line.

```bash
python -m app.smoke.celery_redis_isolation selftest
python -m app.smoke.celery_redis_isolation send
python -m app.smoke.celery_redis_isolation assert-keys
```

From a repo checkout, the wrapper `python scripts/smoke_celery_redis_isolation.py ...` runs the same module.

The smoke verifies:

- dev tasks are consumed by `hr-certflow-dev` workers when run with the dev runtime secret.
- release tasks are consumed by `hr-certflow-release` workers when run with the release runtime secret.
- if the current environment's worker is stopped while the other environment remains running, `python -m app.smoke.celery_redis_isolation expect-timeout` must time out instead of being consumed by the other environment.
- `AsyncResult.get()` works.
- Redis keys visible to the current runtime user are namespaced under the current `CELERY_REDIS_PREFIX`.
- naked Celery keys such as `celery`, `_kombu.binding.celery`, `unacked`, and `celery-task-meta-*` are absent.

If this smoke fails with `MOVED` or `CROSSSLOT`, the runtime is not using the expected standalone Redis endpoint.

## Object Storage Contract

Infra provides Alibaba Cloud OSS as the durable S3-compatible object storage
target. The OSS bucket is shared infrastructure; project and environment
isolation uses object key prefixes:

| Environment | `S3_BUCKET` | `UPLOAD_PREFIX` | `S3_FORCE_PATH_STYLE` |
| --- | --- | --- | --- |
| dev | `jxccs-shared-infra-oss-cn-hangzhou` | `hr-certflow/dev/certificates` | `false` |
| release | `jxccs-shared-infra-oss-cn-hangzhou` | `hr-certflow/release/certificates` | `false` |

Required variables:

```text
S3_ENDPOINT_URL
S3_REGION
S3_BUCKET
S3_FORCE_PATH_STYLE
AWS_REQUEST_CHECKSUM_CALCULATION
AWS_RESPONSE_CHECKSUM_VALIDATION
UPLOAD_PREFIX
S3_ACCESS_KEY_ID
S3_SECRET_ACCESS_KEY
```

Rules:

- Buckets stay private.
- `S3_ENDPOINT_URL` must be reachable from the backend, HR users' browsers, and
  the shared Dify workflow center because presigned URLs include the signed host.
- RAM policy should scope HR CertFlow to
  `jxccs-shared-infra-oss-cn-hangzhou/hr-certflow/*`, or separate dev and
  release identities to the matching dev/release prefixes.
- Browser upload uses presigned PUT URLs.
- AI extraction should receive short-lived presigned GET URLs.
- Pod-local storage is only a TTL cache for previews or temporary downloads.
- The cache can be deleted at any time and must be rebuildable from OSS.
- Do not run local S3 in shared-k3s as the file source of truth.

## AI Workflow Contract

Use the shared Dify deployment as the AI workflow center. HR CertFlow should be
separated from other projects by Dify workspace or project account, workflow app,
and API key.

Required variables:

```text
DIFY_BASE_URL
DIFY_API_KEY
DIFY_WORKFLOW_ID
```

The first workflow is `certificate-extraction`.

Input contract:

```json
{
  "file_url": "short-lived presigned GET URL",
  "document_id": "certificate_document id"
}
```

Dify output remains candidate data. FastAPI still owns HR review, formal
certificate creation, reminder state, and audit logs.
