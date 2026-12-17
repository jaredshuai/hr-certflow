from __future__ import annotations

import threading

from sqlalchemy.orm import Session

from app.celery_app import celery_app
from app.core.cancellation import ensure_not_cancelled
from app.core.config import get_settings
from app.core.telemetry import business_span
from app.db.session import SessionLocal
from app.services.certificates import refresh_certificate_expiry_statuses
from app.services.reminder_service import dispatch_due_reminder_notifications, scan_and_create_reminder_tasks


def run_certificate_expiry_scan(
    cancel_event: threading.Event | None = None,
    db: Session | None = None,
) -> dict[str, int]:
    """Refresh expiry statuses, create due reminder tasks and dispatch notifications.

    Shared by the legacy Celery Beat task and the managed k3s CronJob internal
    trigger so both entry points execute exactly the same business logic. The
    internal trigger passes an owned Session plus a cancellation event so a
    timed-out execution can roll back/close the transaction and stop before any
    commit; cancellation is checked before each side-effect phase and before
    the final commit.
    """
    owns_session = db is None
    session = db if db is not None else SessionLocal()
    try:
        with business_span("task.reminder_scan", {"task.name": "reminder_scan"}):
            try:
                ensure_not_cancelled(cancel_event)
                status_changed = refresh_certificate_expiry_statuses(session)
                ensure_not_cancelled(cancel_event)
                created = scan_and_create_reminder_tasks(session)
                ensure_not_cancelled(cancel_event)
                dispatched = dispatch_due_reminder_notifications(
                    session,
                    get_settings(),
                    cancel_event=cancel_event,
                )
                ensure_not_cancelled(cancel_event)
                session.commit()
                return {
                    "status_changed": status_changed,
                    "created": created,
                    "dispatched": dispatched,
                }
            except Exception:
                try:
                    session.rollback()
                except Exception:
                    pass
                raise
    finally:
        if owns_session:
            session.close()


@celery_app.task(name="app.tasks.reminders.scan_certificate_expiry")
def scan_certificate_expiry() -> dict[str, int]:
    return run_certificate_expiry_scan()
