# Release Runbook

This runbook covers the project-owned release path for HR CertFlow on shared-k3s v1.

## Scope

Project side owns:

- Building API and web images in GHCR.
- Updating `deploy/gitops/dev/values.yaml` and `deploy/gitops/release/values.yaml`.
- Promoting or rolling back to an existing GHCR image tag without rebuilding that tag.
- Running shared-k3s smoke from GitHub Actions.
- Keeping release evidence in workflow runs and pull requests.

Infra side owns:

- Namespaces, quotas, AppProject, Argo CD Applications, runners, kubeconfigs, runtime secrets, registry pull secrets, Redis, PostgreSQL, S3, Dify, and notification credentials.
- Recovering live cluster state when stale ReplicaSets, quota pressure, or Argo CD drift block a rollout.

Do not commit Redis URLs, passwords, kubeconfigs, tokens, webhook URLs, SMTP passwords, or other runtime secrets to this repository.

## Rollout and Restart Semantics

The chart keeps each workload's rollout policy aligned with its runtime state:

- **api / web**: `RollingUpdate` with `maxSurge: 1, maxUnavailable: 0`, a
  `preStop` `sleep 5` hook, and `terminationGracePeriodSeconds: 30`. New pods
  must become Ready before old pods terminate; `preStop` lets Service endpoints
  drain before SIGTERM (uvicorn) or SIGQUIT (nginx via the frontend Dockerfile
  `STOPSIGNAL`) runs.
- **worker**: no PVC/RWO volume is mounted. `RollingUpdate` `1/0` with
  `terminationGracePeriodSeconds: 150` starts a replacement worker first while
  the old worker receives SIGTERM and performs Celery warm shutdown for in-flight
  tasks (Dify HTTP timeout is 120s).
- **beat**: Celery beat has no distributed lock and writes its schedule only to
  ephemeral `/tmp`. It stays single-replica with `maxSurge: 0,
  maxUnavailable: 1` (stop-then-start), and the template fails closed if
  `beat.replicas > 1` or `beat.strategy.maxSurge != 0`, preventing duplicate
  periodic dispatch.

Before promoting, confirm the target namespace ResourceQuota has room for one
surge pod each for api, web, and worker. The current dev/release quotas
accommodate simultaneous surge pods well under their hard limits, and the chart
declares no PersistentVolumeClaims.

## Normal Dev Promotion

Use dev first for every deployable change.

```bash
gh workflow run release.yml \
  --repo jaredshuai/hr-certflow \
  --ref main \
  -f environment=dev \
  -f image_tag=<short-sha>
```

If `image_tag` is omitted, the workflow uses the current GitHub SHA. The workflow builds and pushes:

- `ghcr.io/jaredshuai/hr-certflow-api:<tag>`
- `ghcr.io/jaredshuai/hr-certflow-web:<tag>`

Then it updates `deploy/gitops/dev/values.yaml` and commits:

```text
chore(release): promote dev <tag> [skip ci]
```

When `SHARED_K3S_SMOKE_ENABLED=true`, the smoke job must pass before the tag is considered validated.

## Dev Smoke Gate

The GitHub Actions smoke job verifies:

- API, web, worker, and beat deployments reach the promoted image tag.
- Kubernetes rollout status succeeds.
- `GET http://10.34.200.180/hr-certflow-dev/` returns success.
- `python scripts/smoke_api_probe.py --namespace hr-certflow-dev` succeeds
  against the cluster-internal `/_internal/healthz` path.
- Celery/Redis smoke succeeds through temporary Kubernetes Jobs.
- Celery keys stay under the environment prefix and do not use naked `celery` keys.

Useful inspection commands:

```bash
gh run list --repo jaredshuai/hr-certflow --workflow Release --limit 10
gh run view <run-id> --repo jaredshuai/hr-certflow --json conclusion,jobs,url
gh run view <run-id> --repo jaredshuai/hr-certflow --log
```

Use the standalone smoke workflow when infra has changed live state and the image tag does not need to be rebuilt:

```bash
gh workflow run shared-k3s-smoke.yml \
  --repo jaredshuai/hr-certflow \
  --ref main \
  -f environment=<dev|release> \
  -f image_tag=<tag>
```

This workflow only waits for live Deployments, runs HTTP smoke, and runs Celery/Redis smoke. It does not build images, push tags, or update GitOps values.

Use the existing-image workflow when the image tag already exists in GHCR and GitOps values are the only intended change:

```bash
gh workflow run promote-existing-image.yml \
  --repo jaredshuai/hr-certflow \
  --ref main \
  -f environment=<dev|release> \
  -f image_tag=<existing-tag> \
  -f operation=<promote|rollback>
```

This workflow verifies that both API and web image tags already exist, updates the target GitOps values file, commits the change if needed, and then runs the shared-k3s smoke gate. It does not rebuild or repush images.

If the rollout step fails because live Deployments stay on an older image tag, do not promote release. Ask infra to inspect Argo CD sync state, ResourceQuota, Deployments, ReplicaSets, Pods, and Events in `hr-certflow-dev`.

Infra handoff template for this failure mode:

```text
Please recover only the shared-k3s live rollout state for namespace `<namespace>`.
Do not modify the application repository.

Failed GitHub Release run:
- Run: `<run-id>`
- Environment: `<dev|release>`
- Expected image tag: `<image-tag>`

Observed evidence:
- The release workflow built and pushed API/Web images successfully.
- GitOps values were promoted to `<image-tag>`.
- Migration Jobs may have pulled the new API image, but one or more Deployments still show an older image tag.
- Deployment describe may still show older resource limits or an older rolling update strategy.
- Deployment conditions may include `ReplicaFailure=True FailedCreate` or `Progressing=False ProgressDeadlineExceeded`.
- Events may show old ReplicaSets failing with `exceeded quota`.

Please inspect Argo CD application state, Deployment, ReplicaSet, Pod, Event, and ResourceQuota for `<namespace>`.
Clear or advance the stuck rollout so API/Web/Worker/Beat can converge to `<image-tag>`.
Return Argo sync/health/revision, workload readiness, current Deployment images, HTTP smoke, and Celery smoke.
Do not output secrets, kubeconfigs, Redis URLs, tokens, or passwords.
```

## Release Promotion

Only promote a tag to release after the same tag has passed dev smoke.

```bash
gh workflow run promote-existing-image.yml \
  --repo jaredshuai/hr-certflow \
  --ref main \
  -f environment=release \
  -f image_tag=<dev-validated-tag> \
  -f operation=promote
```

The workflow updates `deploy/gitops/release/values.yaml` without rebuilding the image and commits:

```text
chore(release): promote release <dev-validated-tag> [skip ci]
```

This is the normal one-command automated release path: the workflow writes the release GitOps value, Argo CD automated sync converges the release namespace, then the same workflow runs release smoke. It does not require a separate AI/operator to relay a manual sync.

Release smoke expects:

- `GET http://10.34.200.180/hr-certflow/`
- `python scripts/smoke_api_probe.py --namespace hr-certflow-release`
- Celery probe `actual_env=release`
- Worker hostname and routing key containing `hr-certflow-release`
- Redis keys only under `hr-certflow-release:`

`promote-existing-image.yml` is the normal release promotion and rollback entrypoint: it updates release values, waits for live Deployments to reach the requested tag, then runs HTTP and Celery/Redis smoke.

## Promoted HR Scenario Evidence

Web/API smoke and Celery/Redis smoke prove runtime health. They do not prove the
complete HR business loop. After a dev promotion, and before claiming North Star
delivery, collect non-secret evidence from a completed HR scenario in the
promoted environment.

Use an existing scenario that already contains:

- employee and certificate type master data,
- confirmed upload with file size, content type, and SHA256,
- normalized Dify extraction result,
- approved review task,
- formal certificate linked to source document and AI result,
- replacement history for the same employee and certificate type,
- reminder task with event timeline,
- feedback that resolves or closes the reminder,
- dashboard/report drill-down paths,
- audit records with actor and request context,
- CSV export endpoints.

The evidence collector is read-only. It calls `GET` endpoints only, does not
upload files, does not seed records, and does not print selector values such as
employee numbers, certificate type codes, or certificate numbers.

Preferred GitHub Actions entrypoint:

```bash
gh workflow run hr-scenario-evidence.yml \
  --repo jaredshuai/hr-certflow \
  --ref main \
  -f environment=dev \
  -f certificate_id=<dev-smoke-certificate-id> \
  -f document_id=<dev-smoke-document-id> \
  -f review_task_id=<dev-smoke-review-task-id> \
  -f reminder_task_id=<dev-smoke-reminder-task-id>
```

For release evidence, prefer UUID selectors over employee numbers or
certificate numbers. Workflow inputs may be visible in GitHub run metadata, so
do not use real personal data or sensitive certificate numbers as selectors if
a UUID is available.

Dev example:

```bash
uv run --project backend --extra dev python scripts/collect_hr_scenario_evidence.py \
  --base-url http://10.34.200.180/hr-certflow-dev \
  --employee-no <dev-smoke-employee-no> \
  --certificate-type-code <dev-smoke-certificate-type-code> \
  --certificate-no <dev-smoke-certificate-no> \
  --output .tmp/hr-certflow-dev-scenario-evidence.json \
  --markdown-output .tmp/hr-certflow-dev-scenario-evidence.md
```

Release example:

```bash
uv run --project backend --extra dev python scripts/collect_hr_scenario_evidence.py \
  --base-url http://10.34.200.180/hr-certflow \
  --certificate-id <controlled-release-certificate-id> \
  --document-id <controlled-release-document-id> \
  --review-task-id <controlled-release-review-task-id> \
  --reminder-task-id <controlled-release-reminder-task-id> \
  --output .tmp/hr-certflow-release-scenario-evidence.json \
  --markdown-output .tmp/hr-certflow-release-scenario-evidence.md
```

Attach the Markdown summary to the promotion issue, PR, or release notes. Keep
the JSON artifact in a non-public evidence location if it is needed for audit.
Do not paste raw API responses, signed document URLs, personal data, certificate
numbers, tokens, Redis URLs, kubeconfigs, or passwords into GitHub comments.

If the collector returns a non-zero exit code, do not claim the full HR scenario
as proven. The failed check names the missing product evidence, such as missing
replacement history, missing feedback closure, missing trace linkage, or missing
audit context.

## Rollback

Rollback is a GitOps values promotion to the last known-good image tag.

```bash
gh workflow run promote-existing-image.yml \
  --repo jaredshuai/hr-certflow \
  --ref main \
  -f environment=<dev|release> \
  -f image_tag=<last-known-good-tag> \
  -f operation=rollback
```

The rollback workflow verifies that the last-known-good API and web image tags already exist before it changes GitOps values. After the values change, it runs the same smoke gate for the affected environment. Do not use `release.yml` for rollback because it rebuilds and pushes images. Do not edit Kubernetes live resources directly from the application repository to perform rollback.

## Current Runtime Notes

- Dev namespace: `hr-certflow-dev`
- Release namespace: `hr-certflow-release`
- Dev ingress path: `/hr-certflow-dev/`
- Release ingress path: `/hr-certflow/`
- Worker command includes `--without-gossip --without-mingle --without-heartbeat`.
- Workers consume only `-Q ${CELERY_QUEUE}`.
- Beat schedule file is environment-specific.
- Redis prefix uses standalone Redis form: `hr-certflow-dev:` or `hr-certflow-release:`.

The temporary repo-bound shared-k3s runner exception is infra-owned. Keep using the runner labels configured by infra:

```text
self-hosted, Linux, X64, shared-k3s-deployer, kb
```

Do not replace this with an application-owned runner or store deployer kubeconfig material in the repo.

## GlitchTip 前端错误监控注入（可选）

公仓 values 里 `glitchtip.enabled` 恒为 `false`、`dsn` 恒为空：真实 DSN 含内网
地址，绝不进入公仓（含源码、默认值、注释与 PR 描述）。

注入路径与 GitOps 的衔接（**infra 职责**，与 runtime secrets 同一契约）：

- **正轨**：由 infra 在 Argo CD Application 上配置仓库外的私有 values 源
  （与 `hr-certflow-runtime-secrets` 一样，值不进仓库、由 infra 持有），覆盖：

  ```yaml
  # 私有 values 示例（仅存于 infra 侧，不提交公仓；dsn 从内网 GlitchTip 项目的
  # DSN 页复制）
  glitchtip:
    enabled: true
    dsn: "<内网 GlitchTip DSN>"
    environment: "dev"      # 可选，缺省时前端按应用前缀自动推断
    release: ""             # 推荐留空：自动回退为当前 web 镜像 tag，
                            # 发版即完成版本聚合；仅需要跨版本聚合时才显式填写
  ```

  chart 据此生成 `<release>-web-glitchtip` ConfigMap，并以 subPath 覆盖 web 镜像内的
  `glitchtip-config.js` 占位文件；values 变化被 chart 内 checksum annotation 捕获，
  滚动更新 web Pod 使新配置生效。release 留空时按上文回退为当前 web 镜像 tag；
  若镜像 tag 仍是 chart 默认占位 `latest` 或空串，release 字段整体省略（避免事件
  聚到伪版本）。nginx 对该文件返回 `Cache-Control: no-store`，
  重启后浏览器立即取到新配置。


注入唯一路径就是上面的 infra values 覆盖：chart 关闭时 web Deployment 没有该
ConfigMap 的挂载，手工 kubectl create 无法生效；chart 开启后 ConfigMap 归 Helm
所有，手工替换又会被 Argo sync 回滚。因此不设 break-glass 捷径，避免配置漂移。

未启用时占位文件为空对象，前端静默跳过初始化，dev/release 镜像内容完全一致，
不受注入与否影响。

## 公共反馈小组件运行时注入（可选）

与 GlitchTip 同一套契约：公仓 values 里 `feedbackWidget.enabled` 恒为 `false`，
`url` / `appId` 恒为空；真实脚本地址与应用标识由 infra 在 Argo CD Application 上
通过仓库外私有 values 源注入。

- **正轨**（仅为字段示例，具体值由 infra 决定）：

  ```yaml
  feedbackWidget:
    enabled: true
    url: "/feedback-dev/widget.js"   # 站内相对路径，或 http/https 绝对地址
    appId: "hr-certflow-dev"
  ```

  chart 据此生成 `<release>-web-feedback` ConfigMap，并以 subPath 覆盖 web 镜像内的
  `feedback-config.js` 占位文件；url/appId 变化被 checksum annotation 捕获，滚动更新
  web Pod 使新配置生效。nginx 对该文件返回 `Cache-Control: no-store`。

- 未启用时占位文件为空对象，前端不插入任何 `<script>`、不发任何请求，也不暴露
  `window.__FEEDBACK_CONTEXT__`。地址若未通过安全校验（非单斜杠相对路径、非
  http/https，或带凭据），同样按关闭处理并在控制台无副作用地跳过。

## Environment Data Policy

Dev may contain smoke-test uploads, AI extraction samples, and manually created
records used to verify OCR, Dify workflow changes, reminder behavior, and
review flows. Treat dev data as disposable and safe to clean after each feature
verification cycle.

Release must not be seeded with demo certificates or personal test uploads by
default. Release verification should use health checks, rollout checks, and
Celery/Redis smoke. If a real certificate must be used for a release-only
incident, upload it as a controlled manual smoke artifact, confirm the workflow,
then remove or archive the resulting review/certificate data according to the
business data-retention rule.

Rules:

- Do not commit real certificate images, personal names, certificate numbers, or
  identity numbers to Git.
- Dev-only sample files belong under local ignored paths such as
  `test-assets/`.
- Seed scripts, when introduced, must be gated by `APP_ENV=dev` or
  `APP_ENV=local` and must refuse to run in `release`.
- Cleanup scripts, when introduced, must require an explicit environment flag
  and should report the tables and row counts they will affect before deleting
  data.
- Release data changes should come from real HR operations or controlled smoke
  procedures, not automatic demo seeding.

## 生产认证配置

HR CertFlow 是 system of record，审计日志中的操作人必须可信。dev 与 release 都由应用
自己的 `jxccs-access` OIDC 会话认定 Principal：只采信后端 `/auth/*` 建立的业务会话
（`(issuer, sub)` 与 `issuer_key`），不再从请求体、查询参数或网关身份头接收操作人。
写接口的 `reviewed_by`、`operator`、`created_by`、`confirmed_by`、`user` 一律忽略，
落库和审计中的操作人都取自后端当前操作人。

### 应用层配置

release 与 dev 的这几项唯一真相源是本仓库 `deploy/gitops/<env>/values.yaml` 的 `config:`
（Argo CD 经 Helm 渲染为 `hr-certflow-config` ConfigMap），不在 Secret 或 infra 侧配置中。
`scripts/validate_deploy_artifacts.py` 在 CI 中按与启动校验相同的规则检查。

release：

```yaml
APP_ENV: release
AUTH_REQUIRED: "true"
TRUSTED_PROXY_CIDRS: "10.42.0.0/16"   # 集群 Pod 网段；审计 IP 的可信首跳
APP_ID: hr-certflow
PUBLIC_BASE_URL: http://<host>/hr-certflow
OIDC_ISSUER_URL: http://<host>/hydra
OIDC_ISSUER_KEY: hydra-jiaxing-company
OIDC_CLIENT_ID: hr-certflow-release
AUTHZ_BASE_URL: http://authorization-center-release.authorization-center-release.svc.cluster.local:8080
SESSION_IDLE_SECONDS: "1800"
SESSION_ABSOLUTE_SECONDS: "28800"
SESSION_CHECK_INTERVAL_SECONDS: "30"
POD_NAMESPACE: hr-certflow-release
```

dev（`deploy/gitops/dev/values.yaml`，同样启用 jxccs-access）：

```yaml
APP_ENV: dev
AUTH_REQUIRED: "false"
APP_ID: hr-certflow
PUBLIC_BASE_URL: http://<host>/hr-certflow-dev
OIDC_ISSUER_URL: http://<host>/hydra-dev
OIDC_ISSUER_KEY: hydra-jiaxing-company
OIDC_CLIENT_ID: hr-certflow-dev
AUTHZ_BASE_URL: http://authorization-center-dev.authorization-center-dev.svc.cluster.local:8080
SESSION_IDLE_SECONDS: "1800"
SESSION_ABSOLUTE_SECONDS: "28800"
SESSION_CHECK_INTERVAL_SECONDS: "30"
POD_NAMESPACE: hr-certflow-dev
```

local（直连本地后端调试）：

```yaml
APP_ENV: local
AUTH_REQUIRED: "false"   # 不设 APP_ID：不发 /auth/*，所有请求记在固定开发操作人
# DEV_OPERATOR_NAME: dev-unauthenticated   # 可选，固定开发操作人名称
```

- 设置 `APP_ID` 时启用 `jxccs-access` 会话与 `/auth/*` BFF：操作人只来自业务会话，
  请求里的任何身份头都不采信。会话存储在 Redis（`SESSION_STORE_URL`，来自
  `hr-certflow-runtime-secrets`）。
- `TRUSTED_PROXY_CIDRS`：逗号分隔的 CIDR 列表，匹配的是**直连 API 的对端地址**
  （网关 / ingress Pod 的地址），不是 `X-Forwarded-For` 里的终端用户地址。
  对端可信时审计 IP 取 `X-Forwarded-For` 第一跳，否则只记录对端地址。
- `AUTH_REQUIRED=false` 且未接 SDK 时，所有请求都记在固定开发操作人名下
  （审计 `actor_source=dev-unauthenticated`），请求里的身份头不会被采信。
- 应用指标默认关闭。只有同时设置 `METRICS_ENABLED=true` 和
  `METRICS_ALLOWED_CIDRS`（逗号分隔的抓取来源 CIDR，空列表拒绝全部来源）后，
  API 才对 `GET`/`HEAD /_internal/metrics` 返回 Prometheus 文本。
  `METRICS_TRUSTED_PROXY_CIDRS` 默认空：不采信 `X-Forwarded-For`，只有直连对端
  落在该列表里时才取最右侧不受信任的一跳。这三项与 `TRUSTED_PROXY_CIDRS` 无关，
  由集群侧注入，公开 chart 默认不写具体网段。公开业务 Ingress 不转发该路径；
  需要单独的 metrics Ingress 时必须同时打开 `metrics.enabled`、
  `metrics.service.enabled`、`metrics.ingress.enabled`，并提供独立的 class 与 host，
  路径类型为 Exact。

API 启动时校验，配置不安全时拒绝启动：

- `AUTH_REQUIRED=true` 但 `TRUSTED_PROXY_CIDRS` 为空或含非法 CIDR；
- `AUTH_REQUIRED=false` 但 `APP_ENV` 不是 `local` / `dev`（`APP_ENV` 缺失按 release 处理）。

### 登录与退出入口

- 登录：`GET <PUBLIC_BASE_URL>/auth/login` → Hydra 授权码 + PKCE → `<前缀>/auth/callback`。
  前端在 `/api/v1/me` 401 时优先采用响应体 `detail.loginUrl`，缺省回退
  `<应用前缀>/auth/login`；不再依赖 oauth2-proxy 的 `/oauth2/start`。
- 退出：`POST <应用前缀>/auth/logout` 只销毁本应用业务会话，不调用上游 end_session。

### 网关层配置（infra 职责）

1. Traefik 剥离客户端自带的 `X-HR-Actor*` 头（身份头路径已退役，剥离保留为纵深防御）。
2. 网关不再跑登录代理、不再注入身份头；`<应用前缀>/auth/*` 直接路由到 API。
3. 直连 API 的 Traefik 所在 Pod 网段（k3s `10.42.0.0/16`）已写入 release values 的
   `TRUSTED_PROXY_CIDRS`，`AUTH_REQUIRED="true"` 同样写在 release values 中。

### 验证

```bash
curl -i http://<host>/hr-certflow/api/v1/me
# 预期：401，body 为 {"detail":{"code":"UNAUTHENTICATED","loginUrl":"/hr-certflow/auth/login"}}

curl -i http://<host>/hr-certflow/auth/login
# 预期：302 到 Hydra 的 /oauth2/auth（带 state / nonce / PKCE）
```

## Dependabot During Release Work

Dependency PRs are handled separately from environment promotion. Runtime baseline changes must stay aligned with `docs/engineering-baseline.md`.

Rules:

- Do not merge a dependency PR into an active rollout recovery unless it fixes that rollout.
- Docker base images stay on Node.js 24 and Python 3.12.x until the baseline is deliberately changed.
- Nginx patch/minor base image updates may be merged after CI is green and deployment smoke is not already investigating another change.
- Re-run dev promotion after merging any dependency PR that changes build/runtime images.
