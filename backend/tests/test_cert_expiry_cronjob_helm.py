from __future__ import annotations

import http.server
import json
import os
import re
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
CHART_DIR = REPO_ROOT / "deploy" / "helm" / "hr-certflow"
CHART_VALUES = CHART_DIR / "values.yaml"
DEV_VALUES = REPO_ROOT / "deploy" / "gitops" / "dev" / "values.yaml"
RELEASE_VALUES = REPO_ROOT / "deploy" / "gitops" / "release" / "values.yaml"

pytestmark = pytest.mark.skipif(
    shutil.which("helm") is None and not os.getenv("CI"),
    reason="helm CLI not available outside CI",
)

HELM_TIMEOUT_SECONDS = 60
JOB = "hr-certflow-certificate-expiry-scan"

REQUIRED_LABELS = {
    "app.kubernetes.io/managed-by": "company-scheduler",
    "company.jxccs/system": "hr-certflow",
    "company.jxccs/env": "dev",
    "company.jxccs/job": "certificate-expiry-scan",
    "app.kubernetes.io/name": "certificate-expiry-scan",
    "app.kubernetes.io/part-of": "hr-certflow",
}
REQUIRED_ANNOTATIONS = [
    "company.jxccs/display-name",
    "company.jxccs/description",
    "company.jxccs/owner",
    "company.jxccs/timeout-seconds",
    "company.jxccs/rerun-policy",
    "company.jxccs/max-age-seconds",
    "company.jxccs/runbook",
]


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


def _enabled_render(*extra: str) -> str:
    return render_chart(
        "--namespace",
        "hr-certflow-dev",
        "-f",
        str(DEV_VALUES),
        "--set",
        "certificateExpiryCronJob.enabled=true",
        "--set",
        "certExpiryCronJobExternalEnabled=true",
        *extra,
    )


def _cronjob(rendered: str) -> dict[str, Any]:
    matches = [doc for doc in _documents(rendered) if doc.get("kind") == "CronJob"]
    assert len(matches) == 1
    return matches[0]


def _configmap(rendered: str) -> dict[str, Any]:
    matches = [doc for doc in _documents(rendered) if doc.get("kind") == "ConfigMap"]
    assert matches
    for doc in matches:
        if str(doc.get("metadata", {}).get("name", "")).endswith("-config"):
            return doc
    raise AssertionError("app config map not rendered")


def test_default_renders_keep_managed_cronjob_off() -> None:
    renders = (
        render_chart("--namespace", "hr-certflow"),
        render_chart("--namespace", "hr-certflow-dev", "-f", str(DEV_VALUES)),
        render_chart("--namespace", "hr-certflow-release", "-f", str(RELEASE_VALUES)),
    )
    for rendered in renders:
        assert "kind: CronJob" not in rendered
        assert "certificate-expiry-scan" not in rendered
        assert "kind: NetworkPolicy" not in rendered
        assert "CERT_EXPIRY_CRONJOB_EXTERNAL_ENABLED" not in _configmap(rendered)["data"]


def test_enabled_cronjob_renders_full_managed_contract() -> None:
    rendered = _enabled_render()
    cronjob = _cronjob(rendered)
    metadata = cronjob["metadata"]
    assert metadata["name"] == JOB
    assert metadata["labels"] == REQUIRED_LABELS
    annotations = metadata["annotations"]
    for key in REQUIRED_ANNOTATIONS:
        assert annotations.get(key)
    assert annotations["company.jxccs/max-age-seconds"] == "93600"

    spec = cronjob["spec"]
    assert spec["schedule"] == "0 8 * * *"
    assert spec["timeZone"] == "Asia/Shanghai"
    assert spec["concurrencyPolicy"] == "Forbid"
    assert spec["startingDeadlineSeconds"] == 300
    assert spec["suspend"] is False
    assert spec["successfulJobsHistoryLimit"] == 3
    assert spec["failedJobsHistoryLimit"] == 5
    job_template = spec["jobTemplate"]
    assert job_template["metadata"]["labels"] == REQUIRED_LABELS
    job_spec = job_template["spec"]
    assert job_spec["backoffLimit"] == 1
    assert job_spec["activeDeadlineSeconds"] == 60
    assert job_spec["ttlSecondsAfterFinished"] == 86400
    assert int(annotations["company.jxccs/timeout-seconds"]) <= job_spec["activeDeadlineSeconds"]

    pod_spec = job_spec["template"]["spec"]
    assert job_template["spec"]["template"]["metadata"]["labels"] == REQUIRED_LABELS
    assert pod_spec["restartPolicy"] == "Never"
    assert pod_spec["automountServiceAccountToken"] is False
    pod_security = pod_spec["securityContext"]
    assert pod_security["runAsNonRoot"] is True
    assert pod_security["runAsUser"] != 0
    assert pod_security["runAsGroup"] != 0
    assert pod_security["seccompProfile"] == {"type": "RuntimeDefault"}
    assert "volumes" not in pod_spec

    containers = pod_spec["containers"]
    assert len(containers) == 1
    trigger = containers[0]
    assert trigger["name"] == "trigger"
    assert trigger["image"] == "python:3.12-slim"
    assert trigger["command"] == ["python", "-u", "-c"]
    script = trigger["args"][0]
    assert "urllib.request" in script
    assert "urllib.error" in script
    assert "curl" not in script
    assert 're.escape(cronjob_name) + r"-[0-9]+"' in script
    assert 'f"{cronjob_name}:manual:{job_name}"' in script
    assert "http_status in (200, 202) and status != \"FAILED\"" in script
    assert "print(json.dumps(record" in script
    assert "record = {" in script and "\"token\"" not in script.split("record = {", 1)[1].split("}", 1)[0]
    container_security = trigger["securityContext"]
    assert container_security["allowPrivilegeEscalation"] is False
    assert container_security["readOnlyRootFilesystem"] is True
    assert container_security["capabilities"] == {"drop": ["ALL"]}
    assert trigger["resources"]["requests"] == {"cpu": "10m", "memory": "16Mi"}
    assert trigger["resources"]["limits"] == {"cpu": "100m", "memory": "64Mi"}

    env = {item["name"]: item for item in trigger["env"]}
    token_env = env["COMPANY_SCHEDULER_TRIGGER_TOKEN"]
    assert token_env["valueFrom"]["secretKeyRef"] == {
        "name": "hr-certflow-runtime-secrets",
        "key": "COMPANY_SCHEDULER_TRIGGER_TOKEN",
    }
    assert env["CRONJOB_NAME"]["value"] == JOB
    assert env["TRIGGER_URL"]["value"] == (
        "http://hr-certflow-api.hr-certflow-dev.svc.cluster.local:8000/_internal/scheduler/certificate-expiry-scan/trigger"
    )
    assert env["JOB_SCHEDULE_PERIOD_SECONDS"]["value"] == "86400"
    assert env["HTTP_TIMEOUT_SECONDS"]["value"] == "30"

    config_data = _configmap(rendered)["data"]
    assert config_data["CERT_EXPIRY_CRONJOB_EXTERNAL_ENABLED"] == "true"
    assert config_data["COMPANY_SCHEDULER_JOB_NAME"] == JOB

    ingresses = [doc for doc in _documents(rendered) if doc.get("kind") == "Ingress"]
    for ingress in ingresses:
        for rule in (ingress.get("spec") or {}).get("rules", []):
            for path in ((rule.get("http") or {}).get("paths") or []):
                assert "trigger" not in str(path.get("path"))
                assert "_internal" not in str(path.get("path"))
    assert not [doc for doc in _documents(rendered) if doc.get("kind") == "NetworkPolicy"]


def test_enabled_cronjob_accepts_config_env_switch_and_custom_name() -> None:
    rendered = render_chart(
        "--namespace",
        "hr-certflow-dev",
        "-f",
        str(DEV_VALUES),
        "--set",
        "certificateExpiryCronJob.enabled=true",
        "--set",
        "config.CERT_EXPIRY_CRONJOB_EXTERNAL_ENABLED=true",
        "--set",
        "certificateExpiryCronJob.name=custom-cert-scan",
    )
    cronjob = _cronjob(rendered)
    assert cronjob["metadata"]["name"] == "custom-cert-scan"
    assert _configmap(rendered)["data"]["COMPANY_SCHEDULER_JOB_NAME"] == "custom-cert-scan"
    assert _configmap(rendered)["data"]["CERT_EXPIRY_CRONJOB_EXTERNAL_ENABLED"] == "true"
    trigger = cronjob["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]
    env = {item["name"]: item for item in trigger["env"]}
    assert env["CRONJOB_NAME"]["value"] == "custom-cert-scan"


def test_enabled_cronjob_fails_closed_without_external_switch() -> None:
    error = render_chart_fails(
        "--namespace",
        "hr-certflow-dev",
        "-f",
        str(DEV_VALUES),
        "--set",
        "certificateExpiryCronJob.enabled=true",
    )
    assert "certExpiryCronJobExternalEnabled=true" in error
    assert "double-run" in error


def test_external_switch_without_cronjob_fails_closed() -> None:
    error = render_chart_fails(
        "--namespace",
        "hr-certflow-dev",
        "-f",
        str(DEV_VALUES),
        "--set",
        "certExpiryCronJobExternalEnabled=true",
    )
    assert "requires certificateExpiryCronJob.enabled=true" in error


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        (["--set", "certificateExpiryCronJob.concurrencyPolicy=Replace"], "must be Forbid"),
        (["--set", "certificateExpiryCronJob.env=release"], "must match namespace suffix"),
        (["--set", "certificateExpiryCronJob.trigger.image.digest=sha256:bad"], "digest must be sha256"),
        (["--set", "certificateExpiryCronJob.trigger.image.repository="], "repository is required"),
        (["--set", "certificateExpiryCronJob.trigger.image.tag="], "tag is required"),
        (["--set", "certificateExpiryCronJob.schedule="], "schedule is required"),
        (["--set", "certificateExpiryCronJob.timeZone="], "timeZone is required"),
    ],
)
def test_enabled_cronjob_validates_invariants(overrides: list[str], expected: str) -> None:
    error = render_chart_fails(
        "--namespace",
        "hr-certflow-dev",
        "--set",
        "certificateExpiryCronJob.enabled=true",
        "--set",
        "certExpiryCronJobExternalEnabled=true",
        *overrides,
    )
    assert expected in error


def test_enabled_cronjob_requires_dev_or_release_namespace() -> None:
    error = render_chart_fails(
        "--namespace",
        "hr-certflow",
        "--set",
        "certificateExpiryCronJob.enabled=true",
        "--set",
        "certExpiryCronJobExternalEnabled=true",
    )
    assert "namespace ending in -dev or -release" in error


def test_release_render_uses_release_env_and_labels() -> None:
    rendered = render_chart(
        "--namespace",
        "hr-certflow-release",
        "-f",
        str(RELEASE_VALUES),
        "--set",
        "certificateExpiryCronJob.enabled=true",
        "--set",
        "certExpiryCronJobExternalEnabled=true",
    )
    cronjob = _cronjob(rendered)
    for labels in (
        cronjob["metadata"]["labels"],
        cronjob["spec"]["jobTemplate"]["metadata"]["labels"],
        cronjob["spec"]["jobTemplate"]["spec"]["template"]["metadata"]["labels"],
    ):
        assert labels["company.jxccs/env"] == "release"
        assert labels["app.kubernetes.io/managed-by"] == "company-scheduler"


def test_trigger_image_override_pins_digest() -> None:
    digest = "sha256:" + "a" * 64
    rendered = _enabled_render(
        "--set",
        "certificateExpiryCronJob.trigger.image.repository=python",
        "--set",
        "certificateExpiryCronJob.trigger.image.tag=3.12-slim",
        "--set",
        f"certificateExpiryCronJob.trigger.image.digest={digest}",
    )
    trigger = _cronjob(rendered)["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]
    assert trigger["image"] == f"python:3.12-slim@{digest}"


def test_chart_templates_never_render_networkpolicy() -> None:
    for path in sorted((CHART_DIR / "templates").iterdir()):
        if path.is_file():
            assert "kind: NetworkPolicy" not in path.read_text(encoding="utf-8")
    values = yaml.safe_load(CHART_VALUES.read_text(encoding="utf-8"))
    assert values["certificateExpiryCronJob"]["enabled"] is False
    assert values["certExpiryCronJobExternalEnabled"] is False
    assert values["certificateExpiryCronJob"]["trigger"]["image"]["repository"] == "python"
    assert values["certificateExpiryCronJob"]["trigger"]["image"]["tag"] == "3.12-slim"


class _TriggerServer(http.server.ThreadingHTTPServer):
    allow_reuse_address = True

    def __init__(self, handler_class: type[http.server.BaseHTTPRequestHandler]) -> None:
        super().__init__(("127.0.0.1", 0), handler_class)
        self.requests: list[dict[str, Any]] = []
        self.response_status = 200
        self.response_body = json.dumps({"status": "SUCCEEDED", "run_id": "r"}).encode()
        self.lock = threading.Lock()


class _TriggerHandler(http.server.BaseHTTPRequestHandler):
    def do_POST(self) -> None:  # noqa: N802 - http.server callback name
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        server: _TriggerServer = self.server  # type: ignore[assignment]
        with server.lock:
            server.requests.append(
                {
                    "path": self.path,
                    "headers": dict(self.headers.items()),
                    "body": body,
                }
            )
            status = server.response_status
            response_body = server.response_body
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(response_body)))
        self.end_headers()
        self.wfile.write(response_body)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return


def _trigger_script(rendered: str) -> str:
    trigger = _cronjob(rendered)["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]
    return trigger["args"][0]


def _run_trigger_script(script: str, *, job_name: str, base_url: str, token: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env.update(
        {
            "CRONJOB_NAME": JOB,
            "POD_NAMESPACE": "hr-certflow-dev",
            "POD_NAME": "pod-1",
            "JOB_NAME": job_name,
            "COMPANY_SCHEDULER_TRIGGER_TOKEN": token,
            "TRIGGER_URL": f"{base_url}/_internal/scheduler/certificate-expiry-scan/trigger",
            "JOB_SCHEDULE_PERIOD_SECONDS": "86400",
            "HTTP_TIMEOUT_SECONDS": "5",
        }
    )
    return subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=20,
    )


def test_rendered_trigger_script_sends_scheduled_and_manual_contracts() -> None:
    script = _trigger_script(_enabled_render())
    token = "render-test-token-never-printed"
    server = _TriggerServer(_TriggerHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        scheduled = _run_trigger_script(script, job_name=f"{JOB}-28473", base_url=base_url, token=token)
        assert scheduled.returncode == 0, scheduled.stderr
        assert token not in scheduled.stdout
        assert token not in scheduled.stderr
        sched_req = server.requests[-1]
        sched_headers = {key.lower(): value for key, value in sched_req["headers"].items()}
        assert sched_headers["authorization"] == f"Bearer {token}"
        assert sched_headers["x-trigger-type"] == "scheduled"
        assert sched_headers["x-cronjob-name"] == f"hr-certflow-dev/{JOB}"
        assert re.fullmatch(rf"{re.escape(JOB)}:\d+", sched_headers["x-idempotency-key"])
        assert sched_headers["x-job-run-id"] == sched_headers["x-request-id"]
        assert sched_headers["x-scheduled-at"].endswith("Z")
        assert json.loads(scheduled.stdout.strip())["event"] == "trigger.result"

        manual = _run_trigger_script(script, job_name="certificate-expiry-manual-1", base_url=base_url, token=token)
        assert manual.returncode == 0, manual.stderr
        assert token not in manual.stdout
        manual_req = server.requests[-1]
        manual_headers = {key.lower(): value for key, value in manual_req["headers"].items()}
        assert manual_headers["x-trigger-type"] == "manual"
        assert manual_headers["x-idempotency-key"] == f"{JOB}:manual:certificate-expiry-manual-1"
    finally:
        server.shutdown()
        server.server_close()


def test_rendered_trigger_script_exit_codes_and_zero_token_leak() -> None:
    script = _trigger_script(_enabled_render())
    token = "render-test-token-never-printed-2"
    server = _TriggerServer(_TriggerHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        server.response_status = 202
        server.response_body = json.dumps({"status": "SKIPPED", "error_code": "ALREADY_RUNNING"}).encode()
        skipped = _run_trigger_script(script, job_name=f"{JOB}-28474", base_url=base_url, token=token)
        assert skipped.returncode == 0
        assert json.loads(skipped.stdout.strip())["status"] == "SKIPPED"
        assert token not in skipped.stdout

        server.response_status = 200
        server.response_body = json.dumps({"status": "FAILED", "error_code": "SCAN_FAILED"}).encode()
        failed = _run_trigger_script(script, job_name=f"{JOB}-28475", base_url=base_url, token=token)
        assert failed.returncode == 1
        assert json.loads(failed.stdout.strip())["status"] == "FAILED"
        assert token not in failed.stdout

        server.response_status = 500
        server.response_body = json.dumps({"status": "FAILED"}).encode()
        server_error = _run_trigger_script(script, job_name=f"{JOB}-28476", base_url=base_url, token=token)
        assert server_error.returncode == 1
        assert token not in server_error.stdout
    finally:
        server.shutdown()
        server.server_close()
