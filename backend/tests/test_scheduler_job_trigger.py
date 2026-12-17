"""Contract regression tests for the managed CronJob trigger timings (Item #318).

The default lease must expire inside the ~10s Kubernetes Job retry window while
the 2s heartbeat keeps extending that lease through the 35s execution budget.
"""

from __future__ import annotations

import copy
import hashlib
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Any

from app.core.config import Settings
from app.services.scheduler_job_runs import SchedulerRunRow
from app.services.scheduler_job_trigger import (
    CertificateExpiryScanTriggerService,
    TriggerRequest,
)

JOB = "hr-certflow-certificate-expiry-scan"
NS = "hr-certflow-dev"
CRONJOB = f"{NS}/{JOB}"
DIGEST = hashlib.sha256(b"{}").hexdigest()


class _InMemoryStore:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._rows: dict[int, SchedulerRunRow] = {}
        self.renew_nows: list[datetime] = []
        self.renew_expiries: list[datetime] = []

    def _find(self, job_name: str, idempotency_key: str) -> SchedulerRunRow | None:
        for row in self._rows.values():
            if row.job_name == job_name and row.idempotency_key == idempotency_key:
                return row
        return None

    def find_by_key(self, job_name: str, idempotency_key: str) -> SchedulerRunRow | None:
        with self._lock:
            row = self._find(job_name, idempotency_key)
            return copy.deepcopy(row) if row else None

    def find_running(self, job_name: str) -> SchedulerRunRow | None:
        with self._lock:
            for row in self._rows.values():
                if row.job_name == job_name and row.status == "RUNNING":
                    return copy.deepcopy(row)
            return None

    def insert_pending(
        self,
        job_name: str,
        system_name: str,
        env: str,
        trigger_type: str,
        idempotency_key: str,
        run_id: str,
        scheduled_at: datetime,
        request_digest: str | None,
        now: datetime,
    ) -> tuple[SchedulerRunRow | None, bool]:
        with self._lock:
            existing = self._find(job_name, idempotency_key)
            if existing is not None:
                return copy.deepcopy(existing), False
            row = SchedulerRunRow(
                id=len(self._rows) + 1,
                job_name=job_name,
                system_name=system_name,
                env=env,
                trigger_type=trigger_type,
                idempotency_key=idempotency_key,
                run_id=run_id,
                scheduled_at=scheduled_at,
                status="PENDING",
                attempt=0,
                request_digest=request_digest,
                summary={},
            )
            self._rows[row.id] = row
            return copy.deepcopy(row), True

    def claim_running(
        self,
        row_id: int,
        job_name: str,
        lease_owner: str,
        now: datetime,
        lease_expires_at: datetime,
    ) -> bool:
        with self._lock:
            row = self._rows.get(row_id)
            if row is None or row.status != "PENDING":
                return False
            if any(
                other.id != row_id and other.job_name == job_name and other.status == "RUNNING"
                for other in self._rows.values()
            ):
                return False
            row.status = "RUNNING"
            row.attempt += 1
            row.started_at = now
            row.lease_owner = lease_owner
            row.lease_expires_at = lease_expires_at
            return True

    def mark_skipped(
        self, row_id: int, now: datetime, error_code: str, error_message: str
    ) -> int:
        with self._lock:
            row = self._rows.get(row_id)
            if row is None or row.status != "PENDING":
                return 0
            row.status = "SKIPPED"
            row.error_code = error_code
            row.error_message = error_message
            row.finished_at = now
            return 1

    def renew_lease(
        self, row_id: int, lease_owner: str, lease_expires_at: datetime, now: datetime
    ) -> int:
        with self._lock:
            self.renew_nows.append(now)
            self.renew_expiries.append(lease_expires_at)
            row = self._rows.get(row_id)
            if row is None or row.status != "RUNNING" or row.lease_owner != lease_owner:
                return 0
            row.lease_expires_at = lease_expires_at
            return 1

    def finish(
        self,
        row_id: int,
        lease_owner: str,
        status: str,
        finished_at: datetime,
        duration_ms: int,
        http_status: int,
        error_code: str | None,
        error_message: str | None,
        summary: dict[str, Any],
        now: datetime,
    ) -> int:
        with self._lock:
            row = self._rows.get(row_id)
            if row is None or row.status != "RUNNING" or row.lease_owner != lease_owner:
                return 0
            row.status = status
            row.finished_at = finished_at
            row.duration_ms = duration_ms
            row.http_status = http_status
            row.error_code = error_code
            row.error_message = error_message
            row.summary = dict(summary)
            return 1

    def recover_expired_leases(self, now: datetime) -> int:
        recovered = 0
        with self._lock:
            for row in self._rows.values():
                if row.status == "RUNNING" and (
                    row.lease_expires_at is None or row.lease_expires_at < now
                ):
                    row.status = "FAILED"
                    row.error_code = "LEASE_EXPIRED"
                    row.error_message = "lease expired without heartbeat"
                    row.finished_at = now
                    recovered += 1
        return recovered

    def rows(self) -> list[SchedulerRunRow]:
        with self._lock:
            return [copy.deepcopy(row) for row in self._rows.values()]


def _settings() -> Settings:
    return Settings(app_env="dev", company_scheduler_job_name=JOB)


def _request() -> TriggerRequest:
    return TriggerRequest(
        run_id="run-contract-0001",
        idempotency_key=f"{JOB}:1735689600",
        cronjob_name=CRONJOB,
        trigger_type="scheduled",
        scheduled_at=datetime(2026, 1, 1, tzinfo=UTC),
        body_digest=DIGEST,
    )


def _execute_success() -> dict[str, int]:
    return {"status_changed": 0, "created": 0, "dispatched": 0}


def test_default_lease_and_heartbeat_fit_retry_window() -> None:
    service = CertificateExpiryScanTriggerService(
        _settings(),
        store=_InMemoryStore(),
        execute_fn=_execute_success,
    )
    assert service.lease_seconds == 8.0
    assert service.lease_seconds < 10.0
    assert service.heartbeat_interval_seconds == 2.0
    assert service.lease_renew_interval_seconds == 2.0
    assert service.heartbeat_interval_seconds * 3 <= service.lease_seconds
    assert service.execution_timeout_seconds == 35.0
    assert service.execution_timeout_seconds > service.lease_seconds


def test_heartbeat_interval_alias_matches_lease_renew_parameter() -> None:
    service = CertificateExpiryScanTriggerService(
        _settings(),
        store=_InMemoryStore(),
        execute_fn=_execute_success,
        heartbeat_interval_seconds=1.5,
    )
    assert service.heartbeat_interval_seconds == 1.5
    assert service.lease_renew_interval_seconds == 1.5


def test_heartbeat_renews_lease_beyond_one_lease_duration() -> None:
    store = _InMemoryStore()
    entered = threading.Event()
    release = threading.Event()
    calls = {"count": 0}

    def execute() -> dict[str, int]:
        calls["count"] += 1
        entered.set()
        assert release.wait(5)
        return {"status_changed": 0, "created": 0, "dispatched": 0}

    compressed_lease = 0.12
    compressed_heartbeat = 0.03
    service = CertificateExpiryScanTriggerService(
        _settings(),
        store=store,
        execute_fn=execute,
        lease_seconds=compressed_lease,
        heartbeat_interval_seconds=compressed_heartbeat,
        execution_timeout_seconds=2.0,
    )
    pool = ThreadPoolExecutor(max_workers=1)
    try:
        future = pool.submit(service.trigger, _request())
        assert entered.wait(2)
        deadline = time.monotonic() + 3
        while len(store.renew_nows) < 8 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert len(store.renew_nows) >= 8
        assert store.renew_nows[-1] - store.renew_nows[0] > timedelta(seconds=compressed_lease)
        for renewal_now, expiry in zip(store.renew_nows, store.renew_expiries, strict=True):
            assert expiry == renewal_now + timedelta(seconds=compressed_lease)
        snapshot = store.rows()[0]
        assert snapshot.status == "RUNNING"
        assert snapshot.lease_expires_at is not None
        assert snapshot.lease_expires_at > snapshot.started_at + timedelta(seconds=compressed_lease)
        release.set()
        result = future.result(timeout=5)
        assert result.http_status == 200
        assert result.body["status"] == "SUCCEEDED"
        assert calls["count"] == 1
    finally:
        release.set()
        pool.shutdown(wait=True)
