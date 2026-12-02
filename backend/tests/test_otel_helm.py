"""Helm tracing contract: default OFF, opt-in wires api/worker/beat."""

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
_OTEL_MARKERS = (
    "OTEL_ENABLED",
    "OTEL_EXPORTER_OTLP_ENDPOINT",
    "OTEL_SERVICE_NAME",
    "OTEL_DEPLOYMENT_ENVIRONMENT",
)
_PLACEHOLDER_ENDPOINT = "http://otel-collector.example.invalid:4318"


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


def test_default_renders_emit_no_otel_variables() -> None:
    renders = (
        render_chart("--namespace", "hr-certflow"),
        render_chart("--namespace", "hr-certflow-dev", "-f", str(DEV_VALUES)),
        render_chart("--namespace", "hr-certflow-release", "-f", str(RELEASE_VALUES)),
    )
    for rendered in renders:
        for marker in _OTEL_MARKERS:
            assert marker not in rendered


def test_enabled_wires_all_three_components() -> None:
    rendered = render_chart(
        "--namespace",
        "hr-certflow",
        "--set",
        "otel.enabled=true",
        "--set",
        f"otel.otlpEndpoint={_PLACEHOLDER_ENDPOINT}",
        "--set",
        "otel.deploymentEnvironment=dev",
    )
    assert "name: OTEL_ENABLED" in rendered
    assert 'value: "true"' in rendered
    assert f'value: "{_PLACEHOLDER_ENDPOINT}"' in rendered
    assert 'value: "dev"' in rendered
    assert rendered.count('value: "hr-certflow-api"') == 1
    assert rendered.count('value: "hr-certflow-worker"') == 1
    assert rendered.count('value: "hr-certflow-beat"') == 1


def test_enabled_without_endpoint_fails_closed() -> None:
    assert "otel.enabled requires otel.otlpEndpoint" in render_chart_fails(
        "--set", "otel.enabled=true"
    )


def test_endpoint_without_enabled_fails_closed() -> None:
    assert "otel values require otel.enabled" in render_chart_fails(
        "--set", f"otel.otlpEndpoint={_PLACEHOLDER_ENDPOINT}"
    )
