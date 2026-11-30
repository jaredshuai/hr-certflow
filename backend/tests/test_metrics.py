"""Read-only Prometheus metrics: default off, source allowlist, low cardinality."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import create_engine, text
from sqlalchemy.pool import QueuePool

from app.core.config import Settings, get_settings
from app.core.metrics import METRICS_PATH, UNMATCHED_ROUTE, install_metrics
from app.main import AUTH_BYPASS_PATHS, create_app

_ALLOWED = "127.0.0.1/32"
_DENIED = "203.0.113.10"
_PROXY = "192.0.2.10"
_SECRET = "raw-token-must-not-leak"
_STATEMENT = "metric-statement-secret"


def _reset_settings(monkeypatch: pytest.MonkeyPatch, **env: str) -> None:
    get_settings.cache_clear()
    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.setenv("AUTH_REQUIRED", "false")
    monkeypatch.setenv("METRICS_ENABLED", "false")
    monkeypatch.setenv("METRICS_ALLOWED_CIDRS", "")
    monkeypatch.setenv("METRICS_TRUSTED_PROXY_CIDRS", "")
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()


def _client(app: FastAPI, host: str) -> TestClient:
    return TestClient(app, client=(host, 50000), raise_server_exceptions=False)


def _series(body: str, name: str) -> list[str]:
    return [line for line in body.splitlines() if line.startswith(name)]


def test_metrics_are_absent_until_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    _reset_settings(monkeypatch)
    app = create_app()
    with _client(app, "127.0.0.1") as client:
        health = client.get("/api/v1/health")
        probe = client.get("/_internal/healthz")
        hidden = client.get(METRICS_PATH)
        posted = client.post(METRICS_PATH)
    assert health.status_code == 200
    assert health.json()["status"] == "ok"
    assert probe.status_code == 204
    assert hidden.status_code == 404
    assert posted.status_code == 404
    assert hidden.content == b""
    assert b"# HELP" not in hidden.content
    assert app.user_middleware[0].cls.__name__ == "_UnavailableMetricsMiddleware"
    assert "MetricsMiddleware" not in [item.cls.__name__ for item in app.user_middleware]
    assert AUTH_BYPASS_PATHS == frozenset({"/_internal/healthz"})
    get_settings.cache_clear()


def test_disabled_metrics_stay_404_when_auth_is_required(monkeypatch: pytest.MonkeyPatch) -> None:
    _reset_settings(
        monkeypatch,
        APP_ENV="release",
        AUTH_REQUIRED="true",
        TRUSTED_PROXY_CIDRS="192.0.2.0/24",
    )
    app = create_app()
    with _client(app, "203.0.113.4") as client:
        probe = client.get("/_internal/healthz")
        health = client.get("/api/v1/health")
        hidden = client.get(METRICS_PATH)
    assert probe.status_code == 204
    assert health.status_code == 401
    assert hidden.status_code == 404
    assert hidden.content == b""
    get_settings.cache_clear()


def test_openapi_projection_does_not_publish_metrics(monkeypatch: pytest.MonkeyPatch) -> None:
    _reset_settings(monkeypatch, METRICS_ENABLED="true", METRICS_ALLOWED_CIDRS=_ALLOWED)
    app = create_app()
    paths = app.openapi()["paths"]
    assert METRICS_PATH not in paths
    assert all(not path.endswith(METRICS_PATH) for path in paths)
    get_settings.cache_clear()


def test_allowlist_serves_prometheus_text_and_runtime_series(monkeypatch: pytest.MonkeyPatch) -> None:
    _reset_settings(monkeypatch, METRICS_ENABLED="true", METRICS_ALLOWED_CIDRS=_ALLOWED)
    app = create_app()
    with _client(app, "127.0.0.1") as client:
        health = client.get("/api/v1/health")
        probe = client.get("/_internal/healthz")
        unknown = client.get(f"/missing/{_SECRET}")
        metrics = client.get(METRICS_PATH)
        again = client.get(METRICS_PATH)
    assert health.status_code == 200
    assert probe.status_code == 204
    assert unknown.status_code == 404
    assert metrics.status_code == 200
    assert metrics.headers["content-type"].startswith("text/plain")
    assert "version=0.0.4" in metrics.headers["content-type"]
    assert metrics.headers["cache-control"] == "no-store"
    body = metrics.text
    assert 'route="/api/v1/health"' in body
    assert 'route="/_internal/healthz"' in body
    assert f'route="{UNMATCHED_ROUTE}"' in body
    assert 'status_class="2xx"' in body
    assert _SECRET not in body
    assert METRICS_PATH not in body
    assert "hr_certflow_http_requests_total" in body
    assert "hr_certflow_http_request_duration_seconds" in body
    for state in ("size", "checkedin", "checkedout", "overflow"):
        assert f'hr_certflow_db_pool_connections{{state="{state}"}}' in body
    assert "process_resident_memory_bytes" in body
    assert "process_virtual_memory_bytes" in body
    assert "process_cpu_seconds_total" in body
    assert "process_start_time_seconds" in body
    assert "python_gc_collections_total" in body
    assert _series(again.text, "hr_certflow_http_requests_total{") == _series(
        body, "hr_certflow_http_requests_total{"
    )
    get_settings.cache_clear()


def test_enabled_scrape_does_not_require_an_actor(monkeypatch: pytest.MonkeyPatch) -> None:
    _reset_settings(
        monkeypatch,
        APP_ENV="release",
        AUTH_REQUIRED="true",
        TRUSTED_PROXY_CIDRS="192.0.2.0/24",
        METRICS_ENABLED="true",
        METRICS_ALLOWED_CIDRS=_ALLOWED,
    )
    app = create_app()
    with _client(app, "127.0.0.1") as client:
        health = client.get("/api/v1/health")
        metrics = client.get(METRICS_PATH)
    assert health.status_code == 401
    assert metrics.status_code == 200
    assert "hr_certflow_http_requests_total" in metrics.text
    get_settings.cache_clear()


def test_denied_source_is_forbidden_before_method_check(monkeypatch: pytest.MonkeyPatch) -> None:
    _reset_settings(monkeypatch, METRICS_ENABLED="true", METRICS_ALLOWED_CIDRS=_ALLOWED)
    app = create_app()
    with _client(app, _DENIED) as client:
        denied = client.get(METRICS_PATH, headers={"X-Forwarded-For": "127.0.0.1"})
        posted = client.post(METRICS_PATH)
    assert denied.status_code == 403
    assert denied.content == b""
    assert posted.status_code == 403
    assert _DENIED not in denied.text
    get_settings.cache_clear()


def test_enabled_without_allowlist_denies_loopback(monkeypatch: pytest.MonkeyPatch) -> None:
    _reset_settings(monkeypatch, METRICS_ENABLED="true")
    app = create_app()
    with _client(app, "127.0.0.1") as client:
        response = client.get(METRICS_PATH)
    assert response.status_code == 403
    get_settings.cache_clear()


def test_allowed_client_rejects_non_read_methods(monkeypatch: pytest.MonkeyPatch) -> None:
    _reset_settings(monkeypatch, METRICS_ENABLED="true", METRICS_ALLOWED_CIDRS=_ALLOWED)
    app = create_app()
    with _client(app, "127.0.0.1") as client:
        posted = client.post(METRICS_PATH)
        head = client.head(METRICS_PATH)
    assert posted.status_code == 405
    assert posted.headers["allow"] == "GET, HEAD"
    assert head.status_code == 200
    assert head.content == b""
    assert "version=0.0.4" in head.headers["content-type"]
    get_settings.cache_clear()


def test_trusted_proxy_uses_the_untrusted_forwarded_hop(monkeypatch: pytest.MonkeyPatch) -> None:
    _reset_settings(
        monkeypatch,
        METRICS_ENABLED="true",
        METRICS_ALLOWED_CIDRS=_ALLOWED,
        METRICS_TRUSTED_PROXY_CIDRS=f"{_PROXY}/32",
    )
    app = create_app()
    with _client(app, _PROXY) as client:
        allowed = client.get(METRICS_PATH, headers={"X-Forwarded-For": "127.0.0.1"})
        denied = client.get(METRICS_PATH, headers={"X-Forwarded-For": "198.51.100.8"})
        missing = client.get(METRICS_PATH)
        nested = client.get(METRICS_PATH, headers={"X-Forwarded-For": f"127.0.0.1, {_PROXY}"})
    assert allowed.status_code == 200
    assert denied.status_code == 403
    assert missing.status_code == 403
    assert nested.status_code == 200
    get_settings.cache_clear()


def test_route_templates_drop_ids_and_query_strings() -> None:
    app = FastAPI()

    @app.get("/items/{item_id}")
    def _item(item_id: str) -> dict[str, str]:
        return {"id": item_id}

    app.state.metrics_engine = create_engine("sqlite://", poolclass=QueuePool)
    install_metrics(
        app,
        Settings(
            _env_file=None,  # ty: ignore[unknown-argument]
            metrics_enabled=True,
            metrics_allowed_cidrs=_ALLOWED,
        ),
    )
    try:
        with _client(app, "127.0.0.1") as client:
            found = client.get(f"/items/{_SECRET}?access_token={_SECRET}")
            missing = client.get(f"/missing/{_SECRET}?access_token={_SECRET}")
            metrics = client.get(METRICS_PATH)
        assert found.status_code == 200
        assert missing.status_code == 404
        body = metrics.text
        assert 'route="/items/{item_id}"' in body
        assert f'route="{UNMATCHED_ROUTE}"' in body
        assert _SECRET not in body
        assert "access_token" not in body
    finally:
        app.state.metrics_engine.dispose()


def test_query_histogram_and_pool_do_not_record_statement_text() -> None:
    engine = create_engine("sqlite://", poolclass=QueuePool)
    app = FastAPI()
    app.state.metrics_engine = engine
    install_metrics(
        app,
        Settings(
            _env_file=None,  # ty: ignore[unknown-argument]
            metrics_enabled=True,
            metrics_allowed_cidrs=_ALLOWED,
        ),
    )
    try:
        with engine.connect() as connection:
            connection.execute(text(f"SELECT '{_STATEMENT}'"))
            with _client(app, "127.0.0.1") as client:
                body = client.get(METRICS_PATH).text
        checked_out = _series(body, 'hr_certflow_db_pool_connections{state="checkedout"}')
        assert checked_out
        assert float(checked_out[0].rsplit(" ", 1)[1]) >= 1
        count = _series(body, "hr_certflow_db_query_duration_seconds_count")
        assert count
        assert float(count[0].rsplit(" ", 1)[1]) >= 1
        assert _STATEMENT not in body
    finally:
        engine.dispose()


def test_metrics_cidr_settings_reject_garbage() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, metrics_allowed_cidrs="not-a-cidr")  # ty: ignore[unknown-argument]
    with pytest.raises(ValidationError):
        Settings(  # ty: ignore[unknown-argument]
            _env_file=None,
            metrics_trusted_proxy_cidrs="127.0.0.1/32, also-not",
        )
    parsed = Settings(  # ty: ignore[unknown-argument]
        _env_file=None,
        metrics_allowed_cidrs=" 127.0.0.1/32, 192.0.2.0/24 ",
    )
    assert parsed.metrics_allowed_cidrs == " 127.0.0.1/32, 192.0.2.0/24 "


def test_metrics_settings_read_environment_names(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("METRICS_ENABLED", "true")
    monkeypatch.setenv("METRICS_ALLOWED_CIDRS", "127.0.0.1/32")
    monkeypatch.setenv("METRICS_TRUSTED_PROXY_CIDRS", "192.0.2.10/32")
    settings = Settings(_env_file=None, app_env="local")  # ty: ignore[unknown-argument]
    assert settings.metrics_enabled is True
    assert settings.metrics_allowed_cidrs == "127.0.0.1/32"
    assert settings.metrics_trusted_proxy_cidrs == "192.0.2.10/32"
    monkeypatch.setenv("METRICS_ALLOWED_CIDRS", "not-a-cidr")
    with pytest.raises(ValidationError):
        Settings(_env_file=None, app_env="local")  # ty: ignore[unknown-argument]
