"""Zero-downtime rollout contract for the hr-certflow Helm chart.

Offline only: renders the chart with the local helm CLI (no cluster, no Docker).
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
CHART_DIR = REPO_ROOT / "deploy" / "helm" / "hr-certflow"
CHART_VALUES = CHART_DIR / "values.yaml"
DEV_VALUES = REPO_ROOT / "deploy" / "gitops" / "dev" / "values.yaml"
RELEASE_VALUES = REPO_ROOT / "deploy" / "gitops" / "release" / "values.yaml"
BEAT_TEMPLATE = CHART_DIR / "templates" / "beat.yaml"
FRONTEND_DOCKERFILE = REPO_ROOT / "frontend" / "Dockerfile"
BACKEND_DOCKERFILE = REPO_ROOT / "backend" / "Dockerfile"

pytestmark = pytest.mark.skipif(
    shutil.which("helm") is None and not os.getenv("CI"),
    reason="helm CLI not available outside CI",
)

HELM_TIMEOUT_SECONDS = 60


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


def _documents(rendered: str) -> list[dict[str, Any]]:
    return [
        document
        for document in yaml.safe_load_all(rendered)
        if isinstance(document, dict)
    ]


def _deployment(rendered: str, component: str) -> dict[str, Any]:
    for document in _documents(rendered):
        metadata = document.get("metadata") or {}
        labels = metadata.get("labels") or {}
        if (
            document.get("kind") == "Deployment"
            and labels.get("app.kubernetes.io/component") == component
        ):
            return document
    raise AssertionError(f"deployment for {component} was not rendered")


def _container(deployment: dict[str, Any], name: str) -> dict[str, Any]:
    containers = deployment["spec"]["template"]["spec"]["containers"]
    for container in containers:
        if container.get("name") == name:
            return container
    raise AssertionError(f"container {name} was not rendered")


def _all_renders() -> list[str]:
    return [
        render_chart("--namespace", "hr-certflow"),
        render_chart("--namespace", "hr-certflow-dev", "-f", str(DEV_VALUES)),
        render_chart("--namespace", "hr-certflow-release", "-f", str(RELEASE_VALUES)),
    ]


def test_api_web_worker_roll_with_surge_one_and_zero_unavailable() -> None:
    for rendered in _all_renders():
        for component in ("api", "web", "worker"):
            deployment = _deployment(rendered, component)
            strategy = deployment["spec"]["strategy"]
            assert strategy["type"] == "RollingUpdate"
            assert strategy["rollingUpdate"] == {"maxSurge": 1, "maxUnavailable": 0}


def test_release_keeps_two_api_and_web_replicas_with_surge_headroom() -> None:
    rendered = render_chart(
        "--namespace", "hr-certflow-release", "-f", str(RELEASE_VALUES)
    )
    assert _deployment(rendered, "api")["spec"]["replicas"] == 2
    assert _deployment(rendered, "web")["spec"]["replicas"] == 2
    assert _deployment(rendered, "worker")["spec"]["replicas"] == 1
    assert _deployment(rendered, "beat")["spec"]["replicas"] == 1


def test_api_and_web_have_prestop_sleep_and_graceful_termination() -> None:
    for rendered in _all_renders():
        for component in ("api", "web"):
            deployment = _deployment(rendered, component)
            pod_spec = deployment["spec"]["template"]["spec"]
            assert pod_spec["terminationGracePeriodSeconds"] == 30
            container = _container(deployment, component)
            pre_stop = container["lifecycle"]["preStop"]["exec"]
            assert pre_stop["command"] == ["/bin/sh", "-c", "sleep 5"]


def test_worker_uses_warm_shutdown_grace_without_persistent_volumes() -> None:
    for rendered in _all_renders():
        deployment = _deployment(rendered, "worker")
        pod_spec = deployment["spec"]["template"]["spec"]
        assert pod_spec["terminationGracePeriodSeconds"] >= 120
        assert "volumes" not in pod_spec
        container = _container(deployment, "worker")
        assert "volumeMounts" not in container
        command = " ".join(container["command"])
        assert "exec celery" in command
        assert "worker" in command
        assert not any(
            document.get("kind") == "PersistentVolumeClaim"
            for document in _documents(rendered)
        )


def test_beat_stays_single_instance_without_surge() -> None:
    for rendered in _all_renders():
        deployment = _deployment(rendered, "beat")
        assert deployment["spec"]["replicas"] == 1
        strategy = deployment["spec"]["strategy"]
        assert strategy["type"] == "RollingUpdate"
        assert strategy["rollingUpdate"] == {"maxSurge": 0, "maxUnavailable": 1}
        pod_spec = deployment["spec"]["template"]["spec"]
        assert pod_spec["terminationGracePeriodSeconds"] == 30
        assert "volumes" not in pod_spec
        container = _container(deployment, "beat")
        command = " ".join(container["command"])
        assert "exec celery" in command
        assert "beat" in command
        assert '--schedule="/tmp/' in command


def test_beat_fails_closed_when_override_would_allow_double_scheduling() -> None:
    surge_error = render_chart_fails("--set", "beat.strategy.maxSurge=1")
    assert "beat.strategy.maxSurge must stay 0" in surge_error
    assert "no distributed lock" in surge_error

    replicas_error = render_chart_fails("--set", "beat.replicas=2")
    assert "beat.replicas must stay 1" in replicas_error
    assert "no distributed lock" in replicas_error

    # Numeric-looking string overrides must also fail closed.
    string_error = render_chart_fails(
        "--set-string", "beat.strategy.maxSurge=1"
    )
    assert "beat.strategy.maxSurge must stay 0" in string_error


def test_beat_template_documents_single_scheduler_boundary() -> None:
    text = BEAT_TEMPLATE.read_text(encoding="utf-8")
    assert "无分布式锁" in text
    assert "maxSurge=0 / maxUnavailable=1" in text
    assert "严禁 maxSurge=1" in text
    assert "{{- fail " in text


def test_image_entrypoints_are_graceful_for_sigterm_or_sigquit() -> None:
    backend_dockerfile = BACKEND_DOCKERFILE.read_text(encoding="utf-8")
    assert 'CMD ["uvicorn", "app.main:app"' in backend_dockerfile

    frontend_dockerfile = FRONTEND_DOCKERFILE.read_text(encoding="utf-8")
    production_stage = frontend_dockerfile.split("FROM nginx:", 1)[1]
    assert "STOPSIGNAL SIGQUIT" in production_stage
    assert 'CMD ["nginx", "-g", "daemon off;"]' in production_stage


def test_chart_values_defaults_hold_the_rollout_contract() -> None:
    values = yaml.safe_load(CHART_VALUES.read_text(encoding="utf-8"))
    for component in ("api", "web", "worker"):
        assert values[component]["strategy"] == {
            "maxSurge": 1,
            "maxUnavailable": 0,
        }
        assert values[component]["terminationGracePeriodSeconds"] >= 30
    for component in ("api", "web"):
        assert values[component]["preStopSleepSeconds"] == 5
    assert values["beat"]["replicas"] == 1
    assert values["beat"]["strategy"] == {"maxSurge": 0, "maxUnavailable": 1}
