"""Opt-in read-only Prometheus metrics.

The endpoint is off unless ``METRICS_ENABLED`` is true. A source is allowed only
when its address falls in ``METRICS_ALLOWED_CIDRS``. ``X-Forwarded-For`` is
ignored unless the TCP peer is inside ``METRICS_TRUSTED_PROXY_CIDRS``; a trusted
peer contributes the right-most untrusted forwarded hop, never its own address.
Labels stay on route templates, methods, and status classes.
"""

from __future__ import annotations

import ipaddress
import os
import sys
import time
from collections.abc import Callable, Iterable, Sequence
from typing import Any

from fastapi.routing import iter_route_contexts
from prometheus_client import (
    CONTENT_TYPE_PLAIN_0_0_4,
    CollectorRegistry,
    Counter,
    GCCollector,
    Histogram,
    ProcessCollector,
    generate_latest,
)
from prometheus_client.metrics_core import CounterMetricFamily, GaugeMetricFamily, Metric
from prometheus_client.openmetrics.exposition import (
    CONTENT_TYPE_LATEST as CONTENT_TYPE_OPENMETRICS_1_0_0,
)
from prometheus_client.openmetrics.exposition import (
    generate_latest as generate_openmetrics_latest,
)
from prometheus_client.registry import Collector
from sqlalchemy import Engine, event
from starlette.routing import BaseRoute
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.config import Settings
from app.core.telemetry import current_sampled_trace_id_hex

METRICS_PATH = "/_internal/metrics"
UNMATCHED_ROUTE = "UNMATCHED"
_READ_METHODS = frozenset({"GET", "HEAD"})
_METHOD_LABELS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"})
_POOL_STATES = ("size", "checkedin", "checkedout", "overflow")
_BOUND_ENGINES: set[int] = set()
_QUERY_STARTED = "hr_certflow_query_started"
_Network = ipaddress.IPv4Network | ipaddress.IPv6Network


def install_metrics(app: Any, settings: Settings) -> None:
    """Serve ``/_internal/metrics`` when the switch is on.

    When the switch is off, the same path still answers 404 from this outermost
    middleware. The application auth layer answers every other unknown path
    before routing, so leaving the path unregistered would surface 401 once
    ``AUTH_REQUIRED`` is on. The path is not added to the auth bypass list.
    """
    if not settings.metrics_enabled:
        app.add_middleware(_UnavailableMetricsMiddleware)
        return

    registry = CollectorRegistry()
    _install_runtime_collectors(registry)
    requests = Counter(
        "hr_certflow_http_requests_total",
        "HTTP responses by route template, method, and status class.",
        labelnames=("method", "route", "status_class"),
        registry=registry,
    )
    duration = Histogram(
        "hr_certflow_http_request_duration_seconds",
        "HTTP request duration by route template and method.",
        labelnames=("method", "route"),
        registry=registry,
    )
    query_duration = Histogram(
        "hr_certflow_db_query_duration_seconds",
        "Database statement duration. Statement text is not a label.",
        registry=registry,
    )
    registry.register(_DbPoolCollector(lambda: _runtime_engine(app)))
    _bind_query_timer(_runtime_engine(app), query_duration)
    app.state.metrics_registry = registry
    app.add_middleware(
        MetricsMiddleware,
        routes=app.routes,
        registry=registry,
        requests=requests,
        duration=duration,
        allowed=_networks(settings.metrics_allowed_cidrs),
        trusted=_networks(settings.metrics_trusted_proxy_cidrs),
    )


class _UnavailableMetricsMiddleware:
    """Outermost gate that keeps a disabled metrics path at 404."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope.get("path") == METRICS_PATH:
            await _respond(send, 404, b"")
            return
        await self.app(scope, receive, send)


class MetricsMiddleware:
    """Outermost ASGI middleware: scrape gate plus low-cardinality HTTP series."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        routes: Sequence[BaseRoute],
        registry: CollectorRegistry,
        requests: Counter,
        duration: Histogram,
        allowed: tuple[_Network, ...],
        trusted: tuple[_Network, ...],
    ) -> None:
        self.app = app
        self.routes = routes
        self.registry = registry
        self.requests = requests
        self.duration = duration
        self.allowed = allowed
        self.trusted = trusted
        self.route_templates: dict[int, str] = {}

    def _route_label(self, scope: Scope) -> str:
        """Effective route template of the matched route, or ``UNMATCHED``.

        FastAPI's lazy ``include_router`` leaves the sub-router's own route in
        ``scope["route"]``, whose ``path`` carries none of the include prefixes
        (``/health`` instead of ``/api/v1/health``). The effective templates
        come from ``iter_route_contexts``; they are indexed on first sight of
        an unknown route, so the hot path is a dict lookup.
        """
        route = scope.get("route")
        path = getattr(route, "path", None)
        if not isinstance(path, str) or not path.startswith("/"):
            return UNMATCHED_ROUTE
        template = self.route_templates.get(id(route))
        if template is None:
            templates: dict[int, str] = {}
            for context in iter_route_contexts(self.routes):
                context_path = context.path
                if context_path:
                    templates[id(context.original_route)] = context_path
            self.route_templates = templates
            template = templates.get(id(route), path)
        return template

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        if scope.get("path") == METRICS_PATH:
            await self._serve(scope, send)
            return

        status = 500
        started = time.perf_counter()

        async def wrapped(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = int(message["status"])
            await send(message)

        try:
            await self.app(scope, receive, wrapped)
        finally:
            method = _method_label(str(scope.get("method", "")))
            route = self._route_label(scope)
            self.requests.labels(method, route, _status_class(status)).inc()
            elapsed = time.perf_counter() - started
            trace_id = current_sampled_trace_id_hex()
            if trace_id:
                # Only an exported (sampled) span may back an exemplar;
                # otherwise Tempo cannot resolve the trace id.
                self.duration.labels(method, route).observe(
                    elapsed, exemplar={"trace_id": trace_id}
                )
            else:
                self.duration.labels(method, route).observe(elapsed)

    async def _serve(self, scope: Scope, send: Send) -> None:
        client = _client_address(scope, self.trusted)
        if not _address_allowed(client, self.allowed):
            await _respond(send, 403, b"")
            return
        method = str(scope.get("method", "")).upper()
        if method not in _READ_METHODS:
            await _respond(send, 405, b"", ((b"allow", b"GET, HEAD"),))
            return
        openmetrics = _wants_openmetrics(_header(scope, "accept"))
        if method == "HEAD":
            await _respond(send, 200, b"", _metrics_headers(openmetrics))
            return
        try:
            payload = (
                generate_openmetrics_latest(self.registry)
                if openmetrics
                else generate_latest(self.registry)
            )
        except Exception:
            await _respond(send, 500, b"")
            return
        await _respond(send, 200, payload, _metrics_headers(openmetrics))


class _DbPoolCollector(Collector):
    def __init__(self, engine_getter: Callable[[], Engine | None]) -> None:
        self._engine_getter = engine_getter

    def collect(self) -> Iterable[Metric]:
        family = GaugeMetricFamily(
            "hr_certflow_db_pool_connections",
            "SQLAlchemy pool occupancy. States are size, checkedin, checkedout, and overflow.",
            labels=["state"],
        )
        pool = _pool(self._engine_getter())
        for state in _POOL_STATES:
            family.add_metric([state], _pool_value(pool, state))
        yield family


class _PortableProcessCollector(Collector):
    """Process series when ``/proc`` is unavailable.

    Linux uses :class:`ProcessCollector`. This keeps the same metric names on
    platforms that collector cannot read.
    """

    def collect(self) -> Iterable[Metric]:
        if os.name != "nt":
            return []
        resident, virtual, cpu, started = _windows_process_stats()
        yield GaugeMetricFamily(
            "process_resident_memory_bytes",
            "Resident memory size in bytes.",
            value=resident,
        )
        yield GaugeMetricFamily(
            "process_virtual_memory_bytes",
            "Virtual memory size in bytes.",
            value=virtual,
        )
        yield CounterMetricFamily(
            "process_cpu_seconds_total",
            "Total user and system CPU time spent in seconds.",
            value=cpu,
        )
        yield GaugeMetricFamily(
            "process_start_time_seconds",
            "Start time of the process since unix epoch in seconds.",
            value=started,
        )


def _install_runtime_collectors(registry: CollectorRegistry) -> None:
    process = ProcessCollector(registry=None)
    try:
        samples = list(process.collect())
    except Exception:
        samples = []
    if samples:
        registry.register(process)
    else:
        registry.register(_PortableProcessCollector())
    GCCollector(registry=registry)


def _bind_query_timer(engine: Engine | None, histogram: Histogram) -> None:
    if engine is None:
        return
    marker = id(engine)
    if marker in _BOUND_ENGINES:
        return
    _BOUND_ENGINES.add(marker)

    def _before(conn: Any, *_args: Any) -> None:
        conn.info[_QUERY_STARTED] = time.perf_counter()

    def _after(conn: Any, *_args: Any) -> None:
        started = conn.info.pop(_QUERY_STARTED, None)
        if isinstance(started, float):
            histogram.observe(time.perf_counter() - started)

    event.listen(engine, "before_cursor_execute", _before)
    event.listen(engine, "after_cursor_execute", _after)


def _runtime_engine(app: Any) -> Engine | None:
    state = getattr(app, "state", None)
    configured = getattr(state, "metrics_engine", None)
    if isinstance(configured, Engine):
        return configured
    from app.db.session import get_engine

    engine = get_engine()
    if isinstance(engine, Engine):
        return engine
    return None


def _pool(engine: Engine | None) -> Any:
    if engine is None:
        return None
    return getattr(engine, "pool", None)


def _pool_value(pool: Any, name: str) -> float:
    if pool is None:
        return 0.0
    reader = getattr(pool, name, None)
    if not callable(reader):
        return 0.0
    try:
        return float(reader())
    except Exception:
        return 0.0


def _networks(raw: str) -> tuple[_Network, ...]:
    networks: list[_Network] = []
    for part in raw.split(","):
        item = part.strip()
        if item:
            networks.append(ipaddress.ip_network(item, strict=False))
    return tuple(networks)


def _client_address(scope: Scope, trusted: tuple[_Network, ...]) -> str:
    peer = _peer(scope)
    if not trusted or not _address_in(peer, trusted):
        return peer
    for hop in reversed(_forwarded_hops(scope)):
        if _address_in(hop, trusted):
            continue
        try:
            ipaddress.ip_address(hop)
        except ValueError:
            return ""
        return hop
    return ""


def _peer(scope: Scope) -> str:
    client = scope.get("client")
    if not client:
        return ""
    return str(client[0])


def _forwarded_hops(scope: Scope) -> list[str]:
    raw = _header(scope, "x-forwarded-for")
    hops: list[str] = []
    for part in raw.split(","):
        hop = _strip_hop(part.strip())
        if hop:
            hops.append(hop)
    return hops


def _strip_hop(value: str) -> str:
    if value.startswith("["):
        end = value.find("]")
        if end != -1:
            return value[1:end]
    if value.count(":") == 1:
        host, _, port = value.partition(":")
        if port.isdigit():
            return host
    return value


def _wants_openmetrics(accept: str) -> bool:
    """Honor media-range quality values; ``q=0`` explicitly rejects a format."""

    for item in accept.split(","):
        media, _, params = item.partition(";")
        if media.strip().lower() != "application/openmetrics-text":
            continue
        quality = 1.0
        for param in params.split(";"):
            name, _, value = param.strip().partition("=")
            if name.strip().lower() != "q":
                continue
            try:
                quality = float(value)
            except ValueError:
                quality = 0.0
        if quality > 0:
            return True
    return False


def _header(scope: Scope, name: str) -> str:
    target = name.lower().encode("latin-1")
    headers = scope.get("headers")
    if not isinstance(headers, list | tuple):
        return ""
    for key, value in headers:
        if bytes(key).lower() == target:
            return bytes(value).decode("latin-1")
    return ""


def _address_allowed(address: str, networks: tuple[_Network, ...]) -> bool:
    return _address_in(address, networks)


def _address_in(address: str, networks: tuple[_Network, ...]) -> bool:
    if not address or not networks:
        return False
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return any(ip in network for network in networks)


def _method_label(method: str) -> str:
    normalized = method.upper()
    if normalized in _METHOD_LABELS:
        return normalized
    return "OTHER"


def _status_class(status: int) -> str:
    if 100 <= status <= 599:
        return f"{status // 100}xx"
    return "other"


def _metrics_headers(openmetrics: bool = False) -> tuple[tuple[bytes, bytes], ...]:
    content_type = (
        CONTENT_TYPE_OPENMETRICS_1_0_0 if openmetrics else CONTENT_TYPE_PLAIN_0_0_4
    )
    return (
        (b"content-type", content_type.encode("latin-1")),
        (b"cache-control", b"no-store"),
    )


async def _respond(
    send: Send,
    status: int,
    body: bytes,
    extra: tuple[tuple[bytes, bytes], ...] = (),
) -> None:
    headers = [*extra, (b"content-length", str(len(body)).encode("ascii"))]
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body, "more_body": False})


def _windows_process_stats() -> tuple[float, float, float, float]:
    # WinDLL exists only on Windows. The platform check lets ty drop this body
    # when it checks the Linux target used in CI.
    if sys.platform != "win32":
        msg = "process times are unavailable"
        raise OSError(msg)

    import ctypes
    from ctypes import wintypes

    class _FileTime(ctypes.Structure):
        _fields_ = (("low", wintypes.DWORD), ("high", wintypes.DWORD))

    class _MemoryCounters(ctypes.Structure):
        _fields_ = (
            ("cb", wintypes.DWORD),
            ("page_fault_count", wintypes.DWORD),
            ("peak_working_set_size", ctypes.c_size_t),
            ("working_set_size", ctypes.c_size_t),
            ("quota_peak_paged_pool_usage", ctypes.c_size_t),
            ("quota_paged_pool_usage", ctypes.c_size_t),
            ("quota_peak_non_paged_pool_usage", ctypes.c_size_t),
            ("quota_non_paged_pool_usage", ctypes.c_size_t),
            ("pagefile_usage", ctypes.c_size_t),
            ("peak_pagefile_usage", ctypes.c_size_t),
            ("private_usage", ctypes.c_size_t),
        )

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    psapi = ctypes.WinDLL("psapi", use_last_error=True)
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.GetProcessTimes.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(_FileTime),
        ctypes.POINTER(_FileTime),
        ctypes.POINTER(_FileTime),
        ctypes.POINTER(_FileTime),
    ]
    kernel32.GetProcessTimes.restype = wintypes.BOOL
    psapi.GetProcessMemoryInfo.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(_MemoryCounters),
        wintypes.DWORD,
    ]
    psapi.GetProcessMemoryInfo.restype = wintypes.BOOL

    handle = kernel32.GetCurrentProcess()
    created, exited, kernel, user = _FileTime(), _FileTime(), _FileTime(), _FileTime()
    if not kernel32.GetProcessTimes(
        handle,
        ctypes.byref(created),
        ctypes.byref(exited),
        ctypes.byref(kernel),
        ctypes.byref(user),
    ):
        msg = "process times are unavailable"
        raise OSError(msg)
    memory = _MemoryCounters()
    memory.cb = ctypes.sizeof(memory)
    if not psapi.GetProcessMemoryInfo(handle, ctypes.byref(memory), memory.cb):
        msg = "process memory is unavailable"
        raise OSError(msg)

    def _seconds(stamp: _FileTime) -> float:
        ticks = (int(stamp.high) << 32) | int(stamp.low)
        return ticks / 10_000_000

    return (
        float(memory.working_set_size),
        float(memory.pagefile_usage),
        _seconds(user) + _seconds(kernel),
        _seconds(created) - 11_644_473_600,
    )
