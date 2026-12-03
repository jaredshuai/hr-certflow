"""Opt-in OpenTelemetry tracing: no-op default, redaction, fork safety, 302.

Everything here is offline. The exporter is always an
``InMemorySpanExporter`` (or a tiny recorder), so the suite never opens a
socket to a collector.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Iterator
from io import StringIO
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from celery import Celery
from celery import signals as celery_signals
from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse
from fastapi.testclient import TestClient
from opentelemetry.sdk.trace.export import SpanExportResult
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind
from sqlalchemy import create_engine, text
from sqlalchemy.pool import StaticPool

import app.celery_app as celery_module
from app.core.config import Settings, get_settings
from app.core.metrics import METRICS_PATH
from app.core.telemetry import (
    DEFAULT_BEAT_SERVICE_NAME,
    DEFAULT_WORKER_SERVICE_NAME,
    TraceContextFormatter,
    TraceContextLogFilter,
    _normalize_traces_endpoint,
    _SanitizingSpanExporter,
    configure_celery_beat_telemetry,
    configure_celery_worker_telemetry,
    configure_telemetry,
    current_sampled_trace_id_hex,
    current_trace_id_hex,
    is_telemetry_active,
    reset_telemetry_for_tests,
    shutdown_telemetry,
    shutdown_telemetry_for_app,
)
from app.main import create_app
from app.services.notifications import NotificationMessage, NotificationRouter

_TRACE_ID = "4bf92f3577b34da6a3ce929d0e0e4736"
_PARENT_SPAN_ID = "00f067aa0ba902b7"
_SENSITIVE = "raw-secret-must-not-leak"
_EMPLOYEE = "张敏感"
_ALLOWED = "127.0.0.1/32"

_OTEL_ENV = (
    "OTEL_ENABLED",
    "OTEL_SERVICE_NAME",
    "OTEL_EXPORTER_OTLP_ENDPOINT",
    "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT",
    "OTEL_DEPLOYMENT_ENVIRONMENT",
    "OTEL_TRACES_SAMPLER",
    "OTEL_TRACES_SAMPLER_ARG",
    "OTEL_RESOURCE_ATTRIBUTES",
    "METRICS_ENABLED",
    "METRICS_ALLOWED_CIDRS",
    "METRICS_TRUSTED_PROXY_CIDRS",
)


@pytest.fixture(autouse=True)
def _clean_telemetry(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for name in _OTEL_ENV:
        monkeypatch.delenv(name, raising=False)
    get_settings.cache_clear()
    reset_telemetry_for_tests()
    yield
    reset_telemetry_for_tests()
    get_settings.cache_clear()


def _enable(monkeypatch: pytest.MonkeyPatch, **overrides: str) -> None:
    monkeypatch.setenv("OTEL_ENABLED", "true")
    for key, value in overrides.items():
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()


def _client(app: FastAPI, host: str = "127.0.0.1") -> TestClient:
    return TestClient(app, client=(host, 50000), raise_server_exceptions=False)


def _span_values(span: object) -> list[str]:
    attributes = dict(getattr(span, "attributes", {}) or {})
    values = [str(getattr(span, "name", ""))]
    values.extend(str(value) for value in attributes.values())
    status = getattr(span, "status", None)
    if status is not None and getattr(status, "description", None):
        values.append(str(status.description))
    for event in getattr(span, "events", ()) or ():
        values.append(str(getattr(event, "name", "")))
        values.extend(
            str(value) for value in dict(getattr(event, "attributes", {}) or {}).values()
        )
    return values


def _add_traced_route(app: FastAPI, engine: Any) -> None:
    @app.get("/traced")
    def traced() -> dict[str, bool]:
        with engine.connect() as connection:
            connection.execute(text("SELECT :value"), {"value": "hello"})
        return {"ok": True}


def _sqlite_engine() -> Any:
    return create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )


def test_disabled_by_default_is_a_strict_no_op(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _explode(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("the exporter must not be built while disabled")

    monkeypatch.setattr("app.core.telemetry._build_otlp_exporter", _explode)
    app = create_app()
    with TestClient(app) as client:
        response = client.get("/api/v1/health")
    assert response.status_code == 200
    assert is_telemetry_active() is False
    assert getattr(app, "_is_instrumented_by_opentelemetry", False) is False
    assert current_trace_id_hex() is None


def test_enabled_without_endpoint_is_a_no_op(monkeypatch: pytest.MonkeyPatch) -> None:
    _enable(monkeypatch)
    app = create_app()
    assert is_telemetry_active() is False
    assert getattr(app, "_is_instrumented_by_opentelemetry", False) is False
    with TestClient(app) as client:
        assert client.get("/api/v1/health").status_code == 200


def test_otlp_endpoint_normalization() -> None:
    assert (
        _normalize_traces_endpoint("", "http://collector.example:4318")
        == "http://collector.example:4318/v1/traces"
    )
    assert (
        _normalize_traces_endpoint("", "http://collector.example:4318/")
        == "http://collector.example:4318/v1/traces"
    )
    assert (
        _normalize_traces_endpoint("", "http://collector.example:4318/v1/traces")
        == "http://collector.example:4318/v1/traces"
    )
    assert (
        _normalize_traces_endpoint("", "http://collector.example:4318/base")
        == "http://collector.example:4318/base/v1/traces"
    )
    assert (
        _normalize_traces_endpoint(
            "https://collector.example/custom/traces",
            "http://ignored.example:4318",
        )
        == "https://collector.example/custom/traces"
    )
    assert _normalize_traces_endpoint("", "") == ""
    assert _normalize_traces_endpoint("", "collector:4318") == ""


def test_fail_open_when_exporter_cannot_be_built(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _enable(monkeypatch, OTEL_EXPORTER_OTLP_ENDPOINT="http://collector.invalid:4318")
    monkeypatch.setattr("app.core.telemetry._build_otlp_exporter", lambda _config: None)
    app = create_app()
    with TestClient(app) as client:
        assert client.get("/api/v1/health").status_code == 200
    assert is_telemetry_active() is False


def test_traceparent_links_fastapi_sqlalchemy_and_business_span(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _enable(monkeypatch)
    exporter = InMemorySpanExporter()
    engine = _sqlite_engine()
    app = create_app(span_exporter=exporter, telemetry_engine=engine)
    _add_traced_route(app, engine)
    headers = {"traceparent": f"00-{_TRACE_ID}-{_PARENT_SPAN_ID}-01"}
    try:
        with TestClient(app, headers=headers) as client:
            exporter.clear()
            assert client.get("/traced").status_code == 200
    finally:
        engine.dispose()

    spans = exporter.get_finished_spans()
    assert spans
    assert {span.context.trace_id for span in spans} == {int(_TRACE_ID, 16)}
    server = [span for span in spans if span.kind.name == "SERVER"]
    assert any(
        dict(span.attributes or {}).get("http.route") == "/traced" for span in server
    )
    database = [span for span in spans if dict(span.attributes or {}).get("db.system")]
    assert database, "SQLAlchemy must contribute a span to the same trace"


def test_probes_and_metrics_are_not_traced(monkeypatch: pytest.MonkeyPatch) -> None:
    _enable(monkeypatch)
    monkeypatch.setenv("METRICS_ENABLED", "true")
    monkeypatch.setenv("METRICS_ALLOWED_CIDRS", _ALLOWED)
    get_settings.cache_clear()
    exporter = InMemorySpanExporter()
    app = create_app(span_exporter=exporter)
    with _client(app) as client:
        exporter.clear()
        assert client.get("/api/v1/health").status_code == 200
        assert client.get("/_internal/healthz").status_code == 204
        assert client.get(METRICS_PATH).status_code == 200
    assert exporter.get_finished_spans() == ()


def test_redirect_response_is_exported_without_location_or_query(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _enable(monkeypatch)
    exporter = InMemorySpanExporter()
    app = create_app(span_exporter=exporter)

    @app.get("/redirect")
    def redirect() -> RedirectResponse:
        return RedirectResponse(
            f"/target?access_token={_SENSITIVE}&token={_SENSITIVE}",
            status_code=302,
            headers={"Location": f"/target?access_token={_SENSITIVE}"},
        )

    with TestClient(app, follow_redirects=False) as client:
        exporter.clear()
        response = client.get(f"/redirect?access_token={_SENSITIVE}&token={_SENSITIVE}")
    assert response.status_code == 302

    spans = exporter.get_finished_spans()
    assert spans, "a 302 server span must still be exported"
    server = [span for span in spans if span.kind.name == "SERVER"]
    assert len(server) == 1
    attributes = dict(server[0].attributes or {})
    assert attributes["http.route"] == "/redirect"
    assert attributes["http.status_code"] == 302
    assert not any(key.startswith("http.response.header.") for key in attributes)
    joined = "\n".join(value for span in spans for value in _span_values(span))
    assert _SENSITIVE not in joined
    assert "Location" not in joined


def test_sensitive_payloads_never_reach_a_span(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _enable(monkeypatch)
    exporter = InMemorySpanExporter()
    engine = _sqlite_engine()
    app = create_app(span_exporter=exporter, telemetry_engine=engine)

    @app.post("/sensitive")
    async def sensitive(request: Request) -> dict[str, bool]:
        body = await request.json()
        with engine.connect() as connection:
            connection.execute(text("SELECT :secret"), {"secret": body["secret"]})
        return {"ok": True}

    headers = {
        "Authorization": f"Bearer {_SENSITIVE}",
        "X-Auth-Token": _SENSITIVE,
        "X-Auth-Session": _SENSITIVE,
        "Cookie": f"session={_SENSITIVE}",
        "Content-Type": "application/json",
    }
    try:
        with TestClient(app) as client:
            exporter.clear()
            response = client.post(
                f"/sensitive?access_token={_SENSITIVE}&token={_SENSITIVE}",
                headers=headers,
                content=f'{{"secret": "{_SENSITIVE}", "name": "{_EMPLOYEE}"}}',
            )
        assert response.status_code == 200
    finally:
        engine.dispose()

    spans = exporter.get_finished_spans()
    assert spans
    for span in spans:
        for value in _span_values(span):
            assert _SENSITIVE not in value
            assert _EMPLOYEE not in value
        attributes = dict(span.attributes or {})
        assert "db.parameters" not in attributes
        assert not any(key.startswith("http.request.header.") for key in attributes)
        assert not any(key.startswith("http.response.header.") for key in attributes)
        if span.kind.name == "SERVER":
            assert "http.target" not in attributes
            assert "http.url" not in attributes
            assert "url.path" not in attributes


def test_outbound_urls_and_non_exception_events_are_redacted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _enable(monkeypatch)
    exporter = InMemorySpanExporter()
    provider = configure_telemetry(None, span_exporter=exporter)
    assert provider is not None

    english_url = (
        "https://user:password@storage.example.invalid/bucket/bidder-a.pdf"
        "?X-Amz-Signature=SECRETSIG&token=SECRETTOKEN"
    )
    chinese_url = (
        "https://storage.example.invalid/bucket/投标文件-投标人A.pdf"
        "?token=SECRETTOKEN#fragment"
    )

    tracer = provider.get_tracer("test.telemetry")
    with tracer.start_as_current_span("HTTP GET", kind=SpanKind.CLIENT) as span:
        span.set_attribute("http.url", english_url)
        span.set_attribute("url.full", english_url)
        span.set_attribute("url.path", "/employees/zhangsan")
        span.set_attribute("http.target", "/bucket/bidder-a.pdf?token=SECRETTOKEN")
        span.set_attribute("http.request.header.authorization", "Bearer SECRETTOKEN")
        span.add_event(
            "upload",
            {
                "url.full": chinese_url,
                "http.request.header.authorization": "Bearer SECRETTOKEN",
                "safe": "kept",
            },
        )

    spans = exporter.get_finished_spans()
    assert spans
    joined = "\n".join(value for span in spans for value in _span_values(span))
    for forbidden in (
        "bidder-a.pdf",
        "投标文件",
        "投标人A",
        "SECRETSIG",
        "SECRETTOKEN",
        "X-Amz-Signature",
        "fragment",
        "password",
        "zhangsan",
    ):
        assert forbidden not in joined

    client_spans = [span for span in spans if span.kind.name == "CLIENT"]
    assert client_spans
    for client_span in client_spans:
        attributes = dict(client_span.attributes or {})
        rendered_url = str(attributes.get("http.url") or attributes.get("url.full") or "")
        assert "[redacted]" in rendered_url
        assert "storage.example.invalid" in rendered_url
        assert "user" not in rendered_url
        assert "password" not in rendered_url
        assert str(attributes.get("url.path", "")) == "/employees/[redacted]"
        assert str(attributes.get("http.target", "")) == "/bucket/[redacted]"

    events = [event for span in spans for event in span.events]
    upload = next(event for event in events if event.name == "upload")
    upload_attributes = dict(upload.attributes or {})
    assert upload_attributes["safe"] == "kept"
    assert "http.request.header.authorization" not in upload_attributes
    rendered_event_url = str(upload_attributes.get("url.full", ""))
    assert "[redacted]" in rendered_event_url
    assert "投标" not in rendered_event_url
    assert "SECRETTOKEN" not in rendered_event_url


def test_httpx_client_spans_are_created_and_redacted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _enable(monkeypatch)
    exporter = InMemorySpanExporter()
    provider = configure_telemetry(None, span_exporter=exporter)
    assert provider is not None

    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - stdlib naming
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"ok": true}')

        def log_message(self, *_args: object) -> None:
            return None

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        with httpx.Client() as client:
            response = client.get(
                f"http://127.0.0.1:{port}/bucket/投标文件.pdf?token=SECRETTOKEN",
                headers={"Authorization": "Bearer SECRETTOKEN"},
            )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
    assert response.status_code == 200

    spans = exporter.get_finished_spans()
    assert spans
    client_spans = [span for span in spans if span.kind.name == "CLIENT"]
    assert client_spans
    attributes = dict(client_spans[0].attributes or {})
    rendered_url = str(attributes.get("http.url") or attributes.get("url.full") or "")
    assert "[redacted]" in rendered_url
    assert "投标" not in rendered_url
    assert "SECRETTOKEN" not in rendered_url
    assert not any(key.startswith("http.request.header.") for key in attributes)


def test_redis_statements_are_reduced_to_the_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _enable(monkeypatch)
    exporter = InMemorySpanExporter()
    provider = configure_telemetry(None, span_exporter=exporter)
    assert provider is not None
    tracer = provider.get_tracer("test.telemetry")

    with tracer.start_as_current_span("SET", kind=SpanKind.CLIENT) as span:
        span.set_attribute("db.system", "redis")
        span.set_attribute(
            "db.statement",
            f"SET employee:{_EMPLOYEE}:{_SENSITIVE} {_SENSITIVE}",
        )
        span.set_attribute(
            "db.query.text",
            f"HSET employee:{_EMPLOYEE} certificate {_SENSITIVE}",
        )

    redis_spans = [
        span
        for span in exporter.get_finished_spans()
        if dict(span.attributes or {}).get("db.system") == "redis"
    ]
    assert len(redis_spans) == 1
    attributes = dict(redis_spans[0].attributes or {})
    assert attributes["db.statement"] == "SET"
    assert attributes["db.query.text"] == "HSET"
    joined = "\n".join(_span_values(redis_spans[0]))
    assert _EMPLOYEE not in joined
    assert _SENSITIVE not in joined


def test_notification_span_marks_failed_channels_but_not_skips(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _enable(monkeypatch)
    exporter = InMemorySpanExporter()
    provider = configure_telemetry(None, span_exporter=exporter)
    assert provider is not None

    settings = Settings(  # ty: ignore[unknown-argument]
        _env_file=None,
        wecom_webhook_url="https://notify.example.invalid/bot/v2/hook/SECRETTOKEN",
    )
    router = NotificationRouter(settings)
    message = NotificationMessage(title="title", content="body", recipients=[])

    def _boom(*_args: object, **_kwargs: object) -> dict:
        raise RuntimeError("webhook boom")

    monkeypatch.setattr(router, "_send_webhook", _boom)
    results = router.send_to_hr(message, ["wecom"])
    assert results[0]["status"] == "failed"

    failed_spans = [
        span for span in exporter.get_finished_spans() if span.name == "notification.send"
    ]
    assert len(failed_spans) == 1
    attributes = dict(failed_spans[0].attributes or {})
    assert attributes["outcome"] == "error"
    assert attributes["batch.size"] == 1

    exporter.clear()
    skipped_results = router.send_to_hr(message, ["email"])
    assert skipped_results[0]["status"] == "skipped"
    skipped_spans = [
        span for span in exporter.get_finished_spans() if span.name == "notification.send"
    ]
    assert len(skipped_spans) == 1
    assert dict(skipped_spans[0].attributes or {})["outcome"] == "ok"


def test_storage_span_keeps_only_operation_and_allowlisted_extension(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _enable(monkeypatch)
    exporter = InMemorySpanExporter()
    provider = configure_telemetry(None, span_exporter=exporter)
    assert provider is not None

    from app.services.storage import ObjectStorage

    class _FakeClient:
        def generate_presigned_url(self, operation: str, **_kwargs: object) -> str:
            return (
                f"https://storage.example.invalid/{operation}/secret-key.pdf"
                "?X-Amz-Signature=SECRETSIG"
            )

    settings = Settings(  # ty: ignore[unknown-argument]
        _env_file=None,
        s3_bucket="bucket",
        s3_endpoint_url="https://storage.example.invalid",
    )
    storage = ObjectStorage(settings)
    monkeypatch.setattr(storage, "_client", lambda: _FakeClient())
    intent = storage.create_upload_intent(
        original_filename=f"{_EMPLOYEE}.pdf",
        content_type="application/pdf",
    )
    assert "SECRETSIG" in intent.upload_url

    spans = [
        span for span in exporter.get_finished_spans() if span.name == "storage.operation"
    ]
    assert len(spans) == 1
    attributes = dict(spans[0].attributes or {})
    assert attributes["operation.type"] == "upload_intent"
    assert attributes["document.extension"] == ".pdf"
    joined = "\n".join(_span_values(spans[0]))
    assert _EMPLOYEE not in joined
    assert "secret-key" not in joined
    assert "SECRETSIG" not in joined


def test_sanitizing_exporter_fails_open_for_a_single_bad_span(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _enable(monkeypatch)

    class _PoisonedSpan:
        @property
        def attributes(self) -> dict[str, Any]:
            raise RuntimeError("attribute access exploded")

    good = SimpleNamespace(
        kind=SpanKind.CLIENT,
        attributes={"http.url": "https://example.invalid/bucket/file.pdf", "safe": "kept"},
        events=(),
        status=None,
        _attributes={},
        _events=(),
        _status=None,
    )

    class _Recorder:
        def __init__(self) -> None:
            self.batches: list[list[Any]] = []

        def export(self, spans: Any) -> SpanExportResult:
            self.batches.append(list(spans))
            return SpanExportResult.SUCCESS

        def shutdown(self) -> None:
            return None

    recorder = _Recorder()
    sanitizer = _SanitizingSpanExporter(recorder)
    result = sanitizer.export([_PoisonedSpan(), good])
    assert result == SpanExportResult.SUCCESS
    assert len(recorder.batches) == 1
    exported = recorder.batches[0]
    assert len(exported) == 1
    assert exported[0] is good
    sanitized_attributes = exported[0]._attributes
    assert "file.pdf" not in str(sanitized_attributes.get("http.url"))
    assert "[redacted]" in str(sanitized_attributes.get("http.url"))


def test_celery_fork_hooks_exist_and_do_not_configure_the_parent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert is_telemetry_active() is False
    init_receivers = [receiver for _key, receiver in celery_signals.worker_process_init.receivers]
    shutdown_receivers = [
        receiver for _key, receiver in celery_signals.worker_process_shutdown.receivers
    ]
    beat_receivers = [receiver for _key, receiver in celery_signals.beat_init.receivers]
    logger_receivers = [
        receiver for _key, receiver in celery_signals.after_setup_logger.receivers
    ]
    task_logger_receivers = [
        receiver
        for _key, receiver in celery_signals.after_setup_task_logger.receivers
    ]
    assert celery_module._init_worker_telemetry in init_receivers
    assert celery_module._shutdown_worker_telemetry in shutdown_receivers
    assert celery_module._init_beat_telemetry in beat_receivers
    assert celery_module._refresh_logger_telemetry in logger_receivers
    assert celery_module._refresh_task_logger_telemetry in task_logger_receivers

    _enable(monkeypatch, OTEL_EXPORTER_OTLP_ENDPOINT="http://collector.invalid:4318")
    exporter = InMemorySpanExporter()
    monkeypatch.setattr(
        "app.core.telemetry._build_otlp_exporter", lambda _config: exporter
    )
    provider = configure_celery_worker_telemetry()
    assert provider is not None
    assert dict(provider.resource.attributes)["service.name"] == DEFAULT_WORKER_SERVICE_NAME

    reset_telemetry_for_tests()
    monkeypatch.setattr(
        "app.core.telemetry._build_otlp_exporter", lambda _config: exporter
    )
    beat_provider = configure_celery_beat_telemetry()
    assert beat_provider is not None
    assert is_telemetry_active() is True
    assert dict(beat_provider.resource.attributes)["service.name"] == DEFAULT_BEAT_SERVICE_NAME


def test_beat_registers_one_bounded_atexit_flush(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registrations: list[Any] = []
    shutdown_calls: list[float] = []
    monkeypatch.setattr(celery_module, "_BEAT_SHUTDOWN_REGISTERED", False)
    monkeypatch.setattr(celery_module.atexit, "register", registrations.append)
    monkeypatch.setattr(
        celery_module, "configure_celery_beat_telemetry", lambda: object()
    )
    monkeypatch.setattr(
        celery_module,
        "shutdown_telemetry",
        lambda timeout_seconds=5.0: shutdown_calls.append(timeout_seconds),
    )

    celery_module._init_beat_telemetry()
    celery_module._init_beat_telemetry()
    assert len(registrations) == 1

    registrations[0]()
    assert shutdown_calls == [2.0]


def test_api_to_celery_traceparent_propagation_and_argument_redaction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _enable(monkeypatch)
    exporter = InMemorySpanExporter()
    provider = configure_telemetry(None, span_exporter=exporter)
    assert provider is not None

    celery = Celery("otel-test", broker="memory://")

    @celery.task(name="test.otel_task")
    def _otel_task(payload: str) -> str:  # pragma: no cover - never executed
        return payload

    headers: dict[str, Any] = {"id": "task-1"}
    body = ((_SENSITIVE,), {"employee": _EMPLOYEE}, {})
    tracer = provider.get_tracer("test.telemetry")
    with tracer.start_as_current_span("api.request") as parent:
        celery_signals.before_task_publish.send(
            sender=_otel_task,
            body=body,
            headers=headers,
            exchange=None,
            routing_key="otel-test",
            declare=[],
            retry_policy={},
        )
        celery_signals.after_task_publish.send(
            sender=_otel_task,
            body=body,
            headers=headers,
            exchange=None,
            routing_key="otel-test",
        )
        parent_trace_id = parent.get_span_context().trace_id

    traceparent = headers.get("traceparent")
    assert isinstance(traceparent, str)
    trace_id = traceparent.split("-")[1]
    assert int(trace_id, 16) == parent_trace_id

    class _Request(dict[str, Any]):
        def __getattr__(self, name: str) -> Any:
            try:
                return self[name]
            except KeyError as exc:
                raise AttributeError(name) from exc

    class _TaskLike:
        name = "test.otel_task"

        def __init__(self) -> None:
            self.request = _Request({**headers, "hostname": "celery@worker"})

    task = _TaskLike()
    celery_signals.task_prerun.send(sender=task, task_id="task-1", task=task)
    celery_signals.task_postrun.send(sender=task, task_id="task-1", task=task)

    spans = exporter.get_finished_spans()
    assert spans
    assert {span.context.trace_id for span in spans} == {parent_trace_id}
    producer = [span for span in spans if span.kind.name == "PRODUCER"]
    consumer = [span for span in spans if span.kind.name == "CONSUMER"]
    assert producer, "apply_async must create a producer span"
    assert consumer, "worker prerun must create a consumer span"
    for span in spans:
        attributes = dict(span.attributes or {})
        assert "celery.args" not in attributes
        assert "celery.kwargs" not in attributes
        assert "celery.task_args" not in attributes
        assert "celery.task_kwargs" not in attributes
        for value in _span_values(span):
            assert _SENSITIVE not in value
            assert _EMPLOYEE not in value


def test_sdk_atexit_is_disabled_and_hanging_exporter_shutdown_is_bounded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = threading.Event()

    class _HangingExporter:
        def export(self, _spans: object) -> SpanExportResult:
            release.wait(30)
            return SpanExportResult.SUCCESS

        def force_flush(self, _timeout_millis: int = 30000) -> bool:
            release.wait(30)
            return False

        def shutdown(self) -> None:
            release.wait(30)

    _enable(monkeypatch)
    provider = configure_telemetry(None, span_exporter=_HangingExporter())
    assert provider is not None
    assert provider._atexit_handler is None

    started = time.monotonic()
    shutdown_telemetry(timeout_seconds=0.2)
    elapsed = time.monotonic() - started
    release.set()
    assert elapsed < 2.0


def test_logs_carry_trace_id_only_inside_a_valid_span(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _enable(monkeypatch)
    exporter = InMemorySpanExporter()
    provider = configure_telemetry(None, span_exporter=exporter)
    assert provider is not None

    stream = StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(TraceContextFormatter(logging.Formatter("%(message)s")))
    handler.addFilter(TraceContextLogFilter())
    logger = logging.getLogger("app.tests.telemetry")
    logger.handlers = [handler]
    logger.setLevel(logging.INFO)
    logger.propagate = False

    tracer = provider.get_tracer("test.telemetry")
    with tracer.start_as_current_span("logging"):
        logger.info("inside")
    logger.info("outside")

    lines = stream.getvalue().splitlines()
    inside = next(line for line in lines if line.startswith("inside"))
    outside = next(line for line in lines if line.startswith("outside"))
    assert re.search(r"trace_id=[0-9a-f]{32}\b", inside)
    assert "span_id=" in inside
    assert "trace_id=" not in outside
    assert "00000000000000000000000000000000" not in outside
    logger.handlers = []


def test_celery_task_logger_gets_trace_id_without_duplicate_mounts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _enable(monkeypatch)
    exporter = InMemorySpanExporter()
    provider = configure_telemetry(None, span_exporter=exporter)
    assert provider is not None

    from celery.utils.log import get_task_logger

    task_logger = get_task_logger("app.tasks.documents")
    celery_task_logger = logging.getLogger("celery.task")
    stream = StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter("%(message)s"))

    original_handlers = list(celery_task_logger.handlers)
    original_filters = list(celery_task_logger.filters)
    original_propagate = celery_task_logger.propagate
    original_task_level = task_logger.level
    original_celery_level = celery_task_logger.level
    celery_task_logger.handlers = [handler]
    celery_task_logger.propagate = False
    celery_task_logger.setLevel(logging.INFO)
    task_logger.setLevel(logging.INFO)
    try:
        # Celery emits this signal after it installs/rebuilds the task handler.
        celery_module._refresh_task_logger_telemetry()
        celery_module._refresh_task_logger_telemetry()
        tracer = provider.get_tracer("test.telemetry")
        with tracer.start_as_current_span("celery.task"):
            task_logger.info("inside")
        task_logger.info("outside")
    finally:
        celery_task_logger.handlers = original_handlers
        celery_task_logger.filters = original_filters
        celery_task_logger.propagate = original_propagate
        celery_task_logger.setLevel(original_celery_level)
        task_logger.setLevel(original_task_level)

    lines = stream.getvalue().splitlines()
    inside = next(line for line in lines if line.startswith("inside"))
    outside = next(line for line in lines if line.startswith("outside"))
    assert re.search(r"trace_id=[0-9a-f]{32}\b", inside)
    assert "span_id=" in inside
    assert inside.count("trace_id=") == 1
    assert "trace_id=" not in outside
    assert "00000000000000000000000000000000" not in outside


def test_metrics_accept_text_and_openmetrics_with_sampled_trace_exemplar(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _enable(monkeypatch)
    monkeypatch.setenv("METRICS_ENABLED", "true")
    monkeypatch.setenv("METRICS_ALLOWED_CIDRS", _ALLOWED)
    get_settings.cache_clear()
    exporter = InMemorySpanExporter()
    engine = _sqlite_engine()
    app = create_app(span_exporter=exporter, telemetry_engine=engine)
    _add_traced_route(app, engine)

    try:
        with _client(app) as client:
            exporter.clear()
            assert client.get("/traced").status_code == 200
            traced_span = next(
                span
                for span in exporter.get_finished_spans()
                if span.kind.name == "SERVER"
            )
            trace_id = f"{traced_span.context.trace_id:032x}"
            plain = client.get(METRICS_PATH)
            openmetrics = client.get(
                METRICS_PATH,
                headers={"Accept": "application/openmetrics-text; version=1.0.0"},
            )
            rejected = client.get(
                METRICS_PATH,
                headers={"Accept": "application/openmetrics-text;q=0"},
            )
    finally:
        engine.dispose()

    assert rejected.status_code == 200
    assert rejected.headers["content-type"].startswith("text/plain")
    assert "version=0.0.4" in rejected.headers["content-type"]
    assert plain.status_code == 200
    assert plain.headers["content-type"].startswith("text/plain")
    assert "version=0.0.4" in plain.headers["content-type"]
    assert "hr_certflow_http_request_duration_seconds" in plain.text

    assert openmetrics.status_code == 200
    assert openmetrics.headers["content-type"].startswith("application/openmetrics-text")
    assert "hr_certflow_http_request_duration_seconds" in openmetrics.text
    assert f'trace_id="{trace_id}"' in openmetrics.text


def test_unsampled_request_does_not_emit_prometheus_exemplar(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _enable(monkeypatch, OTEL_TRACES_SAMPLER="always_off")
    monkeypatch.setenv("METRICS_ENABLED", "true")
    monkeypatch.setenv("METRICS_ALLOWED_CIDRS", _ALLOWED)
    get_settings.cache_clear()
    exporter = InMemorySpanExporter()
    engine = _sqlite_engine()
    app = create_app(span_exporter=exporter, telemetry_engine=engine)
    _add_traced_route(app, engine)

    try:
        with _client(app) as client:
            exporter.clear()
            assert client.get("/traced").status_code == 200
            openmetrics = client.get(
                METRICS_PATH,
                headers={"Accept": "application/openmetrics-text; version=1.0.0"},
            )
    finally:
        engine.dispose()

    assert openmetrics.status_code == 200
    assert exporter.get_finished_spans() == ()
    assert 'trace_id="' not in openmetrics.text
    assert current_sampled_trace_id_hex() is None


def test_resource_attributes_and_deployment_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _enable(
        monkeypatch,
        OTEL_SERVICE_NAME="hr-certflow-test-api",
        OTEL_DEPLOYMENT_ENVIRONMENT="pilot",
        OTEL_RESOURCE_ATTRIBUTES=(
            f"team=hr-certflow,employee.name={_EMPLOYEE},api_key={_SENSITIVE}"
        ),
    )
    exporter = InMemorySpanExporter()
    engine = _sqlite_engine()
    app = create_app(span_exporter=exporter, telemetry_engine=engine)
    _add_traced_route(app, engine)
    try:
        with TestClient(app) as client:
            exporter.clear()
            assert client.get("/traced").status_code == 200
    finally:
        engine.dispose()

    resources = {span.resource for span in exporter.get_finished_spans()}
    assert resources
    for resource in resources:
        attributes = dict(resource.attributes)
        assert attributes["service.name"] == "hr-certflow-test-api"
        assert attributes["deployment.environment.name"] == "pilot"
        assert attributes["team"] == "hr-certflow"
        assert "employee.name" not in attributes
        assert "api_key" not in attributes
        assert _EMPLOYEE not in str(attributes)
        assert _SENSITIVE not in str(attributes)


def test_configure_is_idempotent_for_one_app(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    exporter = InMemorySpanExporter()
    _enable(monkeypatch, OTEL_EXPORTER_OTLP_ENDPOINT="http://collector.invalid:4318")
    monkeypatch.setattr("app.core.telemetry._build_otlp_exporter", lambda _config: exporter)
    app = FastAPI()
    provider = configure_telemetry(app)
    again = configure_telemetry(app)
    assert provider is not None
    assert again is provider
    assert getattr(app, "_is_instrumented_by_opentelemetry", False) is True


def test_lifespan_shutdown_only_applies_to_the_owning_app(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    exporter = InMemorySpanExporter()
    _enable(monkeypatch)
    owner = FastAPI()
    other = FastAPI()
    assert configure_telemetry(owner, span_exporter=exporter) is not None

    shutdown_telemetry_for_app(other)
    assert is_telemetry_active() is True

    shutdown_telemetry_for_app(owner)
    assert is_telemetry_active() is False


def test_telemetry_settings_read_environment_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OTEL_ENABLED", "true")
    monkeypatch.setenv("OTEL_SERVICE_NAME", "hr-certflow-env-api")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://collector.example:4318")
    monkeypatch.setenv("OTEL_DEPLOYMENT_ENVIRONMENT", "dev")
    settings = Settings(_env_file=None, app_env="local")  # ty: ignore[unknown-argument]
    assert settings.otel_enabled is True
    assert settings.otel_service_name == "hr-certflow-env-api"
    assert settings.otel_exporter_otlp_endpoint == "http://collector.example:4318"
    assert settings.otel_deployment_environment == "dev"


def test_process_role_default_service_names() -> None:
    assert DEFAULT_WORKER_SERVICE_NAME == "hr-certflow-worker"
    assert DEFAULT_BEAT_SERVICE_NAME == "hr-certflow-beat"
