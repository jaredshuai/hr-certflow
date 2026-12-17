from __future__ import annotations

import hashlib
import logging
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from app.api.routes import internal
from app.core.config import get_settings
from app.main import AUTH_BYPASS_PATHS, create_app
from app.services.scheduler_job_trigger import TriggerResult

JOB = "hr-certflow-certificate-expiry-scan"
NAMESPACE = "hr-certflow-dev"
TOKEN = "unit-test-trigger-token-not-logged"
CRONJOB = f"{NAMESPACE}/{JOB}"


class FakeService:
    def __init__(self, result: TriggerResult | None = None, exc: Exception | None = None) -> None:
        self.calls: list[object] = []
        self.exc = exc
        self.result = result or TriggerResult(
            http_status=200,
            body={
                "run_id": "run-12345678",
                "status": "SUCCEEDED",
                "duration_ms": 12,
                "summary": {"created": 1, "dispatched": 2, "status_changed": 3},
            },
            status="SUCCEEDED",
            run_id="run-12345678",
            duration_ms=12,
            attempt=1,
            executed=True,
            summary={"created": 1, "dispatched": 2, "status_changed": 3},
        )

    def trigger(self, request: object) -> TriggerResult:
        self.calls.append(request)
        if self.exc is not None:
            raise self.exc
        return self.result


@pytest.fixture(autouse=True)
def _clear_settings():
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _make_client(
    monkeypatch: pytest.MonkeyPatch,
    *,
    token: str = TOKEN,
    auth_required: bool = False,
    app_env: str = "dev",
    pod_namespace: str = "",
) -> TestClient:
    monkeypatch.setenv("APP_ENV", app_env)
    monkeypatch.setenv("AUTH_REQUIRED", str(auth_required).lower())
    if auth_required:
        monkeypatch.setenv("TRUSTED_PROXY_CIDRS", "203.0.113.0/24")
    else:
        monkeypatch.setenv("TRUSTED_PROXY_CIDRS", "")
    monkeypatch.setenv("CERT_EXPIRY_CRONJOB_EXTERNAL_ENABLED", "true")
    monkeypatch.setenv("COMPANY_SCHEDULER_TRIGGER_TOKEN", token)
    monkeypatch.setenv("COMPANY_SCHEDULER_JOB_NAME", JOB)
    if pod_namespace:
        monkeypatch.setenv("POD_NAMESPACE", pod_namespace)
    else:
        monkeypatch.delenv("POD_NAMESPACE", raising=False)
    get_settings.cache_clear()
    return TestClient(create_app(), client=("testclient", 50000))


def _headers(**overrides: str | None) -> dict[str, str]:
    headers: dict[str, str | None] = {
        "Authorization": f"Bearer {TOKEN}",
        "Content-Type": "application/json",
        "X-Job-Run-Id": "run-12345678",
        "X-Idempotency-Key": f"{JOB}:1735689600",
        "X-CronJob-Name": CRONJOB,
        "X-Trigger-Type": "scheduled",
        "X-Scheduled-At": "2026-01-01T00:00:00Z",
        "X-Request-Id": "run-12345678",
    }
    for key, value in overrides.items():
        headers[key] = value
    return {key: value for key, value in headers.items() if value is not None}


def _fake_service(monkeypatch: pytest.MonkeyPatch, service: FakeService) -> FakeService:
    monkeypatch.setattr(internal, "build_trigger_service", lambda _settings: service)
    return service


def test_valid_trigger_calls_coordinator_and_returns_standard_body(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _fake_service(monkeypatch, FakeService())
    client = _make_client(monkeypatch)
    response = client.post(internal.TRIGGER_PATH, headers=_headers(), content=b"{}")

    assert response.status_code == 200
    body = response.json()
    assert body["run_id"] == "run-12345678"
    assert body["status"] == "SUCCEEDED"
    assert body["summary"]["created"] == 1
    assert response.headers["cache-control"] == "no-store"
    assert len(fake.calls) == 1
    request = fake.calls[0]
    assert request.run_id == "run-12345678"
    assert request.idempotency_key == f"{JOB}:1735689600"
    assert request.cronjob_name == CRONJOB
    assert request.trigger_type == "scheduled"
    assert request.scheduled_at == datetime(2026, 1, 1, tzinfo=UTC)
    assert request.body_digest == hashlib.sha256(b"{}").hexdigest()


def test_202_skipped_includes_location_header(monkeypatch: pytest.MonkeyPatch) -> None:
    result = TriggerResult(
        http_status=202,
        body={"run_id": "running-run-1", "status": "SKIPPED", "duration_ms": 0, "error_code": "ALREADY_RUNNING"},
        status="SKIPPED",
        run_id="running-run-1",
        error_code="ALREADY_RUNNING",
    )
    _fake_service(monkeypatch, FakeService(result=result))
    client = _make_client(monkeypatch)
    response = client.post(internal.TRIGGER_PATH, headers=_headers(), content=b"{}")
    assert response.status_code == 202
    assert response.headers["location"] == "/runs/running-run-1"
    assert response.json()["status"] == "SKIPPED"


@pytest.mark.parametrize("authorization", [None, "", "Bearer wrong-token", "Basic abc"])
def test_missing_or_wrong_token_is_401_and_never_executes(
    monkeypatch: pytest.MonkeyPatch,
    authorization: str | None,
) -> None:
    fake = _fake_service(monkeypatch, FakeService())
    client = _make_client(monkeypatch)
    response = client.post(
        internal.TRIGGER_PATH,
        headers=_headers(Authorization=authorization),
        content=b"{}",
    )
    assert response.status_code == 401
    assert response.content == b""
    assert fake.calls == []


def test_unconfigured_server_token_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _fake_service(monkeypatch, FakeService())
    client = _make_client(monkeypatch, token="")
    response = client.post(
        internal.TRIGGER_PATH,
        headers=_headers(Authorization="Bearer anything"),
        content=b"{}",
    )
    assert response.status_code == 401
    assert fake.calls == []


def test_auth_required_still_allows_token_trigger_without_actor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _fake_service(monkeypatch, FakeService())
    client = _make_client(monkeypatch, auth_required=True)
    anonymous = client.post(internal.TRIGGER_PATH, headers=_headers(Authorization=None), content=b"{}")
    assert anonymous.status_code == 401
    response = client.post(internal.TRIGGER_PATH, headers=_headers(), content=b"{}")
    assert response.status_code == 200
    assert len(fake.calls) == 1


def test_trigger_path_is_not_in_public_openapi_or_health_bypass_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _make_client(monkeypatch)
    app = create_app()
    assert internal.TRIGGER_PATH not in app.openapi()["paths"]
    assert AUTH_BYPASS_PATHS == frozenset({"/_internal/healthz"})
    assert internal.TRIGGER_PATH in internal.INTERNAL_TOKEN_AUTH_PATHS


@pytest.mark.parametrize(
    "override",
    [
        {"Content-Type": "text/plain"},
        {"Content-Type": None},
        {"X-Job-Run-Id": None},
        {"X-Job-Run-Id": "short"},
        {"X-Job-Run-Id": "run with spaces"},
        {"X-Idempotency-Key": None},
        {"X-Idempotency-Key": "other-job:1735689600"},
        {"X-Idempotency-Key": f"{JOB}:not-a-unix-bucket"},
        {"X-CronJob-Name": None},
        {"X-CronJob-Name": "missing-namespace"},
        {"X-CronJob-Name": f"bad_name/{JOB}"},
        {"X-CronJob-Name": f"{NAMESPACE}/some-other-job"},
        {"X-CronJob-Name": f"hr-certflow-release/{JOB}"},
        {"X-Trigger-Type": None},
        {"X-Trigger-Type": "cron"},
        {"X-Scheduled-At": None},
        {"X-Scheduled-At": "not-a-timestamp"},
        {"X-Scheduled-At": "2026-01-01T00:00:00"},
        {"X-Request-Id": "bad request id"},
    ],
)
def test_invalid_headers_are_400(monkeypatch: pytest.MonkeyPatch, override: dict[str, str | None]) -> None:
    fake = _fake_service(monkeypatch, FakeService())
    client = _make_client(monkeypatch)
    response = client.post(internal.TRIGGER_PATH, headers=_headers(**override), content=b"{}")
    assert response.status_code == 400
    assert response.content == b""
    assert fake.calls == []


def test_pod_namespace_setting_is_enforced(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _fake_service(monkeypatch, FakeService())
    client = _make_client(monkeypatch, pod_namespace="hr-certflow-release")
    response = client.post(internal.TRIGGER_PATH, headers=_headers(), content=b"{}")
    assert response.status_code == 400
    assert fake.calls == []


def test_alias_headers_and_manual_trigger_are_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _fake_service(monkeypatch, FakeService())
    client = _make_client(monkeypatch)
    headers = _headers(
        **{
            "X-Idempotency-Key": None,
            "X-CronJob-Name": None,
            "X-Trigger-Type": None,
            "X-Scheduled-At": None,
            "X-Request-Id": None,
            "X-Job-Idempotency-Key": f"{JOB}:manual:manual-job-42",
            "X-Job-Name": CRONJOB,
            "X-Job-Trigger-Type": "manual",
            "X-Job-Scheduled-At": "2026-01-01T00:00:00+00:00",
        }
    )
    response = client.post(internal.TRIGGER_PATH, headers=headers, content=b"{}")
    assert response.status_code == 200
    request = fake.calls[0]
    assert request.trigger_type == "manual"
    assert request.idempotency_key == f"{JOB}:manual:manual-job-42"


def test_manual_trigger_requires_manual_idempotency_shape(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _fake_service(monkeypatch, FakeService())
    client = _make_client(monkeypatch)
    response = client.post(
        internal.TRIGGER_PATH,
        headers=_headers(**{"X-Trigger-Type": "manual", "X-Idempotency-Key": f"{JOB}:1735689600"}),
        content=b"{}",
    )
    assert response.status_code == 400
    assert fake.calls == []


def test_oversized_body_is_400(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _fake_service(monkeypatch, FakeService())
    client = _make_client(monkeypatch)
    response = client.post(internal.TRIGGER_PATH, headers=_headers(), content=b"x" * (64 * 1024 + 1))
    assert response.status_code == 400
    assert fake.calls == []


def test_non_post_is_405_and_unknown_internal_path_is_404(monkeypatch: pytest.MonkeyPatch) -> None:
    _make_client(monkeypatch)
    client = _make_client(monkeypatch)
    assert client.get(internal.TRIGGER_PATH, headers=_headers()).status_code == 405
    unknown = client.post("/_internal/scheduler/unknown/trigger", headers=_headers(), content=b"{}")
    assert unknown.status_code == 404


def test_service_exception_returns_500_without_leaking_token(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_service(monkeypatch, FakeService(exc=RuntimeError("boom-secret-detail")))
    client = _make_client(monkeypatch)
    response = client.post(internal.TRIGGER_PATH, headers=_headers(), content=b"{}")
    assert response.status_code == 500
    body = response.json()
    assert body["status"] == "FAILED"
    assert body["error_code"] == "INTERNAL_ERROR"
    assert "boom-secret-detail" not in response.text
    assert TOKEN not in response.text


def test_structured_logs_align_fields_and_never_leak_token(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _fake_service(monkeypatch, FakeService())
    client = _make_client(monkeypatch)
    with caplog.at_level(logging.INFO, logger="app.api.routes.internal"):
        assert client.post(internal.TRIGGER_PATH, headers=_headers(), content=b"{}").status_code == 200
        rejected = client.post(
            internal.TRIGGER_PATH,
            headers=_headers(Authorization="Bearer wrong-token"),
            content=b"{}",
        )
        assert rejected.status_code == 401
    text = "\n".join(record.getMessage() for record in caplog.records)
    assert '"event":"trigger.result"' in text
    assert '"event":"trigger.rejected"' in text
    assert '"run_id":"run-12345678"' in text
    assert f'"idempotency_key":"{JOB}:1735689600"' in text
    assert '"trigger_type":"scheduled"' in text
    assert '"http_status":200' in text
    assert '"error_code":"UNAUTHENTICATED"' in text
    assert TOKEN not in text
    assert "wrong-token" not in text
    assert "Bearer" not in text

def test_access_sdk_mode_exempts_only_trigger_from_session_csrf(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _fake_service(monkeypatch, FakeService())
    monkeypatch.setenv("APP_ENV", "dev")
    monkeypatch.setenv("AUTH_REQUIRED", "false")
    monkeypatch.setenv("APP_ID", "hr-certflow")
    monkeypatch.setenv("PUBLIC_BASE_URL", "http://testserver/hr-certflow-dev")
    monkeypatch.setenv("OIDC_ISSUER_URL", "http://issuer.test")
    monkeypatch.setenv("OIDC_ISSUER_KEY", "hydra-jiaxing-company")
    monkeypatch.setenv("OIDC_CLIENT_ID", "hr-certflow-dev")
    monkeypatch.setenv("OIDC_CLIENT_SECRET", "test-only-secret")
    monkeypatch.setenv("AUTHZ_BASE_URL", "http://authz.test")
    monkeypatch.setenv("SESSION_CHECK_INTERVAL_SECONDS", "3600")
    monkeypatch.setenv("CERT_EXPIRY_CRONJOB_EXTERNAL_ENABLED", "true")
    monkeypatch.setenv("COMPANY_SCHEDULER_TRIGGER_TOKEN", TOKEN)
    monkeypatch.setenv("COMPANY_SCHEDULER_JOB_NAME", JOB)
    for key in ("MOCK_MODE", "MOCK_FIXTURE_PATH", "SESSION_STORE_URL"):
        monkeypatch.delenv(key, raising=False)
    get_settings.cache_clear()
    app = create_app()
    assert internal.TRIGGER_PATH in app.state.jxccs_access.config.csrf_exempt_paths
    with TestClient(app, client=("testclient", 50000)) as client:
        response = client.post(internal.TRIGGER_PATH, headers=_headers(), content=b"{}")
    assert response.status_code == 200
    assert len(fake.calls) == 1
