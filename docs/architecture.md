# HR CertFlow Architecture

## Final Decision

Build an HR certificate business management system, not a Paperless clone and not a RAG system.

```text
Ant Design Pro
    -> FastAPI
    -> PostgreSQL + Redis
    -> S3-compatible object storage
    -> Dify multimodal workflow
    -> Celery Beat / optional n8n / optional Temporal
    -> WeCom / Feishu / DingTalk / email
```

## Technology Stack

| Layer | MVP Choice | Boundary |
| --- | --- | --- |
| Frontend | Ant Design Pro / Umi Max on Node.js 24 LTS + TypeScript 6.x | HR CRUD, upload review, reminders, audit views |
| Backend | FastAPI on Python 3.12+ with uv / ruff / ty / pytest | business state, RBAC, validation, Dify calls, notifications |
| Database | PostgreSQL | only source of business truth |
| Cache/queue | Redis | Celery broker, locks, idempotency, temporary state |
| Files | Alibaba Cloud OSS through the S3-compatible API | certificate originals, PDFs, thumbnails, AI raw snapshots |
| AI | Shared Dify workflow center + multimodal model | image/PDF to structured JSON candidates |
| Scheduler | Celery + Celery Beat | expiry scans, retryable notification jobs |
| Notifications | WeCom / Feishu / DingTalk / email | HR-first notification route |

See [engineering-baseline.md](engineering-baseline.md) for the runtime and validation tooling baseline. `antd` is not the expected blocker for Node.js 24 LTS or TypeScript 6.x; validate compatibility through Umi Max build and lint output.

See [delivery-north-star.md](delivery-north-star.md) for the delivery-grade product target and near-term implementation priorities.

## Component Boundaries

### FastAPI

FastAPI is the system brain. It owns:

- employees
- certificate types
- certificate records
- document versions
- AI review status
- reminder task state
- HR feedback
- audit logs

It must not delegate business state to Dify, Paperless, n8n, or RAGFlow.

### Identity And Access (jxccs-access)

启用 `APP_ID` 时（local / dev / release），后端挂载 `jxccs-access` SDK 的 `/auth/*` BFF
（登录、回调、登出、`/auth/me`）与会话/CSRF 中间件。release 已从 oauth2-proxy +
身份头的过渡方案切到应用自有 OIDC（Hydra + Authorization Center），dev 与 release
共用同一份前端镜像。前端在 `/me` 401 时优先采用响应体 `detail.loginUrl` 跳转登录，
没有该字段时回退 `<应用前缀>/auth/login`；不再写死 `/oauth2/start`。

- **业务 PEP**：按 `authz/authorization-manifest.json`（v1.3.0）与
  `backend/app/api/access.py` 覆盖 9 类业务资源与 12 个业务权限点（另含应用入口
  `app.view`/`app.enter`）：
  - 证书域：证书台账读操作（list/page/export/trace）挂 `certificate.view`（资源
    `certificate`）；证书台账写操作与文档台账/上传意向/上传确认/异步识别/状态查询、
    复核列表/trace/approve/reject 挂 `certificate.manage`。其中集合操作使用
    `certificate/collection`，单文档使用资源类型 `certificate_document`，单复核任务
    使用资源类型 `review_task`，单证书使用 `certificate`。
  - 其余 6 个业务域：人员档案（`employee.view` / `employee.manage`，导出含 PII 从
    manage）、证书类型（`certificate_type.view` / `certificate_type.manage`）、
    提醒策略与任务（`reminder.view` / `reminder.manage`）、统计报表（`report.view` /
    `report.manage`）、工作台看板（`dashboard.view`）、审计日志（`audit.view`）。
  授权中心显式 deny、撤权和资源 scope 由 SDK 每次请求实时判定。
- **请求关联 ID（G-HR-07）**：PEP 调用授权中心时，把本次请求认定的请求 ID 作为
  授权中心 `requestId` 透传，用来把应用日志、审计与授权中心的判定记录、403/503
  里的 `requestId` 对上。请求 ID 只做关联、不参与判定；响应头 `X-Request-ID`、
  审计日志 `request_id` 与授权中心 `requestId` 始终是同一个值。
  - 入站 `X-Request-ID` 去掉首尾空白后为 1..128 个可打印字符时沿用；缺失、空白、
    超长或含控制字符时换成服务端生成的 UUID。`audit_log.request_id` 是
    VARCHAR(128)，原样落库会让带审计的写请求失败，所以非法值不回显、不落库、不转发。
- **退出**：`POST /auth/logout` 只销毁本应用业务会话（服务端 session 记录删除 +
  清 Cookie），不调用 Casdoor/省平台的 end_session，不影响上游会话与其他应用。
  前端在右上角提供「退出」入口（dev 与 release 前缀，以及本地直连根路径），退出后
  回到应用首页并展示「未登录 + 登录」。
- **Principal.source 口径**：随上游 `issuer-neutral-source`，真实会话的 `source` 为
  中性标签 `oidc`（issuer 身份在 `issuer_key` 里），`mock` 仅表示模拟身份会话。
  历史存量里的 `casdoor` 值读回时按 `oidc` 解析，无需重新登录；#42 曾临时打在
  vendor 上的 `source=issuer_key` 补丁已随 vendor 刷新移除。
- **读不出来的存量会话**：SDK 严格校验存量会话里的主体，格式不再被识别（例如上面
  那份补丁写入的会话）时读回会抛错。接线处把这类会话按未登录处理：删除记录、清
  Cookie、用户重新登录，不会让带该 Cookie 的每个请求（含登录）都 500。

### Frontend 渲染兜底

`layout.childrenRender` 外挂全局鉴权闸门（`components/AuthGate.tsx`，判定收敛在
`utils/authGate.ts`）：`/me` 未返回前只渲染加载态、不挂载业务页面，工作台等页面不会
在鉴权完成前抢跑发出首包请求；401 时卸载业务页面并保持「正在跳转登录…」加载态，
静默 SSO 往返全程不闪「登录已失效」；只有无法自动跳转（刚主动退出命中防循环标记、
当前前缀没有登录入口）才展示手动登录兜底。
登录跳转由 `utils/loginRedirect.ts` 的 `redirectToLoginOnce` 唯一执行，sessionStorage
里的防重入标记保证并发多个 401 只导航一次，`/me` 成功后清标记、下次真正过期时仍可再跳。
请求层 `errorConfig.errorHandler` 与各业务页面 catch 统一用 `utils/apiErrors.ts` 的
`isAuthError` 识别 401 / `UNAUTHENTICATED` / `SESSION_EXPIRED`：这类错误不进入页面错误态
（不渲染红框、不弹业务提示），工作台/报表保留已有数据，列表页只是不展示登录错误，
跳转由上面的闸门统一负责。其他接口错误的展示文案一律过 `apiErrorMessage`：后端业务
错误（字符串 `detail`）原样展示，授权中心结构化错误 `{detail:{code}}` 按既定 code
映射中文提示（403 `FORBIDDEN` →「没有执行此操作的权限，请联系管理员授权。」），
未知 code 与 axios 机械文案（"Request failed with status code N"、"Network Error"）
统一退回调用方的中文兜底——页面不得把这类英文噪音直接渲染给用户。CSV 导出等 blob
请求的错误体先经 `normalizeBlobError` 解码 JSON，否则 `detail` 读不到、映射失效。
不走 `apiErrorMessage` 的只有三类非接口错误文案：表单解析/组装的客户端校验（如提醒
策略天数文本）、ErrorBoundary 兜底、以及响应形状校验（工作台收到形状异常的 summary
时展示固定中文「数据格式异常」提示，与接口报错文案分开）。

`rootContainer` 最外层挂轻量 `ErrorBoundary`：任何页面组件在 render/lifecycle 抛错时
展示错误页与「重试」按钮，而不是让 React 卸载整棵树留下白屏。工作台 `/dashboard/summary`
的响应先经 `normalizeDashboardSummary` 收敛（空 body、HTML 兜底页、缺字段、字段类型
不对都退回空数据结构），渲染层不再直接解引用接口返回值。

### Frontend 错误监控（GlitchTip，可选）

前端可选接入内网 GlitchTip（Sentry 协议）错误监控，严格按「运行时注入、公仓零泄漏」：
镜像内 `glitchtip-config.js` 只是空占位文件（`window.__GLITCHTIP_CONFIG__ = {}`），
公仓源码、默认值与文档中绝不出现真实 DSN 或内网地址；dev 与 release 共用同一份 web
镜像，启用与否完全由部署侧 ConfigMap 以 subPath 覆盖该文件决定。入口 `app.tsx` 在渲染
前最早期调用 `utils/glitchtip.ts` 的 `initGlitchtip`：DSN 为空时静默返回、不加载 sdk；
非空时才动态 `import('@sentry/browser')` 初始化，sdk 加载失败也只记日志、绝不影响应用。
`environment` 优先取注入值，缺省按应用前缀推断（`/hr-certflow-dev` → dev，
`/hr-certflow` → release）。`release` 同理优先显式注入值（任何非空白标量，含 `0`），
但解析发生在 chart 侧：留空时渲染自动回退为当前 web 镜像 tag（`images.web.tag`），
发版流水线只需更新镜像 tag，错误事件即按镜像版本聚合，无需手工同步 Argo 参数；
回退值是 chart 默认占位 `latest` 或空串时 release 字段整体省略，避免事件聚到伪版本。
HR 系统含员工 PII，脱敏是硬约束：`sendDefaultPii: false`、
不接 Session Replay；`beforeSend` 删除事件 `user` 与请求头 Authorization/Cookie、
抹掉 URL 与 breadcrumb 中的 `token|ticket|code|ssotoken` 参数值、递归脱敏请求体与
extra/contexts 中的敏感键（密码、证件号、手机号、文件内容等）；401/会话失效属正常
登录跳转流程（鉴权闸门已接管），这类事件直接丢弃不上报，避免监控被登录噪声淹没。
`ErrorBoundary.componentDidCatch` 另把渲染崩溃连同 componentStack 手动上报：sdk 动态
加载完成前到达的上报先入有界缓冲区，加载完成后按原顺序补发，首屏白屏路径不会因
sdk 加载时序而丢失；从未初始化时整体 no-op。chart 侧 subPath 挂载不随 ConfigMap
热更新，web Deployment pod 模板带内容校验和 annotation，配置变化即触发滚动更新。

### Frontend 反馈小组件运行时挂载（可选，Item #137）

公共反馈小组件沿用与 GlitchTip 完全一致的「运行时注入、公仓零泄漏」机制：镜像内
`feedback-config.js` 只是空占位（`window.__FEEDBACK_CONFIG__ = {}`），由
`headScripts` 在主 bundle 之前加载；启用时部署侧用 ConfigMap 以 subPath 覆盖该文件，
注入 `{ feedbackWidgetUrl, feedbackAppId }`。入口 `app.tsx` 调用
`utils/feedbackWidget.ts` 的 `initFeedbackWidgetRuntime`：

- 地址为空/空白：直接返回，零 DOM 改动、零网络请求、零排障缓冲；
- 地址安全校验：只允许以单个 `/` 开头的站内相对路径或 http/https 绝对地址，
  `javascript:`、`data:`、协议相对 `//host`、`/\host`、带凭据 URL 一律拒绝；
- 幂等挂载：已存在 `script[data-feedback-widget="true"]` 时不再插入，HMR 或重复
  调用都不会产生多个 `<script>`；插入的脚本带 `async defer` 与 `data-app` 属性。

启用时暴露只读排障上下文 `window.__FEEDBACK_CONTEXT__`，只含三项非敏感能力：
`appId`、`getLastErrorId()`（最近一次 GlitchTip 上报的 eventId，未启用或无错误为
`null`，由 `utils/glitchtip.ts` 记录 `captureException` 返回值）、
`getRecentTraces()`（响应拦截器旁路记录的最近 5 条 `{ path, status, traceId,
timestamp }` 环形缓冲）。记录只读取响应 URL 与 `traceparent` / `x-trace-id` 响应头，
路径先剔除 origin/query/hash，绝不记录请求体、响应体、请求头凭据或任何 token。
chart 侧同样用 checksum annotation 捕获 url/appId 变化并滚动更新 web Pod。

### Dify

Dify is the shared AI workflow center for the MVP and near-term platform
standard. It only extracts structured candidates from a certificate file.

Input:

```text
certificate image / PDF / file URL
```

Output (normalized by `backend/app/services/dify.py` into `certificates[]` + document metadata; single-certificate flat fields remain accepted for backward compatibility):

```text
certificates[]:
  holder_name
  certificate_name
  certificate_no
  issuing_authority
  issue_date
  valid_from
  valid_to
  review_date
raw_text
suspicious_points
model_name
confidence
```

Dify does not own employee matching, de-duplication, state transitions, reminders, or audit logs.

Workflow definitions should be exported as Dify DSL/YAML and reviewed in Git so
developer agents can modify AI flows through normal code-review and promotion
paths. Different software projects should be separated by Dify workspace or
project account, app, and API key.

### PostgreSQL

PostgreSQL stores the canonical business data:

- `employee`
- `certificate_type`
- `employee_certificate`
- `certificate_document`
- `ai_extraction_result`
- `review_task`
- `reminder_policy`
- `reminder_task`
- `reminder_event`
- `feedback`
- `audit_log`
- `scheduler_job_run` (idempotency & execution ledger for the optional managed k3s CronJob trigger, Alembic `0010`)

New certificates do not overwrite old certificates. The old record moves to `REPLACED`, `EXPIRED`, or `ARCHIVED`; the new record is inserted as the current active record.

### Object Storage

The first production object storage target is Alibaba Cloud OSS using the
S3-compatible API. Store:

- certificate images
- PDFs
- thumbnails
- raw Dify response snapshots

OSS is the durable cold tier. Pod-local storage may only be used as a TTL cache
for thumbnails, previews, or temporary downloads. Cache entries must be safe to
delete and recoverable from OSS. Do not deploy a local S3 service in shared-k3s
as the primary certificate file store.

### Paperless-ngx

Paperless-ngx is optional phase-two archive infrastructure. If added, the business system still stores files first, completes AI extraction and HR review, then asynchronously syncs a copy to Paperless and stores `paperless_document_id`.

### RAGFlow

RAGFlow is optional phase-three knowledge infrastructure for policy Q&A, training material Q&A, legal/regulatory search, certification standards, and complex document retrieval. It is not part of fixed-field certificate extraction.

### Observability (opt-in OpenTelemetry tracing)

Tracing is strictly opt-in (`OTEL_ENABLED=false` by default). It also needs an
OTLP endpoint (`OTEL_EXPORTER_OTLP_ENDPOINT`, or the full
`OTEL_EXPORTER_OTLP_TRACES_ENDPOINT`); otherwise the process stays in a no-op
state and opens no outbound connection. The application propagates W3C
`traceparent` from FastAPI through Redis/Celery to the worker and its
PostgreSQL/Dify/object-storage/notification calls. A gateway such as Traefik
joins that trace only when it is separately configured to emit `traceparent`.

- Service names default to `hr-certflow-api`, `hr-certflow-worker`, and
  `hr-certflow-beat`; `OTEL_SERVICE_NAME` overrides them per process.
- Celery prefork is fork-safe: the API process only instruments the producer
  side of `CeleryInstrumentor`, while each worker child creates its provider in
  `worker_process_init` and shuts it down in `worker_process_shutdown`. Beat
  initialises on `beat_init` and registers a bounded 2s flush for its own
  `atexit` (Celery exposes no `beat_shutdown` signal). The SDK's 30s `atexit`
  hook is disabled and every shutdown path is bounded.
- HR employee data is strongly sensitive. The exporter drops request/response
  bodies, every header (including `Authorization`, `Cookie`, `Location`),
  query/fragment, exception events, and SQL bind parameters; server spans drop
  URL/path attributes and keep only `http.route` as the route template (method
  and status remain); outbound URL paths keep only known static segments;
  Redis statements collapse to the command word; and Celery arguments/results
  are never recorded. `OTEL_RESOURCE_ATTRIBUTES` is filtered to well-known
  telemetry/identity keys. A malformed span is skipped instead of failing the
  whole batch, so 302 redirect spans still export.
- Logs append `trace_id=`/`span_id=` only inside a valid span, and the request
  duration Histogram carries a Prometheus exemplar only for sampled traces.
- The Helm chart exposes `otel.enabled`, `otel.otlpEndpoint`, and per-component
  service names. Public defaults emit no `OTEL_*` variables; deployment-side
  private overlays provide the collector address.

## Core Flows

### Certificate Upload And Recognition

```text
HR uploads certificate image/PDF
    -> FastAPI creates upload intent (PENDING_UPLOAD)
    -> browser PUTs file directly to S3-compatible object storage
    -> FastAPI confirms upload (HEAD + size/type/SHA256 -> UPLOADED)
    -> FastAPI dispatches async recognition (POST /documents/{id}/recognize-async -> PARSING)
    -> Celery worker invokes Dify workflow and archives raw response snapshot to OSS
    -> FastAPI normalizes output into bounded certificates[] schema and creates ReviewTask
    -> document moves to PENDING_REVIEW (or FAILED with failure_reason on gate/extraction error)
    -> HR reviews and confirms (POST /reviews/{id}/approve with optimistic concurrency check)
    -> FastAPI creates employee_certificate(s), derives ACTIVE/EXPIRING/EXPIRED status, and replaces older active records
```

AI results are prefill data only. HR review creates the formal certificate record.

Validation must check:

- holder name against employees
- certificate name against certificate types
- duplicate certificate numbers
- expiry date after issue date
- missing critical dates
- suspicious duplicate upload
- certificate types requiring mandatory review

### Expiry Reminder

```text
certificate approaches expiry
    -> system reminds HR
    -> HR handles employee communication or offline processing
    -> HR records feedback
    -> no follow-up after N days
    -> second reminder to HR
    -> still unresolved
    -> escalate to HR supervisor / risk ledger
```

Employees can be optional recipients, but HR is the default owner.

## State Machines

Certificate states:

```text
DRAFT
PENDING_REVIEW
ACTIVE
EXPIRING
EXPIRED
REPLACED
ARCHIVED
```

Reminder task states:

```text
PENDING
FIRST_SENT
WAITING_FEEDBACK
SECOND_SENT
ESCALATED
RESOLVED
CLOSED
```

## Phases

### Phase 1: MVP

- Ant Design Pro
- FastAPI
- PostgreSQL
- Redis
- S3-compatible object storage
- shared Dify workflow center
- Celery + Celery Beat
- HR-first notifications

### Phase 2: Archive And Visual Orchestration

- Paperless-ngx for archive/OCR/full-text search
- n8n for visual reminder orchestration when needed

### Phase 3: Durable Workflows And Knowledge Base

- Temporal for long lifecycle reminder workflows
- RAGFlow for policy/training/standards knowledge Q&A
