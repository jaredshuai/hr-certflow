from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import and_, exists, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.session import SessionLocal
from app.models import SchedulerJobRun

SessionFactory = Callable[[], Session]
MAX_ERROR_MESSAGE_LENGTH = 2000


class RunIdConflictError(RuntimeError):
    """The requested run_id already exists under a different idempotency key."""


@dataclass
class SchedulerRunRow:
    id: int
    job_name: str
    system_name: str
    env: str
    trigger_type: str
    idempotency_key: str
    run_id: str
    scheduled_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    status: str = "PENDING"
    attempt: int = 0
    lease_owner: str | None = None
    lease_expires_at: datetime | None = None
    duration_ms: int | None = None
    http_status: int | None = None
    error_code: str | None = None
    error_message: str | None = None
    summary: dict[str, Any] = field(default_factory=dict)
    request_digest: str | None = None


def _row_from_model(row: SchedulerJobRun) -> SchedulerRunRow:
    summary = row.summary if isinstance(row.summary, dict) else {}
    return SchedulerRunRow(
        id=int(row.id),
        job_name=row.job_name,
        system_name=row.system_name,
        env=row.env,
        trigger_type=row.trigger_type,
        idempotency_key=row.idempotency_key,
        run_id=row.run_id,
        scheduled_at=row.scheduled_at,
        started_at=row.started_at,
        finished_at=row.finished_at,
        status=row.status,
        attempt=int(row.attempt or 0),
        lease_owner=row.lease_owner,
        lease_expires_at=row.lease_expires_at,
        duration_ms=row.duration_ms,
        http_status=row.http_status,
        error_code=row.error_code,
        error_message=row.error_message,
        summary=dict(summary),
        request_digest=row.request_digest,
    )


def _truncate(value: str | None, limit: int = MAX_ERROR_MESSAGE_LENGTH) -> str | None:
    if value is None:
        return None
    return value[:limit]


class SchedulerJobRunStore:
    """SQLAlchemy persistence for the standard scheduler_job_run ledger."""

    def __init__(self, session_factory: SessionFactory = SessionLocal) -> None:
        self._session_factory = session_factory

    def find_by_key(self, job_name: str, idempotency_key: str) -> SchedulerRunRow | None:
        with self._session_factory() as db:
            row = db.scalar(
                select(SchedulerJobRun).where(
                    SchedulerJobRun.job_name == job_name,
                    SchedulerJobRun.idempotency_key == idempotency_key,
                )
            )
            return _row_from_model(row) if row is not None else None

    def find_running(self, job_name: str) -> SchedulerRunRow | None:
        with self._session_factory() as db:
            row = db.scalar(
                select(SchedulerJobRun)
                .where(
                    SchedulerJobRun.job_name == job_name,
                    SchedulerJobRun.status == "RUNNING",
                )
                .order_by(SchedulerJobRun.id.desc())
                .limit(1)
            )
            return _row_from_model(row) if row is not None else None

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
        statement = (
            pg_insert(SchedulerJobRun)
            .values(
                job_name=job_name,
                system_name=system_name,
                env=env,
                trigger_type=trigger_type,
                idempotency_key=idempotency_key,
                run_id=run_id,
                scheduled_at=scheduled_at,
                status="PENDING",
                attempt=0,
                summary={},
                request_digest=request_digest,
                created_at=now,
                updated_at=now,
            )
            .on_conflict_do_nothing(index_elements=["job_name", "idempotency_key"])
            .returning(SchedulerJobRun.id)
        )
        with self._session_factory() as db:
            try:
                inserted_id = db.execute(statement).scalar_one_or_none()
                if inserted_id is None:
                    db.rollback()
                    return None, False
                db.commit()
            except IntegrityError:
                db.rollback()
                existing = db.scalar(
                    select(SchedulerJobRun).where(
                        SchedulerJobRun.job_name == job_name,
                        SchedulerJobRun.idempotency_key == idempotency_key,
                    )
                )
                if existing is not None:
                    return _row_from_model(existing), False
                raise RunIdConflictError(run_id) from None
            inserted = db.get(SchedulerJobRun, inserted_id)
            if inserted is None:
                raise RuntimeError("inserted scheduler_job_run row not found")
            return _row_from_model(inserted), True

    def claim_running(
        self,
        row_id: int,
        job_name: str,
        lease_owner: str,
        now: datetime,
        lease_expires_at: datetime,
    ) -> bool:
        other_running = exists(
            select(SchedulerJobRun.id).where(
                SchedulerJobRun.job_name == job_name,
                SchedulerJobRun.status == "RUNNING",
                SchedulerJobRun.id != row_id,
            )
        )
        claimable = or_(
            SchedulerJobRun.status == "PENDING",
            and_(
                SchedulerJobRun.status == "FAILED",
                SchedulerJobRun.error_code == "LEASE_EXPIRED",
            ),
        )
        statement = (
            update(SchedulerJobRun)
            .where(
                SchedulerJobRun.id == row_id,
                claimable,
                ~other_running,
            )
            .values(
                status="RUNNING",
                attempt=SchedulerJobRun.attempt + 1,
                started_at=now,
                lease_owner=lease_owner,
                lease_expires_at=lease_expires_at,
                finished_at=None,
                duration_ms=None,
                http_status=None,
                error_code=None,
                error_message=None,
                summary={},
                updated_at=now,
            )
        )
        with self._session_factory() as db:
            try:
                result = db.execute(statement)
                db.commit()
            except IntegrityError:
                db.rollback()
                return False
            return int(getattr(result, "rowcount", 0) or 0) == 1

    def mark_skipped(
        self,
        row_id: int,
        now: datetime,
        error_code: str,
        error_message: str,
    ) -> int:
        statement = (
            update(SchedulerJobRun)
            .where(SchedulerJobRun.id == row_id, SchedulerJobRun.status == "PENDING")
            .values(
                status="SKIPPED",
                error_code=error_code,
                error_message=_truncate(error_message),
                finished_at=now,
                updated_at=now,
            )
        )
        with self._session_factory() as db:
            result = db.execute(statement)
            db.commit()
            return int(getattr(result, "rowcount", 0) or 0)

    def renew_lease(
        self,
        row_id: int,
        lease_owner: str,
        lease_expires_at: datetime,
        now: datetime,
    ) -> int:
        statement = (
            update(SchedulerJobRun)
            .where(
                SchedulerJobRun.id == row_id,
                SchedulerJobRun.status == "RUNNING",
                SchedulerJobRun.lease_owner == lease_owner,
            )
            .values(lease_expires_at=lease_expires_at, updated_at=now)
        )
        with self._session_factory() as db:
            result = db.execute(statement)
            db.commit()
            return int(getattr(result, "rowcount", 0) or 0)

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
        statement = (
            update(SchedulerJobRun)
            .where(
                SchedulerJobRun.id == row_id,
                SchedulerJobRun.status == "RUNNING",
                SchedulerJobRun.lease_owner == lease_owner,
            )
            .values(
                status=status,
                finished_at=finished_at,
                duration_ms=min(int(duration_ms), 2_147_483_647),
                http_status=http_status,
                error_code=error_code,
                error_message=_truncate(error_message),
                summary=summary,
                updated_at=now,
            )
        )
        with self._session_factory() as db:
            result = db.execute(statement)
            db.commit()
            return int(getattr(result, "rowcount", 0) or 0)

    def recover_expired_leases(self, now: datetime) -> int:
        statement = (
            update(SchedulerJobRun)
            .where(
                SchedulerJobRun.status == "RUNNING",
                or_(
                    SchedulerJobRun.lease_expires_at.is_(None),
                    SchedulerJobRun.lease_expires_at < now,
                ),
            )
            .values(
                status="FAILED",
                error_code="LEASE_EXPIRED",
                error_message="lease expired without heartbeat",
                finished_at=now,
                updated_at=now,
            )
        )
        with self._session_factory() as db:
            result = db.execute(statement)
            db.commit()
            return int(getattr(result, "rowcount", 0) or 0)
