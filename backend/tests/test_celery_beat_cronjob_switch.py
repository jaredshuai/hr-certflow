from __future__ import annotations

import pytest

import app.celery_app as celery_module
from app.core.config import get_settings


@pytest.fixture(autouse=True)
def _clear_caches():
    get_settings.cache_clear()
    celery_module.get_celery_app.cache_clear()
    yield
    celery_module.get_celery_app.cache_clear()
    get_settings.cache_clear()


def _beat_keys(monkeypatch: pytest.MonkeyPatch, *, external_enabled: bool) -> set[str]:
    monkeypatch.setenv("APP_ENV", "dev")
    monkeypatch.setenv("CELERY_NAMESPACE", "hr-certflow-dev")
    monkeypatch.setenv("CELERY_QUEUE", "hr-certflow-dev")
    monkeypatch.setenv("CELERY_ROUTING_KEY", "hr-certflow-dev")
    monkeypatch.setenv("CELERY_REDIS_HASH_TAG", "hr-certflow-dev")
    monkeypatch.setenv("CELERY_REDIS_PREFIX", "hr-certflow-dev:")
    monkeypatch.setenv(
        "CERT_EXPIRY_CRONJOB_EXTERNAL_ENABLED",
        "true" if external_enabled else "false",
    )
    get_settings.cache_clear()
    celery_module.get_celery_app.cache_clear()
    return set(celery_module.get_celery_app().conf.beat_schedule)


def test_beat_schedule_default_keeps_daily_certificate_scan(monkeypatch: pytest.MonkeyPatch) -> None:
    keys = _beat_keys(monkeypatch, external_enabled=False)
    assert "hr-certflow-dev:daily-certificate-expiry-scan" in keys
    assert "hr-certflow-dev:fail-stale-parsing-documents" in keys


def test_external_cronjob_enabled_removes_only_daily_scan_from_beat(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    keys = _beat_keys(monkeypatch, external_enabled=True)
    assert "hr-certflow-dev:daily-certificate-expiry-scan" not in keys
    assert "hr-certflow-dev:fail-stale-parsing-documents" in keys


def test_settings_default_keeps_external_switch_false(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CERT_EXPIRY_CRONJOB_EXTERNAL_ENABLED", raising=False)
    get_settings.cache_clear()
    assert get_settings().cert_expiry_cronjob_external_enabled is False
