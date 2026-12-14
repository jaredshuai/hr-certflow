"""Helm metrics contract: default renders stay unchanged, opt-in stays private."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
CHART_DIR = REPO_ROOT / "deploy" / "helm" / "hr-certflow"
DEV_VALUES = REPO_ROOT / "deploy" / "gitops" / "dev" / "values.yaml"
RELEASE_VALUES = REPO_ROOT / "deploy" / "gitops" / "release" / "values.yaml"

pytestmark = pytest.mark.skipif(
    shutil.which("helm") is None and not os.getenv("CI"),
    reason="helm CLI not available outside CI",
)

HELM_TIMEOUT_SECONDS = 60
_METRICS_MARKERS = (
    "METRICS_ENABLED",
    "METRICS_ALLOWED_CIDRS",
    "METRICS_TRUSTED_PROXY_CIDRS",
    "/_internal/metrics",
    "api-metrics",
)


def render_chart(*args: str) -> str:
    command = ["helm", "template", "hr-certflow", str(CHART_DIR), *args]
    result = subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=HELM_TIMEOUT_SECONDS,
    )
    assert result.returncode == 0, f"helm template failed: {result.stderr}"
    return result.stdout


def render_chart_fails(*args: str) -> str:
    command = ["helm", "template", "hr-certflow", str(CHART_DIR), *args]
    result = subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=HELM_TIMEOUT_SECONDS,
    )
    assert result.returncode != 0, "helm template should have failed"
    return result.stderr


def _documents(rendered: str) -> list[str]:
    return [part for part in rendered.split("\n---\n") if part.strip()]


def _public_ingress(rendered: str) -> str:
    for document in _documents(rendered):
        if "kind: Ingress" in document and "component: api-metrics" not in document:
            return document
    raise AssertionError("public Ingress was not rendered")


def test_default_templates_do_not_expose_metrics() -> None:
    renders = (
        render_chart("--namespace", "hr-certflow"),
        render_chart("--namespace", "hr-certflow-dev", "-f", str(DEV_VALUES)),
        render_chart("--namespace", "hr-certflow-release", "-f", str(RELEASE_VALUES)),
    )
    for rendered in renders:
        for marker in _METRICS_MARKERS:
            assert marker not in rendered
        public = _public_ingress(rendered)
        assert "/_internal/metrics" not in public
        assert "/_internal/healthz" in rendered
        assert "/api" in public


def test_enabled_service_is_clusterip_and_public_ingress_stays_closed() -> None:
    rendered = render_chart(
        "--namespace",
        "hr-certflow",
        "--set",
        "metrics.enabled=true",
        "--set",
        "metrics.service.enabled=true",
        "--set",
        "metrics.allowedCidrs[0]=127.0.0.1/32",
        "--set",
        "metrics.trustedProxyCidrs[0]=192.0.2.10/32",
    )
    assert "kind: Service" in rendered
    assert "app.kubernetes.io/component: api-metrics" in rendered
    assert "type: ClusterIP" in rendered
    assert "prometheus.io/path: /_internal/metrics" in rendered
    assert 'name: METRICS_ENABLED' in rendered
    assert 'value: "true"' in rendered
    assert 'name: METRICS_ALLOWED_CIDRS' in rendered
    assert 'value: "127.0.0.1/32"' in rendered
    assert 'name: METRICS_TRUSTED_PROXY_CIDRS' in rendered
    assert 'value: "192.0.2.10/32"' in rendered
    public = _public_ingress(rendered)
    assert "/_internal/metrics" not in public
    assert "pathType: Exact" not in public


def test_metrics_ingress_is_exact_path_on_its_own_host() -> None:
    rendered = render_chart(
        "--namespace",
        "hr-certflow",
        "--set",
        "metrics.enabled=true",
        "--set",
        "metrics.service.enabled=true",
        "--set",
        "metrics.ingress.enabled=true",
        "--set",
        "metrics.ingress.className=metrics-class",
        "--set",
        "metrics.ingress.host=metrics.example.test",
    )
    metrics_ingress = [
        document
        for document in _documents(rendered)
        if "kind: Ingress" in document and "component: api-metrics" in document
    ]
    assert len(metrics_ingress) == 1
    document = metrics_ingress[0]
    assert 'ingressClassName: "metrics-class"' in document
    assert 'host: "metrics.example.test"' in document
    assert "path: /_internal/metrics" in document
    assert "pathType: Exact" in document
    assert "strip-prefix" not in document
    assert "/_internal/metrics" not in _public_ingress(rendered)


def test_metrics_flags_fail_closed_when_incomplete() -> None:
    assert "metrics.service.enabled requires metrics.enabled" in render_chart_fails(
        "--set", "metrics.service.enabled=true"
    )
    assert "metrics values require metrics.enabled" in render_chart_fails(
        "--set", "metrics.allowedCidrs[0]=127.0.0.1/32"
    )
    assert "metrics.ingress.enabled requires metrics.service.enabled" in render_chart_fails(
        "--set",
        "metrics.enabled=true",
        "--set",
        "metrics.ingress.enabled=true",
        "--set",
        "metrics.ingress.host=metrics.example.test",
        "--set",
        "metrics.ingress.className=metrics-class",
    )
    assert "metrics.ingress.enabled requires metrics.ingress.host" in render_chart_fails(
        "--set",
        "metrics.enabled=true",
        "--set",
        "metrics.service.enabled=true",
        "--set",
        "metrics.ingress.enabled=true",
        "--set",
        "metrics.ingress.className=metrics-class",
    )
