from __future__ import annotations

import atexit
from functools import lru_cache

from celery import Celery
from celery.schedules import crontab
from celery.signals import (
    after_setup_logger,
    after_setup_task_logger,
    beat_init,
    worker_process_init,
    worker_process_shutdown,
)
from kombu import Exchange, Queue

from app.core.config import get_settings
from app.core.telemetry import (
    configure_celery_beat_telemetry,
    configure_celery_worker_telemetry,
    install_trace_logging,
    shutdown_telemetry,
)


@lru_cache
def get_celery_app() -> Celery:
    settings = get_settings()
    queue = settings.resolved_celery_queue
    routing_key = settings.resolved_celery_routing_key
    exchange = Exchange(queue, type="direct")

    app = Celery(
        "hr_certflow",
        broker=settings.resolved_celery_broker_url,
        backend=settings.resolved_celery_result_backend,
        include=["app.tasks.probe", "app.tasks.reminders", "app.tasks.documents"],
    )

    app.conf.update(
        timezone=settings.app_timezone,
        task_default_queue=queue,
        task_default_exchange=queue,
        task_default_exchange_type="direct",
        task_default_routing_key=routing_key,
        task_queues=(
            Queue(
                queue,
                exchange=exchange,
                routing_key=routing_key,
            ),
        ),
        task_routes={
            "app.tasks.*": {
                "queue": queue,
                "routing_key": routing_key,
            },
        },
        task_create_missing_queues=False,
        broker_transport_options={
            "global_keyprefix": f"{settings.resolved_celery_redis_prefix}broker:",
            "priority_steps": [0],
            "fanout_prefix": settings.resolved_celery_fanout_prefix,
            "fanout_patterns": True,
            "visibility_timeout": 3600,
        },
        result_backend_transport_options={
            "global_keyprefix": f"{settings.resolved_celery_redis_prefix}result:",
            "visibility_timeout": 3600,
        },
        visibility_timeout=3600,
        result_expires=86400,
        worker_prefetch_multiplier=1,
        broker_pool_limit=10,
        broker_connection_retry_on_startup=True,
    )

    beat_schedule = {
        f"{settings.resolved_celery_namespace}:fail-stale-parsing-documents": {
            "task": "app.tasks.documents.fail_stale_parsing_documents",
            "schedule": crontab(minute="*/10"),
            "options": {
                "queue": queue,
                "routing_key": routing_key,
            },
        },
    }
    # Item #318: a managed k3s CronJob calls the internal trigger instead of
    # Celery Beat. Keep the default false for backward compatibility; when the
    # external trigger is enabled, do not register the in-process schedule.
    if not settings.cert_expiry_cronjob_external_enabled:
        beat_schedule[f"{settings.resolved_celery_namespace}:daily-certificate-expiry-scan"] = {
            "task": "app.tasks.reminders.scan_certificate_expiry",
            "schedule": crontab(hour=8, minute=0),
            "options": {
                "queue": queue,
                "routing_key": routing_key,
            },
        }
    app.conf.beat_schedule = beat_schedule

    return app


# --------------------------------------------------------------------------- #
# Fork-safe tracing hooks
# --------------------------------------------------------------------------- #
# The prefork parent must never create the SDK's BatchSpanProcessor export
# thread: a thread inherited across fork can deadlock or lose the lock. These
# signals fire in the child after fork (worker) or in the single beat process,
# so the provider, instrumentors, and trace-aware log filters are created
# exactly where they run.
@worker_process_init.connect(weak=False)
def _init_worker_telemetry(**_kwargs: object) -> None:
    configure_celery_worker_telemetry()


@worker_process_shutdown.connect(weak=False)
def _shutdown_worker_telemetry(**_kwargs: object) -> None:
    shutdown_telemetry()


# Celery installs or rebuilds the ``celery.task`` handler after the worker
# starts and sets that logger to propagate=False. Re-run the idempotent
# wrapper whenever those loggers are configured so task logs keep trace_id=.
@after_setup_logger.connect(weak=False)
def _refresh_logger_telemetry(**_kwargs: object) -> None:
    install_trace_logging()


@after_setup_task_logger.connect(weak=False)
def _refresh_task_logger_telemetry(**_kwargs: object) -> None:
    install_trace_logging()


@beat_init.connect(weak=False)
def _init_beat_telemetry(**_kwargs: object) -> None:
    global _BEAT_SHUTDOWN_REGISTERED
    if configure_celery_beat_telemetry() is not None and not _BEAT_SHUTDOWN_REGISTERED:
        # Celery has no beat_shutdown signal. This is our own bounded flush
        # (not the SDK's 30s atexit hook), so a dead collector costs at most 2s.
        atexit.register(_shutdown_beat_telemetry)
        _BEAT_SHUTDOWN_REGISTERED = True


def _shutdown_beat_telemetry() -> None:
    shutdown_telemetry(timeout_seconds=2.0)


_BEAT_SHUTDOWN_REGISTERED = False
celery_app = get_celery_app()
