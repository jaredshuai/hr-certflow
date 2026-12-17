from __future__ import annotations

import copy
import hashlib
import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from app.core.config import Settings
from app.services.scheduler_job_runs import RunIdConflictError, SchedulerRunRow
from app.services.scheduler_job_trigger import (
    CertificateExpiryScanTriggerService,
    TriggerRequest,
)

JOB = "hr-certflow-certificate-expiry-scan"
NS = "hr-certflow-dev"
CRONJOB = f"{NS}/{JOB}"
DIGEST = hashlib.sha256(b"{}").hexdigest()


class FakeStore:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._rows: dict[int, SchedulerRunRow] = {}
        self._next_id = 1
        self.renew_calls = 0
        self.fail_finish = False
        self.fail_mark_skipped = False
        self.renew_result = 1

    def _find(self, job_name: str, idempotency_key: str) -> SchedulerRunRow | None:
        for row in self._rows.values():
            if row.job_name == job_name and row.idempotency_key == idempotency_key:
                return row
        return None

    def _get(self, row_id: int) -> SchedulerRunRow | None:
        return self._rows.get(row_id)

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
            if any(row.run_id == run_id for row in self._rows.values()):
                raise RunIdConflictError(run_id)
            row = SchedulerRunRow(
                id=self._next_id,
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
            self._next_id += 1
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
            row = self._get(row_id)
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
        if self.fail_mark_skipped:
            return 0
        with self._lock:
            row = self._get(row_id)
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
            self.renew_calls += 1
            if self.renew_result == 0:
                return 0
            row = self._get(row_id)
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
        if self.fail_finish:
            return 0
        with self._lock:
            row = self._get(row_id)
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
                if (
                    row.status == "RUNNING"
                    and row.lease_expires_at is not None
                    and row.lease_expires_at < now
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


class Counter:
    def __init__(self) -> None:
        self.calls = 0

    def execute(self) -> dict[str, int]:
        self.calls += 1
        return {"status_changed": 2, "created": 1, "dispatched": 3}


def _settings() -> Settings:
    return Settings(app_env="dev", company_scheduler_job_name=JOB)


def _service(
    store: FakeStore,
    execute_fn: Callable[[], dict[str, int]],
    **kwargs: Any,
) -> CertificateExpiryScanTriggerService:
    return CertificateExpiryScanTriggerService(
        _settings(),
        store=store,
        execute_fn=execute_fn,
        **kwargs,
    )


def _request(
    *,
    bucket: str = "1735689600",
    run_id: str = "run-12345678",
    digest: str = DIGEST,
    trigger_type: str = "scheduled",
) -> TriggerRequest:
    key = f"{JOB}:{bucket}" if trigger_type == "scheduled" else f"{JOB}:manual:{bucket}"
    return TriggerRequest(
        run_id=run_id,
        idempotency_key=key,
        cronjob_name=CRONJOB,
        trigger_type=trigger_type,
        scheduled_at=datetime(2026, 1, 1, tzinfo=UTC),
        body_digest=digest,
    )


def test_valid_trigger_executes_persists_and_returns_standard_body() -> None:
    store = FakeStore()
    counter = Counter()
    service = _service(store, counter.execute)
    result = service.trigger(_request())

    assert result.http_status == 200
    assert result.body["run_id"] == "run-12345678"
    assert result.body["status"] == "SUCCEEDED"
    assert result.body["summary"] == {"status_changed": 2, "created": 1, "dispatched": 3}
    assert "duration_ms" in result.body
    assert counter.calls == 1
    rows = store.rows()
    assert len(rows) == 1
    row = rows[0]
    assert row.status == "SUCCEEDED"
    assert row.attempt == 1
    assert row.http_status == 200
    assert row.env == "dev"
    assert row.system_name == "hr-certflow"
    assert row.request_digest == DIGEST
    assert row.lease_owner is not None
    assert row.finished_at is not None


def test_same_key_terminal_replay_does_not_rerun() -> None:
    store = FakeStore()
    counter = Counter()
    service = _service(store, counter.execute)
    first = service.trigger(_request())
    replay = service.trigger(_request(run_id="run-replay-0002"))

    assert first.http_status == replay.http_status == 200
    assert replay.run_id == "run-12345678"
    assert replay.body["run_id"] == "run-12345678"
    assert replay.body["status"] == "SUCCEEDED"
    assert replay.executed is False
    assert counter.calls == 1
    assert len(store.rows()) == 1


def test_same_key_different_body_digest_is_409_conflict() -> None:
    store = FakeStore()
    counter = Counter()
    service = _service(store, counter.execute)
    assert service.trigger(_request()).http_status == 200
    conflict = service.trigger(_request(digest=hashlib.sha256(b"{\"different\":true}").hexdigest()))
    assert conflict.http_status == 409
    assert conflict.error_code == "IDEMPOTENCY_KEY_CONFLICT"
    assert counter.calls == 1
    assert len(store.rows()) == 1


def test_pending_row_is_reclaimed_by_same_key() -> None:
    store = FakeStore()
    counter = Counter()
    store.insert_pending(
        JOB,
        "hr-certflow",
        "dev",
        "scheduled",
        f"{JOB}:1735689600",
        "run-pending-0001",
        datetime(2026, 1, 1, tzinfo=UTC),
        DIGEST,
        datetime.now(UTC),
    )
    service = _service(store, counter.execute)
    result = service.trigger(_request())
    assert result.http_status == 200
    assert result.body["run_id"] == "run-pending-0001"
    assert result.body["status"] == "SUCCEEDED"
    assert counter.calls == 1
    row = store.rows()[0]
    assert row.status == "SUCCEEDED"
    assert row.attempt == 1


def test_concurrent_trigger_returns_202_skipped_with_running_run_id() -> None:
    store = FakeStore()
    entered = threading.Event()
    release = threading.Event()
    calls = {"count": 0}

    def execute() -> dict[str, int]:
        calls["count"] += 1
        entered.set()
        assert release.wait(5)
        return {"status_changed": 1, "created": 0, "dispatched": 0}

    service = _service(store, execute, lease_renew_interval_seconds=0)
    pool = ThreadPoolExecutor(max_workers=1)
    try:
        first_future = pool.submit(service.trigger, _request())
        assert entered.wait(5)

        second = service.trigger(_request(bucket="1735689660", run_id="run-second-0002"))
        assert second.http_status == 202
        assert second.body["status"] == "SKIPPED"
        assert second.body["error_code"] == "ALREADY_RUNNING"
        assert second.body["run_id"] == "run-12345678"

        same_key_running = service.trigger(_request())
        assert same_key_running.http_status == 202
        assert same_key_running.body["status"] == "SKIPPED"
        assert calls["count"] == 1

        release.set()
        first = first_future.result(timeout=5)
        assert first.http_status == 200
        assert first.body["status"] == "SUCCEEDED"
        rows = {row.idempotency_key: row for row in store.rows()}
        assert rows[f"{JOB}:1735689660"].status == "SKIPPED"
        assert rows[f"{JOB}:1735689660"].error_code == "ALREADY_RUNNING"
        assert rows[f"{JOB}:1735689600"].status == "SUCCEEDED"
        assert calls["count"] == 1
    finally:
        release.set()
        pool.shutdown(wait=True)


def test_lost_mark_skipped_returns_500_and_same_key_retry_claims_pending() -> None:
    store = FakeStore()
    entered = threading.Event()
    release = threading.Event()
    calls = {"count": 0}

    def execute() -> dict[str, int]:
        calls["count"] += 1
        if calls["count"] == 1:
            entered.set()
            assert release.wait(5)
        return {"status_changed": 0, "created": 0, "dispatched": 0}

    service = _service(store, execute, lease_renew_interval_seconds=0)
    pool = ThreadPoolExecutor(max_workers=1)
    try:
        first_future = pool.submit(service.trigger, _request())
        assert entered.wait(5)
        store.fail_mark_skipped = True
        second_request = _request(bucket="1735689660", run_id="run-second-0002")
        lost = service.trigger(second_request)
        assert lost.http_status == 500
        assert lost.body["status"] == "FAILED"
        assert lost.error_code == "JOB_STATE_CONFLICT"
        pending = {row.idempotency_key: row for row in store.rows()}[f"{JOB}:1735689660"]
        assert pending.status == "PENDING"

        release.set()
        assert first_future.result(timeout=5).http_status == 200
        store.fail_mark_skipped = False
        retry = service.trigger(second_request)
        assert retry.http_status == 200
        assert retry.body["status"] == "SUCCEEDED"
        assert calls["count"] == 2
        final = {row.idempotency_key: row for row in store.rows()}[f"{JOB}:1735689660"]
        assert final.status == "SUCCEEDED"
        assert final.attempt == 1
    finally:
        release.set()
        pool.shutdown(wait=True)


def test_lease_is_renewed_while_scan_runs() -> None:
    store = FakeStore()
    entered = threading.Event()
    release = threading.Event()

    def execute() -> dict[str, int]:
        entered.set()
        assert release.wait(5)
        return {"status_changed": 0, "created": 0, "dispatched": 0}

    service = _service(
        store,
        execute,
        lease_seconds=30,
        lease_renew_interval_seconds=0.02,
    )
    pool = ThreadPoolExecutor(max_workers=1)
    try:
        future = pool.submit(service.trigger, _request())
        assert entered.wait(5)
        deadline = time.monotonic() + 3
        renewed = False
        while time.monotonic() < deadline:
            row = store.rows()[0]
            if store.renew_calls >= 1 and row.lease_expires_at is not None:
                initial = row.started_at + timedelta(seconds=30) if row.started_at else None
                if initial is not None and row.lease_expires_at > initial:
                    renewed = True
                    break
            time.sleep(0.01)
        assert renewed
        release.set()
        assert future.result(timeout=5).http_status == 200
        assert store.rows()[0].status == "SUCCEEDED"
    finally:
        release.set()
        pool.shutdown(wait=True)


def test_finish_zero_rows_returns_500_never_success() -> None:
    store = FakeStore()
    counter = Counter()
    store.fail_finish = True
    service = _service(store, counter.execute, lease_renew_interval_seconds=0)
    result = service.trigger(_request())
    assert result.http_status == 500
    assert result.body["status"] == "FAILED"
    assert result.error_code == "FINISH_STATE_CONFLICT"
    assert counter.calls == 1
    assert store.rows()[0].status == "RUNNING"


def test_scan_exception_fails_run_and_replay_does_not_rerun(
    caplog: pytest.LogCaptureFixture,
) -> None:
    store = FakeStore()
    calls = {"count": 0}

    def execute() -> dict[str, int]:
        calls["count"] += 1
        raise RuntimeError("raw-secret-detail-must-not-log")

    service = _service(store, execute, lease_renew_interval_seconds=0)
    with caplog.at_level(logging.INFO, logger="app.services.scheduler_job_trigger"):
        result = service.trigger(_request())
        replay = service.trigger(_request())
    assert result.http_status == 500
    assert result.body["status"] == "FAILED"
    assert result.error_code == "SCAN_FAILED"
    assert replay.http_status == 200
    assert replay.body["status"] == "FAILED"
    assert replay.error_code == "SCAN_FAILED"
    assert calls["count"] == 1
    row = store.rows()[0]
    assert row.status == "FAILED"
    assert row.http_status == 500
    assert row.error_message == "certificate expiry scan failed"
    logs = "\n".join(record.getMessage() for record in caplog.records)
    assert '"event":"job.finished"' in logs
    assert f'"namespace":"{NS}"' in logs
    assert "raw-secret-detail-must-not-log" not in logs


def test_lease_lost_returns_500_and_never_success() -> None:
    store = FakeStore()
    store.renew_result = 0
    release = threading.Event()

    def execute() -> dict[str, int]:
        assert release.wait(5)
        return {"status_changed": 0, "created": 0, "dispatched": 0}

    service = _service(
        store,
        execute,
        lease_seconds=30,
        lease_renew_interval_seconds=0.02,
    )
    pool = ThreadPoolExecutor(max_workers=1)
    try:
        future = pool.submit(service.trigger, _request())
        deadline = time.monotonic() + 3
        while store.renew_calls < 1 and time.monotonic() < deadline:
            time.sleep(0.01)
        time.sleep(0.05)
        release.set()
        result = future.result(timeout=5)
        assert result.http_status == 500
        assert result.body["status"] == "FAILED"
        assert result.error_code == "LEASE_LOST"
        row = store.rows()[0]
        assert row.status == "FAILED"
        assert row.error_code == "LEASE_LOST"
    finally:
        release.set()
        pool.shutdown(wait=True)


def test_run_id_conflict_returns_500() -> None:
    store = FakeStore()
    counter = Counter()
    service = _service(store, counter.execute, lease_renew_interval_seconds=0)
    assert service.trigger(_request()).http_status == 200
    conflict = service.trigger(_request(bucket="1735689660", run_id="run-12345678"))
    assert conflict.http_status == 500
    assert conflict.error_code == "RUN_ID_CONFLICT"
    assert counter.calls == 1


def test_expired_running_lease_is_recovered_before_new_claim() -> None:
    store = FakeStore()
    counter = Counter()
    old_now = datetime.now(UTC) - timedelta(minutes=10)
    row, created = store.insert_pending(
        JOB,
        "hr-certflow",
        "dev",
        "scheduled",
        f"{JOB}:1735689500",
        "run-old-0001",
        datetime(2026, 1, 1, tzinfo=UTC),
        DIGEST,
        old_now,
    )
    assert created and row is not None
    store.claim_running(row.id, JOB, "old-owner", old_now, old_now + timedelta(seconds=1))
    service = _service(store, counter.execute, lease_renew_interval_seconds=0)
    result = service.trigger(_request())
    assert result.http_status == 200
    rows = {r.idempotency_key: r for r in store.rows()}
    assert rows[f"{JOB}:1735689500"].status == "FAILED"
    assert rows[f"{JOB}:1735689500"].error_code == "LEASE_EXPIRED"
    assert rows[f"{JOB}:1735689600"].status == "SUCCEEDED"
