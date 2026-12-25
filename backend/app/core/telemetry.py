"""Opt-in OpenTelemetry tracing for HR CertFlow.

The module is fail-open and no-op by default:

* ``OTEL_ENABLED`` defaults to ``false``; nothing is exported unless it is
  explicitly turned on *and* an OTLP endpoint (or a test exporter) exists.
* Construction, instrumentation, and shutdown never raise into the request or
  task path.
* Export tuples are scrubbed immediately before they leave the process. HR
  employee data is strongly sensitive, so request/response bodies, headers
  (``Authorization``, ``Cookie``, ``Location``, ...), query strings, exception
  messages, SQL bind parameters, Redis values / keys, and Celery task
  arguments never reach a span.

Only W3C TraceContext is propagated. Baggage stays off so a gateway cannot
smuggle sensitive values through the trace channel.

Celery runs with prefork on the worker image. The SDK's ``BatchSpanProcessor``
starts an export thread, which must never be created in the parent before the
fork. ``app.celery_app`` therefore initialises tracing from
``worker_process_init`` (after fork) and shuts it down from
``worker_process_shutdown``.
"""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, cast
from urllib.parse import urlsplit, urlunsplit

from app.core.config import Settings, get_settings

DEFAULT_API_SERVICE_NAME = "hr-certflow-api"
DEFAULT_WORKER_SERVICE_NAME = "hr-certflow-worker"
DEFAULT_BEAT_SERVICE_NAME = "hr-certflow-beat"
TRACER_NAME = "app.telemetry"

#: Probe and scrape paths that must never create a span. The expression is
#: matched with ``re.search`` against the request URL by the FastAPI
#: instrumentor, so gateway prefixes and versioned health routes are covered.
EXCLUDED_URLS = r"/(health|healthz|ready|readyz|metrics)$"

#: Only these structured, low-cardinality keys may be attached by business code.
ALLOWED_BUSINESS_ATTRIBUTES = frozenset(
    {
        "stage.name",
        "task.name",
        "task.kind",
        "workflow.name",
        "document.kind",
        "document.extension",
        "channel.type",
        "operation.type",
        "operation.result",
        "batch.size",
        "outcome",
    }
)

_HEADER_PREFIXES = ("http.request.header.", "http.response.header.")
_SENSITIVE_KEY_PARTS = (
    "authorization",
    "cookie",
    "token",
    "api_key",
    "api-key",
    "apikey",
    "secret",
    "password",
    "prompt",
    "request.body",
    "response.body",
    "exception",
    "db.parameters",
    "bind_parameters",
    "db.bind",
    "celery.args",
    "celery.kwargs",
    "celery.result",
    "celery.task_args",
    "celery.task_kwargs",
    "celery.retry.reason",
)
_QUERY_KEYS = frozenset({"url.query", "http.query", "url.full_query"})
_SERVER_PATH_KEYS = frozenset(
    {"http.target", "http.url", "url.full", "url.path", "http.path"}
)
_CLIENT_URL_KEYS = frozenset({"http.target", "http.url", "url.full", "url.path"})
_REDIS_STATEMENT_KEYS = ("db.statement", "db.query.text")

# Only explicitly known static route words survive an outbound URL path.
# Anything else (employee names, employee codes, UUIDs, object keys, presigned
# path tokens) is replaced with ``[redacted]``.
_SAFE_PATH_SEGMENTS = frozenset(
    {
        "api",
        "assets",
        "audit",
        "auth",
        "bot",
        "bucket",
        "callbacks",
        "certificates",
        "dashboard",
        "documents",
        "employees",
        "files",
        "health",
        "healthz",
        "hook",
        "internal",
        "login",
        "me",
        "metrics",
        "objects",
        "oidc",
        "ready",
        "readyz",
        "reminders",
        "reports",
        "reviews",
        "run",
        "static",
        "storage",
        "v1",
        "v2",
        "webhooks",
        "workflows",
    }
)

# Resource attributes come from operator-controlled environment variables, but
# a typo can still copy business data into every span. Keep only well-known
# telemetry/identity keys and drop everything else.
_RESOURCE_KEY_PREFIXES = (
    "cloud.",
    "container.",
    "deployment.",
    "host.",
    "k8s.",
    "os.",
    "process.",
    "service.",
    "telemetry.",
)
_RESOURCE_KEY_ALLOWLIST = frozenset(
    {"component", "environment", "project", "runtime", "team", "version"}
)


@dataclass(frozen=True)
class TelemetryConfig:
    enabled: bool
    service_name: str
    traces_endpoint: str
    deployment_environment: str
    sampler: str
    sampler_arg: str

    @property
    def signature(self) -> tuple[str, str, str, str, str]:
        return (
            self.service_name,
            self.traces_endpoint,
            self.deployment_environment,
            self.sampler,
            self.sampler_arg,
        )


@dataclass
class _TelemetryState:
    active: bool = False
    provider: Any | None = None
    tracer: Any | None = None
    signature: tuple[str, str, str, str, str] | None = None
    application: Any | None = None


_STATE = _TelemetryState()
_LOCK = threading.RLock()


def load_telemetry_config(
    settings: Settings | None = None,
    *,
    default_service_name: str = DEFAULT_API_SERVICE_NAME,
) -> TelemetryConfig:
    """Read the opt-in trace settings. ``OTEL_ENABLED`` is the only switch."""

    resolved = settings or get_settings()
    traces_endpoint = _normalize_traces_endpoint(
        resolved.otel_exporter_otlp_traces_endpoint,
        resolved.otel_exporter_otlp_endpoint,
    )
    service_name = (resolved.otel_service_name or default_service_name).strip()
    return TelemetryConfig(
        enabled=resolved.otel_enabled,
        service_name=service_name or default_service_name,
        traces_endpoint=traces_endpoint,
        deployment_environment=(
            os.getenv("OTEL_DEPLOYMENT_ENVIRONMENT", resolved.otel_deployment_environment)
            or ""
        ).strip(),
        sampler=os.getenv("OTEL_TRACES_SAMPLER", "").strip().lower(),
        sampler_arg=os.getenv("OTEL_TRACES_SAMPLER_ARG", "").strip(),
    )


def is_telemetry_active() -> bool:
    return _STATE.active


def configure_telemetry(
    application: Any | None = None,
    settings: Settings | None = None,
    *,
    default_service_name: str = DEFAULT_API_SERVICE_NAME,
    span_exporter: Any | None = None,
    engine: Any | None = None,
) -> Any | None:
    """Instrument the current process and return the active ``TracerProvider``.

    A missing switch, a missing endpoint, or any construction error leaves the
    process in the strict no-op state. Repeated calls with the same
    configuration are idempotent for the same application.
    """

    config = load_telemetry_config(settings, default_service_name=default_service_name)
    if span_exporter is None and (not config.enabled or not config.traces_endpoint):
        _teardown()
        return None

    with _LOCK:
        must_rebuild = (
            span_exporter is not None
            or not _STATE.active
            or _STATE.provider is None
            or _STATE.signature != config.signature
        )
        if must_rebuild and not _rebuild(config, span_exporter, engine):
            return None
        provider = _STATE.provider
        if provider is None:
            return None
        if application is None:
            return provider
        if getattr(application, "_is_instrumented_by_opentelemetry", False):
            _STATE.application = application
            return provider
        try:
            _instrument_fastapi(application, provider)
        except Exception:
            # Instrumentation is best-effort; the app must still start.
            return provider
        _STATE.application = application
        return provider


def configure_celery_worker_telemetry() -> Any | None:
    """Initialise tracing inside a forked Celery worker child."""

    return configure_telemetry(default_service_name=DEFAULT_WORKER_SERVICE_NAME)


def configure_celery_beat_telemetry() -> Any | None:
    """Initialise tracing in the single-process Celery beat scheduler."""

    return configure_telemetry(default_service_name=DEFAULT_BEAT_SERVICE_NAME)


def shutdown_telemetry(timeout_seconds: float = 5.0) -> None:
    """Flush and stop the provider with a bounded wait, then reset state."""

    _teardown(timeout_seconds)


def shutdown_telemetry_for_app(
    application: Any, timeout_seconds: float = 5.0
) -> None:
    """Shut down only when ``application`` owns the process-wide provider.

    A second app's lifespan must not tear tracing down for the app that
    configured it.
    """

    with _LOCK:
        if application is None or _STATE.application is not application:
            return
    _teardown(timeout_seconds)


def reset_telemetry_for_tests() -> None:
    """Explicit reset hook for tests that build several apps in one process."""

    _teardown()


def business_span(
    name: str,
    attributes: Mapping[str, Any] | None = None,
) -> Any:
    """Return a context manager for a custom business span.

    When tracing is off the manager yields ``None`` without touching the OTel
    API, so the disabled path adds no allocation or network work.
    """

    if not _STATE.active or _STATE.tracer is None:
        return _NOOP_SPAN_CONTEXT
    return _active_business_span(name, attributes or {})


def mark_span_error(span: Any | None) -> None:
    """Mark an active business span as failed without recording its message."""

    if span is None:
        return
    try:
        from opentelemetry.trace import Status, StatusCode

        span.set_attribute("outcome", "error")
        span.set_status(Status(StatusCode.ERROR))
    except Exception:
        return


@contextmanager
def _active_business_span(
    name: str,
    attributes: Mapping[str, Any],
) -> Generator[Any | None, None, None]:
    from opentelemetry.trace import Status, StatusCode

    tracer = _STATE.tracer
    if tracer is None:
        yield None
        return
    span = tracer.start_span(
        name,
        attributes=_clean_business_attributes(attributes),
        record_exception=False,
        set_status_on_exception=False,
    )
    span.set_attribute("outcome", "ok")
    with _use_span(span):
        try:
            yield span
        except Exception:
            span.set_attribute("outcome", "error")
            span.set_status(Status(StatusCode.ERROR))
            raise


class _NoopSpanContext:
    def __enter__(self) -> None:
        return None

    def __exit__(self, *_exc: object) -> bool:
        return False


_NOOP_SPAN_CONTEXT = _NoopSpanContext()


def _use_span(span: Any) -> Any:
    from opentelemetry.trace import use_span

    return use_span(span, end_on_exit=True, record_exception=False)


def _clean_business_attributes(attributes: Mapping[str, Any]) -> dict[str, Any]:
    cleaned: dict[str, Any] = {}
    for key, value in attributes.items():
        if key not in ALLOWED_BUSINESS_ATTRIBUTES:
            continue
        if isinstance(value, bool | int | float | str):
            cleaned[key] = value
    return cleaned


def current_trace_ids() -> tuple[str | None, str | None]:
    """Return ``(trace_id, span_id)`` as lowercase hex when a span is active."""

    if not _STATE.active:
        return None, None
    try:
        from opentelemetry import trace

        context = trace.get_current_span().get_span_context()
    except Exception:
        return None, None
    if not context.is_valid or not context.trace_id:
        return None, None
    span_id = format(context.span_id, "016x") if context.span_id else None
    return format(context.trace_id, "032x"), span_id


def current_trace_id_hex() -> str | None:
    trace_id, _span_id = current_trace_ids()
    return trace_id


def current_sampled_trace_id_hex() -> str | None:
    """Return a trace id only when the active span will actually be exported."""

    if not _STATE.active:
        return None
    try:
        from opentelemetry import trace

        context = trace.get_current_span().get_span_context()
    except Exception:
        return None
    if not context.is_valid or not context.trace_id or not context.trace_flags.sampled:
        return None
    return format(context.trace_id, "032x")


class TraceContextLogFilter(logging.Filter):
    """Attach ``trace_id``/``span_id`` to records inside a valid span."""

    def filter(self, record: logging.LogRecord) -> bool:
        trace_id, span_id = current_trace_ids()
        if trace_id:
            record.trace_id = trace_id
            record.span_id = span_id
        return True


class TraceContextFormatter(logging.Formatter):
    """Preserve the wrapped formatter and append trace ids only when present."""

    def __init__(self, base_formatter: logging.Formatter | None = None) -> None:
        super().__init__()
        self._base_formatter = base_formatter or logging.Formatter()

    def format(self, record: logging.LogRecord) -> str:
        rendered = self._base_formatter.format(record)
        trace_id = getattr(record, "trace_id", None)
        if not trace_id:
            return rendered
        span_id = getattr(record, "span_id", None)
        suffix = f" trace_id={trace_id}"
        if span_id:
            suffix += f" span_id={span_id}"
        return f"{rendered}{suffix}"


def install_trace_logging() -> None:
    """Make existing log handlers emit ``trace_id=`` inside a valid span."""

    for name in (
        "",
        "app",
        "uvicorn",
        "uvicorn.access",
        "uvicorn.error",
        "celery",
        "celery.app",
        "celery.app.trace",
        # Celery sets ``celery.task`` to propagate=False and gives it its own
        # handler, so both the logger and that handler need the filter.
        "celery.task",
        "celery.worker",
        "celery.worker.strategy",
        "celery.beat",
    ):
        logger = logging.getLogger(name)
        _attach_filter(logger)
        for handler in list(logger.handlers):
            _wrap_handler(handler)
    if logging.lastResort is not None:
        _wrap_handler(logging.lastResort)


def _attach_filter(logger: logging.Logger | logging.Handler) -> None:
    if not any(isinstance(item, TraceContextLogFilter) for item in logger.filters):
        logger.addFilter(TraceContextLogFilter())


def _wrap_handler(handler: logging.Handler) -> None:
    # Celery may rebuild a task handler's formatter during worker setup. Keep
    # re-checking instead of trusting an "already configured" marker, so a
    # reset formatter is wrapped again and filters never duplicate.
    _attach_filter(handler)
    if not isinstance(handler.formatter, TraceContextFormatter):
        handler.setFormatter(TraceContextFormatter(handler.formatter))


def _normalize_traces_endpoint(traces_endpoint: str, base_endpoint: str) -> str:
    """Resolve the standard OTLP/HTTP signal endpoint.

    ``OTEL_EXPORTER_OTLP_TRACES_ENDPOINT`` is a full endpoint and is used as
    given. A base ``OTEL_EXPORTER_OTLP_ENDPOINT`` gets ``/v1/traces`` appended
    exactly once, matching the exporter's documented contract.
    """

    specific = traces_endpoint.strip()
    if specific:
        return specific
    base = base_endpoint.strip()
    if not base:
        return ""
    parts = urlsplit(base)
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        return ""
    path = parts.path.rstrip("/")
    if not path.endswith("/v1/traces"):
        path = f"{path}/v1/traces"
    return urlunsplit((parts.scheme, parts.netloc, path, "", ""))


def _rebuild(config: TelemetryConfig, span_exporter: Any | None, engine: Any | None) -> bool:
    _teardown()
    try:
        provider, tracer = _build_provider(config, span_exporter, engine)
    except Exception:
        _teardown()
        return False
    _STATE.active = True
    _STATE.provider = provider
    _STATE.tracer = tracer
    _STATE.signature = config.signature
    _install_propagation()
    install_trace_logging()
    return True


def _build_provider(
    config: TelemetryConfig,
    span_exporter: Any | None,
    engine: Any | None,
) -> tuple[Any, Any]:
    from opentelemetry.sdk.resources import SERVICE_NAME, Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor

    exporter = span_exporter if span_exporter is not None else _build_otlp_exporter(config)
    if exporter is None:
        raise RuntimeError("no trace exporter is configured")
    wrapped = _SanitizingSpanExporter(exporter)
    resource_attributes: dict[str, str] = {SERVICE_NAME: config.service_name}
    if config.deployment_environment:
        resource_attributes["deployment.environment.name"] = config.deployment_environment
    provider = TracerProvider(
        resource=_sanitize_resource(Resource.create(resource_attributes)),
        sampler=_build_sampler(config),
        # FastAPI lifespan and Celery's worker_process_shutdown own the single
        # bounded shutdown. The SDK's atexit hook would block process exit on a
        # dead collector.
        shutdown_on_exit=False,
    )
    processor = (
        SimpleSpanProcessor(cast(Any, wrapped))
        if span_exporter is not None
        else BatchSpanProcessor(cast(Any, wrapped))
    )
    provider.add_span_processor(processor)
    _instrument_httpx(provider)
    _instrument_redis(provider)
    _instrument_sqlalchemy(provider, engine)
    _instrument_celery(provider)
    return provider, provider.get_tracer(TRACER_NAME)


def _sanitize_resource(resource: Any) -> Any:
    """Keep only well-known, non-business resource attributes."""

    from opentelemetry.sdk.resources import Resource

    attributes = {
        key: value
        for key, value in dict(resource.attributes).items()
        if _is_safe_resource_key(key)
    }
    return Resource(attributes, schema_url=resource.schema_url)


def _is_safe_resource_key(key: str) -> bool:
    lower = key.lower()
    if lower in _RESOURCE_KEY_ALLOWLIST:
        return True
    return lower.startswith(_RESOURCE_KEY_PREFIXES)


def _build_otlp_exporter(config: TelemetryConfig) -> Any | None:
    try:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        # The exporter resolves OTEL_EXPORTER_OTLP_TRACES_TIMEOUT and headers
        # itself. Construction performs no network I/O.
        return OTLPSpanExporter(endpoint=config.traces_endpoint)
    except Exception:
        return None


def _build_sampler(config: TelemetryConfig) -> Any:
    from opentelemetry.sdk.trace.sampling import (
        ALWAYS_OFF,
        ALWAYS_ON,
        ParentBased,
        TraceIdRatioBased,
    )

    ratio = _ratio(config.sampler_arg)
    sampler_name = config.sampler or "parentbased_always_on"
    if sampler_name == "always_on":
        return ALWAYS_ON
    if sampler_name == "always_off":
        return ALWAYS_OFF
    if sampler_name == "traceidratio":
        return TraceIdRatioBased(ratio)
    if sampler_name == "parentbased_always_off":
        return ParentBased(ALWAYS_OFF)
    if sampler_name == "parentbased_traceidratio":
        return ParentBased(TraceIdRatioBased(ratio))
    # ``jaeger_remote`` needs a remote sampler; fail open to the SDK default.
    return ParentBased(ALWAYS_ON)


def _ratio(value: str) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return 1.0
    return min(max(parsed, 0.0), 1.0)


def _install_propagation() -> None:
    from opentelemetry.propagate import set_global_textmap
    from opentelemetry.trace.propagation.tracecontext import (
        TraceContextTextMapPropagator,
    )

    # TraceContext only: baggage is a separate, easy-to-misuse channel.
    set_global_textmap(TraceContextTextMapPropagator())


def _instrument_fastapi(application: Any, provider: Any) -> None:
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

    FastAPIInstrumentor.instrument_app(
        application,
        tracer_provider=provider,
        excluded_urls=EXCLUDED_URLS,
    )


def _instrument_httpx(provider: Any) -> None:
    try:
        from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor

        instrumentor = HTTPXClientInstrumentor()
        if not instrumentor.is_instrumented_by_opentelemetry:
            instrumentor.instrument(tracer_provider=provider)
    except Exception:
        return


def _instrument_redis(provider: Any) -> None:
    try:
        from opentelemetry.instrumentation.redis import RedisInstrumentor

        instrumentor = RedisInstrumentor()
        if not instrumentor.is_instrumented_by_opentelemetry:
            instrumentor.instrument(tracer_provider=provider)
    except Exception:
        return


def _instrument_sqlalchemy(provider: Any, engine: Any | None) -> None:
    try:
        from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor

        if engine is None:
            from app.db.session import get_engine

            engine = get_engine()
        instrumentor = SQLAlchemyInstrumentor()
        if instrumentor.is_instrumented_by_opentelemetry:
            instrumentor.uninstrument()
        # Defaults never record bind parameters; we also strip db.parameters in
        # the exporter as defence in depth.
        instrumentor.instrument(engine=engine, tracer_provider=provider)
    except Exception:
        return


def _instrument_celery(provider: Any) -> None:
    try:
        from opentelemetry.instrumentation.celery import CeleryInstrumentor

        instrumentor = CeleryInstrumentor()
        if not instrumentor.is_instrumented_by_opentelemetry:
            # Producer spans inject the W3C traceparent into the task headers;
            # consumer spans link the worker task to the same trace.
            instrumentor.instrument(tracer_provider=provider)
    except Exception:
        return


def _teardown(timeout_seconds: float = 5.0) -> None:
    with _LOCK:
        provider = _STATE.provider
        application = _STATE.application
        was_active = _STATE.active
        _STATE.active = False
        _STATE.provider = None
        _STATE.tracer = None
        _STATE.signature = None
        _STATE.application = None
        if not was_active and provider is None:
            return
        _uninstrument_fastapi(application)
        _uninstrument_sqlalchemy()
        _uninstrument_redis()
        _uninstrument_httpx()
        _uninstrument_celery()
        if provider is not None:
            _bounded_shutdown(provider, timeout_seconds)


def _uninstrument_fastapi(application: Any | None) -> None:
    if application is None:
        return
    try:
        from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

        if getattr(application, "_is_instrumented_by_opentelemetry", False):
            FastAPIInstrumentor.uninstrument_app(application)
    except Exception:
        return


def _uninstrument_sqlalchemy() -> None:
    try:
        from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor

        instrumentor = SQLAlchemyInstrumentor()
        if instrumentor.is_instrumented_by_opentelemetry:
            instrumentor.uninstrument()
    except Exception:
        return


def _uninstrument_redis() -> None:
    try:
        from opentelemetry.instrumentation.redis import RedisInstrumentor

        instrumentor = RedisInstrumentor()
        if instrumentor.is_instrumented_by_opentelemetry:
            instrumentor.uninstrument()
    except Exception:
        return


def _uninstrument_httpx() -> None:
    try:
        from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor

        instrumentor = HTTPXClientInstrumentor()
        if instrumentor.is_instrumented_by_opentelemetry:
            instrumentor.uninstrument()
    except Exception:
        return


def _uninstrument_celery() -> None:
    try:
        from opentelemetry.instrumentation.celery import CeleryInstrumentor

        instrumentor = CeleryInstrumentor()
        if instrumentor.is_instrumented_by_opentelemetry:
            instrumentor.uninstrument()
    except Exception:
        return


def _bounded_shutdown(provider: Any, timeout_seconds: float = 5.0) -> None:
    """Flush in a daemon thread so a dead collector cannot block exit."""

    finished = threading.Event()

    def _run() -> None:
        try:
            provider.force_flush(timeout_millis=int(timeout_seconds * 1000))
            provider.shutdown()
        except Exception:
            return
        finally:
            finished.set()

    thread = threading.Thread(target=_run, name="otel-shutdown", daemon=True)
    thread.start()
    finished.wait(timeout_seconds)


class _SanitizingSpanExporter:
    """Scrub export tuples immediately before they leave the process.

    Each span is sanitised independently. One malformed span (for example a
    redirect span whose attributes were mutated by middleware) must not drop
    the whole batch, which is what made 302 traces disappear from Tempo.
    """

    def __init__(self, delegate: Any) -> None:
        self._delegate = delegate

    def export(self, spans: Any) -> Any:
        from opentelemetry.sdk.trace.export import SpanExportResult

        sanitized = []
        for span in spans:
            try:
                sanitized.append(_sanitize_span(span))
            except Exception:
                # Fail open per span: keep exporting the rest of the batch.
                continue
        if not sanitized:
            return SpanExportResult.SUCCESS
        try:
            return self._delegate.export(sanitized)
        except Exception:
            return SpanExportResult.FAILURE

    def shutdown(self) -> None:
        self._delegate.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        flush = getattr(self._delegate, "force_flush", None)
        if callable(flush):
            return bool(flush(timeout_millis))
        return True


def _sanitize_span(span: Any) -> Any:
    from opentelemetry.sdk.trace import Event
    from opentelemetry.trace import SpanKind, Status

    is_server = getattr(span, "kind", None) == SpanKind.SERVER
    raw_attributes = dict(getattr(span, "attributes", {}) or {})
    is_redis = _is_redis_span(raw_attributes)
    cleaned: dict[str, Any] = {}
    for key, value in raw_attributes.items():
        if _is_sensitive_key(key):
            continue
        if is_redis and key in _REDIS_STATEMENT_KEYS:
            command = _redis_command_name(value)
            if command is not None:
                cleaned[key] = command
            continue
        cleaned_value = _sanitize_value(key, value, is_server)
        if cleaned_value is not None:
            cleaned[key] = cleaned_value
    span._attributes = cleaned

    events = []
    for event in getattr(span, "events", ()) or ():
        if _is_sensitive_event(event):
            continue
        event_attributes: dict[str, Any] = {}
        for key, value in dict(getattr(event, "attributes", {}) or {}).items():
            if _is_sensitive_key(key):
                continue
            cleaned_value = _sanitize_value(key, value, is_server)
            if cleaned_value is not None:
                event_attributes[key] = cleaned_value
        events.append(
            Event(
                name=getattr(event, "name", ""),
                attributes=event_attributes,
                timestamp=getattr(event, "timestamp", None),
            )
        )
    span._events = tuple(events)

    status = getattr(span, "status", None)
    if status is not None and getattr(status, "description", None):
        span._status = Status(status.status_code, None)
    return span


def _is_redis_span(attributes: Mapping[str, Any]) -> bool:
    system = attributes.get("db.system") or attributes.get("db.system.name")
    return isinstance(system, str) and system.lower() == "redis"


def _redis_command_name(value: Any) -> str | None:
    """Reduce a Redis statement to its command word.

    The instrumentation formats commands with keys and values, so only the
    first token is safe. Pipeline payloads are reduced to the first command.
    """

    if not isinstance(value, str):
        return None
    token = value.strip().split(None, 1)[0] if value.strip() else ""
    if not token:
        return None
    token = token.split("(", 1)[0].strip()
    return token.upper()[:32] or None


def _is_sensitive_key(key: str) -> bool:
    lower = key.lower()
    if lower.startswith(_HEADER_PREFIXES):
        return True
    if lower in _QUERY_KEYS:
        return True
    return any(part in lower for part in _SENSITIVE_KEY_PARTS)


def _sanitize_value(key: str, value: Any, is_server: bool) -> Any | None:
    if is_server and key in _SERVER_PATH_KEYS:
        # A server path can contain user-supplied identifiers. Keep only the
        # route template (``http.route``) for server spans.
        return None
    if key in _CLIENT_URL_KEYS and isinstance(value, str):
        return _sanitize_outbound_url(value)
    return value


def _sanitize_outbound_url(value: str) -> str:
    """Strip userinfo/query/fragment and redact dynamic path segments."""

    parts = urlsplit(value)
    try:
        port = parts.port
    except ValueError:
        return "/[redacted]"
    if parts.scheme and parts.hostname:
        host = parts.hostname
        host = f"[{host}]" if ":" in host else host
        netloc = f"{host}:{port}" if port is not None else host
        path = _sanitize_path(parts.path)
        return urlunsplit((parts.scheme, netloc, path, "", ""))
    return _sanitize_path(value)


def _sanitize_path(path: str) -> str:
    segments = [segment for segment in path.split("/") if segment]
    if not segments:
        return "/"
    safe_segments = [
        segment if _is_safe_path_segment(segment) else "[redacted]"
        for segment in segments
    ]
    return "/" + "/".join(safe_segments)


def _is_safe_path_segment(segment: str) -> bool:
    return segment.lower() in _SAFE_PATH_SEGMENTS


def _is_sensitive_event(event: Any) -> bool:
    return getattr(event, "name", "") == "exception"
