from __future__ import annotations

from app.celery_app import celery_app
from app.core.config import get_settings
from app.core.telemetry import business_span
from app.db.session import SessionLocal
from app.services.certificates import refresh_certificate_expiry_statuses
from app.services.reminder_service import dispatch_due_reminder_notifications, scan_and_create_reminder_tasks


def run_certificate_expiry_scan() -> dict[str, int]:
    """Refresh expiry statuses, create due reminder tasks and dispatch notifications.

    Shared by the legacy Celery Beat task and the managed k3s CronJob internal
    trigger so both entry points execute exactly the same business logic.
    """
    with business_span("task.reminder_scan", {"task.name": "reminder_scan"}):
        db = SessionLocal()
        try:
            status_changed = refresh_certificate_expiry_statuses(db)
            created = scan_and_create_reminder_tasks(db)
            dispatched = dispatch_due_reminder_notifications(db, get_settings())
            db.commit()
            return {"status_changed": status_changed, "created": created, "dispatched": dispatched}
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()


@celery_app.task(name="app.tasks.reminders.scan_certificate_expiry")
def scan_certificate_expiry() -> dict[str, int]:
    return run_certificate_expiry_scan()
