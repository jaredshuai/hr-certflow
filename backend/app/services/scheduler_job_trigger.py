from __future__ import annotations

import json
import logging
import re
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from app.core.config import Settings
from app.services.scheduler_job_runs import (
    RunIdConflictError,
    SchedulerJobRunStore,
    SchedulerRunRow,
)

logger = logging.getLogger(__name__)

SYSTEM_NAME = "hr-certflow"
DEFAULT_JOB_NAME = "hr-certflow-certificate-expiry-scan"
MAX_ERROR_MESSAGE_LENGTH = 2000
_SAFE_ERROR_CODE = re.compile(r"^[A-Z][A-Z0-9_]{2,63}$")


@dataclass(frozen=True)
class TriggerRequest:
    run_id: str
    idempotency_key: str
    cronjob_name: str
    trigger_type: str
    scheduled_at: datetime
    body_digest: str | None = None

    @property
    def namespace(self) -> str:
        return self.cronjob_name.split("/", 1)[0] if "/" in self.cronjob_name else ""


@dataclass
class TriggerResult:
    http_status: int
    body: dict[str, Any]
    status: str
    run_id: str
    error_code: str | None = None
    duration_ms: int = 0
    attempt: int = 0
    executed: bool = False
    summary: dict[str, Any] = field(default_factory=dict)


@dataclass
class _Outcome:
    ok: bool
    summary: dict[str, Any]
    error_code: str | None = None
    error_message: str | None = None


def _default_execute_fn() -> dict[str, int]:
    from app.tasks.reminders import run_certificate_expiry_scan

    return run_certificate_expiry_scan()


def _sanitize_error_code(value: str | None) -> str:
    if value and _SAFE_ERROR_CODE.fullmatch(value.strip()):
        return value.strip()
    return "UNKNOWN_ERROR"


def _truncate_message(value: str | None) -> str | None:
    if value is None:
        return None
    return value[:MAX_ERROR_MESSAGE_LENGTH]


def _json_line(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str)


class CertificateExpiryScanTriggerService:
    """Single-flight coordinator and ledger for the daily certificate expiry scan.

    Mirrors the managed CronJob contract: same idempotency key terminal replay
    never re-executes, a leftover PENDING row is claimable by the same key,
    a concurrent or same-key RUNNING hit returns 202 SKIPPED, and the lease is
    renewed while the scan runs. finish verifies its UPDATE row count and never
    reports success when the row was not updated.
    """

    def __init__(
        self,
        settings: Settings,
        *,
        store: Any | None = None,
        execute_fn: Callable[[], dict[str, int]] | None = None,
        clock: Callable[[], datetime] | None = None,
        lease_seconds: float = 900.0,
        lease_renew_interval_seconds: float = 300.0,
        execution_timeout_seconds: float = 60.0,
    ) -> None:
        self.settings = settings
        job_name = (settings.company_scheduler_job_name or "").strip()
        self.job_name = job_name or DEFAULT_JOB_NAME
        self.environment = "release" if settings.app_env == "release" else "dev"
        self.store: SchedulerJobRunStore = store or SchedulerJobRunStore()
        self.execute_fn = execute_fn or _default_execute_fn
        self._clock = clock or (lambda: datetime.now(UTC))
        self.lease_seconds = max(1.0, float(lease_seconds))
        self.lease_renew_interval_seconds = max(0.0, float(lease_renew_interval_seconds))
        self.execution_timeout_seconds = max(1.0, float(execution_timeout_seconds))
        self.lease_owner = f"hr-certflow-api-{uuid.uuid4().hex[:8]}"
        self._execution_lock = threading.Lock()

    def _now(self) -> datetime:
        now = self._clock()
        return now if now.tzinfo is not None else now.replace(tzinfo=UTC)

    def trigger(self, request: TriggerRequest) -> TriggerResult:
        row = self.store.find_by_key(self.job_name, request.idempotency_key)
        created = False
        if row is None:
            try:
                row, created = self.store.insert_pending(
                    self.job_name,
                    SYSTEM_NAME,
                    self.environment,
                    request.trigger_type,
                    request.idempotency_key,
                    request.run_id,
                    request.scheduled_at,
                    request.body_digest,
                    self._now(),
                )
            except RunIdConflictError:
                return self._result(
                    500, request.run_id, "FAILED", 0, 0, "RUN_ID_CONFLICT", None, False
                )
            if row is None:
                row = self.store.find_by_key(self.job_name, request.idempotency_key)
                if row is None:
                    return self._result(
                        500,
                        request.run_id,
                        "FAILED",
                        0,
                        0,
                        "JOB_LEDGER_UNAVAILABLE",
                        None,
                        False,
                    )
                created = False
        if (
            request.body_digest is not None
            and row.request_digest is not None
            and request.body_digest != row.request_digest
        ):
            return self._result(
                409,
                row.run_id,
                "FAILED",
                row.duration_ms or 0,
                row.attempt,
                "IDEMPOTENCY_KEY_CONFLICT",
                None,
                False,
            )
        if not created:
            if row.status == "PENDING":
                return self._claim_and_execute(row, request)
            return self._replay(row)
        return self._claim_and_execute(row, request)

    def _replay(self, row: SchedulerRunRow) -> TriggerResult:
        duration = row.duration_ms or 0
        if row.status == "RUNNING":
            return self._result(
                202, row.run_id, "SKIPPED", duration, row.attempt, "ALREADY_RUNNING", None, False
            )
        if row.status == "SKIPPED":
            return self._result(
                202,
                row.run_id,
                "SKIPPED",
                duration,
                row.attempt,
                row.error_code or "ALREADY_RUNNING",
                None,
                False,
            )
        if row.status == "PENDING":
            return self._result(
                500, row.run_id, "FAILED", duration, row.attempt, "JOB_STATE_CONFLICT", None, False
            )
        summary = row.summary or None
        return self._result(
            200, row.run_id, row.status, duration, row.attempt, row.error_code, summary, False
        )

    def _skip_because_already_running(self, row: SchedulerRunRow) -> TriggerResult:
        running = self.store.find_running(self.job_name)
        if running is None:
            return self._result(
                500,
                row.run_id,
                "FAILED",
                0,
                row.attempt,
                "JOB_STATE_CONFLICT",
                None,
                False,
            )
        skipped = self.store.mark_skipped(
            row.id,
            self._now(),
            "ALREADY_RUNNING",
            "another run is RUNNING for this job",
        )
        if skipped == 0:
            return self._result(
                500,
                row.run_id,
                "FAILED",
                0,
                row.attempt,
                "JOB_STATE_CONFLICT",
                None,
                False,
            )
        return self._result(
            202, running.run_id, "SKIPPED", 0, 0, "ALREADY_RUNNING", None, False
        )

    def _claim_and_execute(self, row: SchedulerRunRow, request: TriggerRequest) -> TriggerResult:
        if not self._execution_lock.acquire(blocking=False):
            return self._skip_because_already_running(row)
        try:
            now = self._now()
            self.store.recover_expired_leases(now)
            lease_expires_at = now + timedelta(seconds=self.lease_seconds)
            try:
                claimed = self.store.claim_running(
                    row.id, self.job_name, self.lease_owner, now, lease_expires_at
                )
            except Exception:
                claimed = False
            if not claimed:
                return self._skip_because_already_running(row)

            attempt = row.attempt + 1
            started_ns = time.monotonic()
            outcome = self._execute_with_lease(row)
            duration_ms = max(0, int((time.monotonic() - started_ns) * 1000))
            finished_at = self._now()
            status = "SUCCEEDED" if outcome.ok else "FAILED"
            error_code = None if outcome.ok else _sanitize_error_code(outcome.error_code)
            error_message = (
                None if outcome.ok else _truncate_message(outcome.error_message or error_code)
            )
            http_status = 200 if outcome.ok else 500
            summary = outcome.summary if outcome.ok and isinstance(outcome.summary, dict) else {}
            duration_int = min(duration_ms, 2_147_483_647)
            updated = self.store.finish(
                row.id,
                self.lease_owner,
                status,
                finished_at,
                duration_ms,
                http_status,
                error_code,
                error_message,
                summary,
                finished_at,
            )
            if updated == 0:
                conflict_code = (
                    "LEASE_LOST" if error_code == "LEASE_LOST" else "FINISH_STATE_CONFLICT"
                )
                self._log_finished(
                    request,
                    row.run_id,
                    row.idempotency_key,
                    row.trigger_type,
                    attempt,
                    500,
                    "FAILED",
                    duration_ms,
                    conflict_code,
                    {},
                )
                return self._result(
                    500,
                    row.run_id,
                    "FAILED",
                    duration_int,
                    attempt,
                    conflict_code,
                    None,
                    False,
                )
            self._log_finished(
                request,
                row.run_id,
                row.idempotency_key,
                row.trigger_type,
                attempt,
                http_status,
                status,
                duration_ms,
                error_code,
                summary,
            )
            return self._result(
                http_status,
                row.run_id,
                status,
                duration_int,
                attempt,
                error_code,
                summary or None,
                True,
            )
        finally:
            self._execution_lock.release()

    def _execute_with_lease(self, row: SchedulerRunRow) -> _Outcome:
        lease_lost = threading.Event()
        stop_heartbeat = threading.Event()
        heartbeat: threading.Thread | None = None

        def renew_loop() -> None:
            while not stop_heartbeat.wait(self.lease_renew_interval_seconds):
                now = self._now()
                try:
                    renewed = self.store.renew_lease(
                        row.id,
                        self.lease_owner,
                        now + timedelta(seconds=self.lease_seconds),
                        now,
                    )
                except Exception as exc:
                    logger.warning(
                        _json_line(
                            {
                                "ts": self._now().isoformat(),
                                "level": "WARN",
                                "service": SYSTEM_NAME,
                                "event": "job.lease_renewal_failed",
                                "job": self.job_name,
                                "run_id": row.run_id,
                                "error_code": type(exc).__name__,
                            }
                        )
                    )
                    continue
                if renewed == 0:
                    lease_lost.set()
                    return

        if self.lease_renew_interval_seconds > 0:
            heartbeat = threading.Thread(
                target=renew_loop,
                name="cert-expiry-scan-lease-heartbeat",
                daemon=True,
            )
            heartbeat.start()

        result_box: dict[str, Any] = {}
        error_box: dict[str, BaseException] = {}
        done = threading.Event()

        def run_scan() -> None:
            try:
                result_box["value"] = self.execute_fn()
            except BaseException as exc:  # noqa: BLE001 - isolate worker failure from coordinator
                error_box["error"] = exc
            finally:
                done.set()

        worker = threading.Thread(target=run_scan, name="cert-expiry-scan-run", daemon=True)
        worker.start()
        finished_in_time = done.wait(self.execution_timeout_seconds)
        if not finished_in_time:
            outcome = _Outcome(
                False,
                {},
                "EXECUTION_TIMEOUT",
                "certificate expiry scan exceeded execution timeout",
            )
        elif error_box:
            outcome = _Outcome(
                False,
                {},
                "SCAN_FAILED",
                "certificate expiry scan failed",
            )
        else:
            result = result_box.get("value")
            summary = result if isinstance(result, dict) else {}
            outcome = _Outcome(True, summary)

        stop_heartbeat.set()
        if heartbeat is not None:
            heartbeat.join(timeout=2.0)
        if lease_lost.is_set():
            return _Outcome(
                False,
                {},
                "LEASE_LOST",
                "lease renewal failed while certificate expiry scan was running",
            )
        return outcome

    def _log_finished(
        self,
        request: TriggerRequest,
        run_id: str,
        idempotency_key: str,
        trigger_type: str,
        attempt: int,
        http_status: int,
        status: str,
        duration_ms: int,
        error_code: str | None,
        summary: dict[str, Any],
    ) -> None:
        payload = {
            "ts": self._now().isoformat().replace("+00:00", "Z"),
            "level": "INFO" if status == "SUCCEEDED" else "ERROR",
            "service": SYSTEM_NAME,
            "event": "job.finished",
            "job": self.job_name,
            "namespace": request.namespace,
            "run_id": run_id,
            "idempotency_key": idempotency_key,
            "trigger_type": trigger_type,
            "attempt": attempt,
            "http_status": http_status,
            "status": status,
            "duration_ms": duration_ms,
            "error_code": error_code,
            "summary": summary if isinstance(summary, dict) else {},
        }
        logger.info(_json_line(payload))

    def _result(
        self,
        http_status: int,
        run_id: str,
        status: str,
        duration_ms: int,
        attempt: int,
        error_code: str | None,
        summary: dict[str, Any] | None,
        executed: bool,
    ) -> TriggerResult:
        body: dict[str, Any] = {
            "run_id": run_id,
            "status": status,
            "duration_ms": duration_ms,
        }
        if error_code:
            body["error_code"] = error_code
        if summary:
            body["summary"] = summary
        return TriggerResult(
            http_status=http_status,
            body=body,
            status=status,
            run_id=run_id,
            error_code=error_code,
            duration_ms=duration_ms,
            attempt=attempt,
            executed=executed,
            summary=summary or {},
        )
