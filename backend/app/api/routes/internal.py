from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import time
from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse, PlainTextResponse
from starlette.concurrency import run_in_threadpool

from app.core.config import Settings, get_settings
from app.services.scheduler_job_trigger import (
    CertificateExpiryScanTriggerService,
    TriggerRequest,
    TriggerResult,
)

logger = logging.getLogger(__name__)

router = APIRouter()

# Managed k3s CronJob internal trigger (Item #318).
# The endpoint is reachable only through the cluster-internal API Service;
# Traefik Ingress never forwards /_internal paths to the API Service.
TRIGGER_PATH = "/_internal/scheduler/certificate-expiry-scan/trigger"
INTERNAL_TOKEN_AUTH_PATHS = frozenset({TRIGGER_PATH})
MAX_TRIGGER_BODY_BYTES = 64 * 1024

_RUN_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,128}$")
_IDEMPOTENCY_KEY_RE = re.compile(r"^[A-Za-z0-9._:-]{1,250}$")
_DNS_LABEL_RE = re.compile(r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?$")

# Kubernetes 探针专用健康端点。
# 设计约束:
# - 必须精确绕过 RequestContextMiddleware 的 auth_required 判断(见 main.py),
#   否则 AUTH_REQUIRED=true 时 kubelet probe 无 X-HR-Actor 会 401, Pod 无法 Ready。
# - 不返回任何敏感信息(无 DB/Redis/OSS/Casdoor 凭据,无业务状态)。
# - 不复用 /api/v1/health: 该端点在 release 下必须继续受 AUTH_REQUIRED 保护,
#   用于验证认证链路;探针走独立的 /_internal/healthz。
# - 仅证明进程存活、能响应 HTTP,不代表下游依赖可用。


@router.get(
    "/_internal/healthz",
    response_class=PlainTextResponse,
    status_code=204,
)
def healthz() -> Response:
    """进程存活探针。返回 204 No Content,无 body。"""
    return Response(status_code=204)


def _normalized_headers(headers: Mapping[str, str]) -> dict[str, str]:
    return {str(key).lower(): str(value) for key, value in headers.items()}


def _first_header(headers: Mapping[str, str], *names: str) -> str | None:
    for name in names:
        value = headers.get(name.lower())
        if value is not None:
            trimmed = value.strip()
            if trimmed:
                return trimmed
    return None


def _authorized(headers: Mapping[str, str], settings: Settings) -> bool:
    expected = (settings.company_scheduler_trigger_token or "").strip()
    if not expected:
        return False
    raw = _normalized_headers(headers).get("authorization")
    if not raw or not raw.startswith("Bearer "):
        return False
    presented = raw[len("Bearer ") :].strip()
    if not presented:
        return False
    return hmac.compare_digest(expected.encode("utf-8"), presented.encode("utf-8"))


def _valid_dns_label(value: str, *, max_length: int = 63) -> bool:
    return 1 <= len(value) <= max_length and _DNS_LABEL_RE.fullmatch(value) is not None


def validate_trigger_headers(
    raw_headers: Mapping[str, str],
    *,
    settings: Settings,
) -> tuple[TriggerRequest | None, str | None]:
    headers = _normalized_headers(raw_headers)
    content_type = _first_header(headers, "content-type")
    if not content_type or content_type.split(";", 1)[0].strip().lower() != "application/json":
        return None, "INVALID_CONTENT_TYPE"

    run_id = _first_header(headers, "x-job-run-id")
    if not run_id or not _RUN_ID_RE.fullmatch(run_id):
        return None, "INVALID_RUN_ID"

    idempotency_key = _first_header(headers, "x-idempotency-key", "x-job-idempotency-key")
    cronjob_name = _first_header(headers, "x-cronjob-name", "x-job-name")
    trigger_type = _first_header(headers, "x-trigger-type", "x-job-trigger-type")
    scheduled_at_raw = _first_header(headers, "x-scheduled-at", "x-job-scheduled-at")
    request_id = _first_header(headers, "x-request-id")

    expected_job_name = (settings.company_scheduler_job_name or "").strip()
    if not cronjob_name or not expected_job_name:
        return None, "INVALID_CRONJOB_NAME"
    parts = cronjob_name.split("/")
    if len(parts) != 2:
        return None, "INVALID_CRONJOB_NAME"
    namespace, job_name = parts
    if (
        not _valid_dns_label(namespace)
        or not _valid_dns_label(job_name)
        or job_name != expected_job_name
    ):
        return None, "INVALID_CRONJOB_NAME"
    expected_namespace = (settings.pod_namespace or "").strip()
    expected_env = "release" if settings.app_env == "release" else "dev"
    if expected_namespace:
        if namespace != expected_namespace:
            return None, "CRONJOB_ENV_MISMATCH"
    elif not namespace.endswith(f"-{expected_env}"):
        return None, "CRONJOB_ENV_MISMATCH"

    if trigger_type not in {"scheduled", "manual"}:
        return None, "INVALID_TRIGGER_TYPE"
    if not idempotency_key or not _IDEMPOTENCY_KEY_RE.fullmatch(idempotency_key):
        return None, "INVALID_IDEMPOTENCY_KEY"
    prefix = f"{job_name}:"
    if not idempotency_key.startswith(prefix):
        return None, "INVALID_IDEMPOTENCY_KEY"
    suffix = idempotency_key[len(prefix) :]
    if trigger_type == "scheduled":
        if not suffix.isdigit():
            return None, "INVALID_IDEMPOTENCY_KEY"
    elif not suffix.startswith("manual:") or len(suffix) <= len("manual:"):
        return None, "INVALID_IDEMPOTENCY_KEY"

    if not scheduled_at_raw:
        return None, "INVALID_SCHEDULED_AT"
    try:
        parsed = datetime.fromisoformat(scheduled_at_raw.replace("Z", "+00:00"))
    except ValueError:
        return None, "INVALID_SCHEDULED_AT"
    if parsed.tzinfo is None:
        return None, "INVALID_SCHEDULED_AT"
    scheduled_at = parsed.astimezone(UTC)

    if request_id is not None and not _RUN_ID_RE.fullmatch(request_id):
        return None, "INVALID_REQUEST_ID"

    return (
        TriggerRequest(
            run_id=run_id,
            idempotency_key=idempotency_key,
            cronjob_name=cronjob_name,
            trigger_type=trigger_type,
            scheduled_at=scheduled_at,
        ),
        None,
    )


def _log_json(payload: dict[str, Any]) -> None:
    logger.info(json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str))


def _log_rejected(error_code: str, http_status: int, *, run_id: str | None = None) -> None:
    payload: dict[str, Any] = {
        "ts": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "level": "WARN",
        "service": "hr-certflow",
        "event": "trigger.rejected",
        "http_status": http_status,
        "error_code": error_code,
    }
    if run_id:
        payload["run_id"] = run_id
    _log_json(payload)


def _log_result(
    trigger_request: TriggerRequest,
    result: TriggerResult,
    *,
    elapsed_ms: int,
) -> None:
    namespace, _, job_name = trigger_request.cronjob_name.partition("/")
    _log_json(
        {
            "ts": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            "level": "INFO" if result.http_status < 400 and result.status != "FAILED" else "ERROR",
            "service": "hr-certflow",
            "event": "trigger.result",
            "job": job_name,
            "namespace": namespace,
            "run_id": result.run_id,
            "idempotency_key": trigger_request.idempotency_key,
            "trigger_type": trigger_request.trigger_type,
            "attempt": result.attempt,
            "http_status": result.http_status,
            "status": result.status,
            "duration_ms": elapsed_ms,
            "error_code": result.error_code,
        }
    )


def build_trigger_service(settings: Settings) -> CertificateExpiryScanTriggerService:
    return CertificateExpiryScanTriggerService(settings)


@router.post(TRIGGER_PATH, include_in_schema=False)
async def trigger_certificate_expiry_scan(request: Request) -> Response:
    settings = get_settings()
    started = time.monotonic()
    if not _authorized(request.headers, settings):
        _log_rejected("UNAUTHENTICATED", 401)
        return Response(status_code=401, headers={"Cache-Control": "no-store"})

    declared_length = request.headers.get("content-length")
    if declared_length and declared_length.strip().isdigit():
        if int(declared_length.strip()) > MAX_TRIGGER_BODY_BYTES:
            _log_rejected("BODY_TOO_LARGE", 400)
            return Response(status_code=400, headers={"Cache-Control": "no-store"})
    body = await request.body()
    if len(body) > MAX_TRIGGER_BODY_BYTES:
        _log_rejected("BODY_TOO_LARGE", 400)
        return Response(status_code=400, headers={"Cache-Control": "no-store"})

    trigger_request, error_code = validate_trigger_headers(request.headers, settings=settings)
    if trigger_request is None:
        _log_rejected(error_code or "INVALID_REQUEST", 400)
        return Response(status_code=400, headers={"Cache-Control": "no-store"})
    trigger_request = replace(trigger_request, body_digest=hashlib.sha256(body).hexdigest())

    try:
        service = build_trigger_service(settings)
        result = await run_in_threadpool(service.trigger, trigger_request)
    except Exception:
        elapsed_ms = max(0, int((time.monotonic() - started) * 1000))
        _log_rejected("INTERNAL_ERROR", 500, run_id=trigger_request.run_id)
        return JSONResponse(
            status_code=500,
            content={
                "run_id": trigger_request.run_id,
                "status": "FAILED",
                "duration_ms": elapsed_ms,
                "error_code": "INTERNAL_ERROR",
            },
            headers={"Cache-Control": "no-store"},
        )

    elapsed_ms = max(0, int((time.monotonic() - started) * 1000))
    _log_result(trigger_request, result, elapsed_ms=elapsed_ms)
    response_headers = {"Cache-Control": "no-store"}
    if result.http_status == 202:
        response_headers["Location"] = f"/runs/{result.run_id}"
    return JSONResponse(
        status_code=result.http_status,
        content=result.body,
        headers=response_headers,
    )
