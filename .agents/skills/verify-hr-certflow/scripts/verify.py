#!/usr/bin/env python3
"""verify-hr-certflow helper: doctor | drive. Synthetic data only; never touches real services.

  uv run --project backend --extra dev python .agents/skills/verify-hr-certflow/scripts/verify.py doctor
  uv run --project backend --extra dev python .agents/skills/verify-hr-certflow/scripts/verify.py drive \\
      [--base-url http://127.0.0.1:PORT] FEATURE...

  uv run --project backend --extra dev python .agents/skills/verify-hr-certflow/scripts/verify.py env

Evidence is written to .tmp/verify/<run-id>/ (gitignored) and survives cleanup. Exit 0 = all checks passed,
1 = a check failed, 2 = usage error. Socket mode only accepts loopback base URLs.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import os
import subprocess
import sys
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

GIT_ROOT = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, check=True)
ROOT = Path(GIT_ROOT.stdout.strip())
EVIDENCE = ROOT / ".tmp" / "verify" / f"{datetime.now(UTC):%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}"

# Sentinel environment, forced BEFORE `app` is imported: every network-touching setting is a closed local port
# (127.0.0.1:1) or empty, so neither an inherited shell nor a repo .env can aim this run at a real database,
# Redis, S3, Dify or SMTP server. Accidental DB access fails fast with "connection refused".
SENTINEL_DB = "postgresql+psycopg://verify:verify@127.0.0.1:1/verify_sentinel"
SAFE_ENV = {
    "APP_ENV": "local",
    "AUTH_REQUIRED": "false",
    "APP_ID": "",
    "DEV_OPERATOR_NAME": "dev-unauthenticated",
    "AUTO_CREATE_TABLES": "false",
    "TRUSTED_PROXY_CIDRS": "",
    "DATABASE_URL": SENTINEL_DB,
    "REDIS_URL": "redis://127.0.0.1:1/0",
}
# Names only: every other outbound setting is forced empty (each is a Settings field in app/core/config.py).
EMPTY_KEYS = (
    "S3_ENDPOINT_URL S3_BUCKET S3_ACCESS_KEY_ID S3_SECRET_ACCESS_KEY DIFY_BASE_URL DIFY_API_KEY DIFY_WORKFLOW_ID "
    "CELERY_BROKER_URL CELERY_RESULT_BACKEND WECOM_WEBHOOK_URL FEISHU_WEBHOOK_URL DINGTALK_WEBHOOK_URL "
    "NOTIFICATION_HR_RECIPIENTS SMTP_HOST SMTP_USERNAME SMTP_PASSWORD MAIL_FROM"
)
SAFE_ENV.update(dict.fromkeys(EMPTY_KEYS.split(), ""))


def apply_safe_env() -> list[str]:
    overridden = [k for k in SAFE_ENV if os.environ.get(k) not in (None, "", SAFE_ENV[k])]
    os.environ.update(SAFE_ENV)
    os.environ.pop("CI", None)  # CI=true turns the helm-render pytest skips into failures on machines without helm
    return overridden


def loopback_base_url(value: str) -> str:
    """Socket mode may only talk to a local instance, and the URL is copied into evidence: no userinfo/query/fragment.

    The rejected value is deliberately not echoed, so a mistyped credential or token cannot reach stderr/CI logs.
    """
    parts = urlsplit(value)
    if (
        parts.scheme != "http"
        or parts.hostname not in ("127.0.0.1", "localhost", "::1")
        or parts.path not in ("", "/")
        or parts.username is not None
        or parts.password is not None
        or parts.query
        or parts.fragment
    ):
        raise argparse.ArgumentTypeError(
            "must be a bare http loopback URL without credentials, query or fragment, such as http://127.0.0.1:18463"
        )
    return value.rstrip("/")


@contextmanager
def app_client(base_url: str | None):
    """Yields (client, transport). In-process the app's lifespan runs and in-app exceptions are raised to us."""
    if base_url:
        import httpx

        with httpx.Client(base_url=base_url, timeout=10, follow_redirects=False) as client:
            yield client, f"http {base_url}"
        return
    from app.main import create_app
    from fastapi.testclient import TestClient

    with TestClient(create_app(), client=("127.0.0.1", 50000)) as client:
        yield client, "in-process ASGI, sentinel DB"


class Recorded:
    """Response-like record for a request that raised (in-app error in-process, transport error in socket mode)."""

    def __init__(self, exc: Exception, status_code: int | None) -> None:
        self.status_code = status_code
        self.headers: dict = {}
        self.content = b""
        self.error = f"{type(exc).__name__}: {exc}"[:2000]

    def json(self) -> dict:
        return {}


def call(client, method: str, path: str, kwargs: dict, in_process: bool):
    """Returns the response, or a Recorded stand-in when the app or transport raised, so evidence is still written."""
    try:
        return getattr(client, method.lower())(path, **kwargs)
    except Exception as exc:
        # in-process: the app raised, i.e. its 500; socket mode: the instance was unreachable (no status)
        return Recorded(exc, 500 if in_process else None)


def file_part(part: tuple) -> dict:
    return {"name": part[0], "bytes": len(part[1]), "content_type": part[2]}


def describe(kwargs: dict) -> dict:
    """JSON-safe view of what was sent: uploaded files are reduced to name, size and content type."""
    return {
        key: ({name: file_part(part) for name, part in value.items()} if key == "files" else value)
        for key, value in kwargs.items()
    }


def csv_bytes(header: str, rows: list[tuple]) -> bytes:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(header.split(","))
    writer.writerows(rows)
    return out.getvalue().encode("utf-8-sig")


def upload(name: str, content: bytes) -> dict:
    return {"files": {"file": (name, content, "text/csv")}}


def js(r) -> dict:
    try:
        return r.json()
    except ValueError:
        return {}


def msgs(r) -> list[str]:
    return [e["message"] for e in js(r).get("errors", [])]


def ok(r, n: int) -> bool:
    return r.status_code == n


ME = {
    "name": "dev-unauthenticated",
    "source": "dev-unauthenticated",
    "authenticated": False,
}
# Synthetic fixtures: every import row is invalid on purpose, so the API rejects the file before any DB access.
EMP_HEADER = "工号,姓名,部门,岗位,在职状态,手机,邮箱"
BAD_EMPLOYEES = [
    ("V001", "", "质量部", "", "", "", ""),
    ("V002", "合成员工乙", "", "", "退休", "", ""),
    ("V003", "合成员工丙", "", "", "在职", "", "bad@example"),
    ("", "合成员工丁", "", "", "", "", ""),
]
TYPE_HEADER = "编码,证书类型,发证机构,默认有效期(月),强制复核,说明"
BAD_TYPES = [("", "合成证书类型甲", "", "36", "是", ""), ("CT-SYN-01", "合成证书类型乙", "", "abc", "是", "")]
EMP_REASONS = ["工号和姓名不能为空", "在职状态必须是", "value is not a valid email address", "工号和姓名不能为空"]
TYPE_REASONS = ["编码和证书类型不能为空", "默认有效期必须是正整数"]
EMP_TEMPLATE = "employees-import-template.csv"
TYPE_TEMPLATE = "certificate-types-import-template.csv"


def health_body(r) -> bool:
    body = js(r)
    return (body.get("status"), body.get("service"), body.get("environment")) == ("ok", "HR CertFlow", "local")


def employee_rows(r) -> bool:
    body = js(r)
    return ok(r, 200) and (body.get("failed"), body.get("created"), body.get("updated")) == (4, 0, 0)


def employee_reasons(r) -> bool:
    found = msgs(r)
    return len(found) == len(EMP_REASONS) and all(m in msg for m, msg in zip(EMP_REASONS, found, strict=False))


def type_rows(r) -> bool:
    return ok(r, 200) and (js(r).get("failed"), js(r).get("created")) == (2, 0)


def create_validation(r) -> bool:
    locs = {tuple(e["loc"]) for e in js(r).get("detail", [])}
    return ok(r, 422) and locs == {("body", "employee_no"), ("body", "name")}


def csv_template(r, filename: str) -> bool:
    return ok(r, 200) and filename in r.headers.get("content-disposition", "")


def bom_header(r, header: str) -> bool:
    return r.content.startswith(b"\xef\xbb\xbf" + header.encode())


def sentinel_refused(r) -> bool:
    # Only used in-process, where the app exception is visible and must be a connection failure to the closed
    # sentinel. Linux says "refused"; Windows may report "connection timeout" for the same closed port.
    error = (getattr(r, "error", None) or "").lower()
    return ok(r, 500) and any(k in error for k in ("refused", "connection timeout", "could not connect"))


def step(sid: str, method: str, path: str, request: dict, checks: list, in_process_only: bool = False) -> tuple:
    return sid, method, path, request, checks, in_process_only


# feature -> [(step-id, METHOD, path, request kwargs, [(check name, predicate(response))], in-process-only)]
FEATURES = {
    "service-health-and-identity": [
        step("probe-exact", "GET", "/_internal/healthz", {}, [
            ("204 with empty body", lambda r: ok(r, 204) and not r.content),
        ]),
        step("health", "GET", "/api/v1/health", {}, [
            ("200", lambda r: ok(r, 200)),
            ("status ok, service HR CertFlow, environment local", health_body),
        ]),
        step("operator-identity", "GET", "/api/v1/me", {}, [
            ("dev operator is labelled, not a logged-in person", lambda r: ok(r, 200) and js(r) == ME),
        ]),
        step("request-id-echoed", "GET", "/api/v1/health", {"headers": {"X-Request-ID": "verify-run-synthetic"}}, [
            ("caller request id is reused", lambda r: r.headers.get("x-request-id") == "verify-run-synthetic"),
        ]),
        step("db-sentinel-guard", "GET", "/api/v1/employees", {}, [
            ("500: DB-backed route stops at the sentinel (127.0.0.1:1)", sentinel_refused),
        ], in_process_only=True),
    ],
    "master-data-import-validation": [
        step("employee-template", "GET", "/api/v1/employees/import-template.csv", {}, [
            ("200 CSV attachment employees-import-template.csv", lambda r: csv_template(r, EMP_TEMPLATE)),
            ("UTF-8 BOM + header row", lambda r: bom_header(r, EMP_HEADER)),
        ]),
        step("certificate-type-template", "GET", "/api/v1/certificate-types/import-template.csv", {}, [
            ("200 CSV attachment certificate-types-import-template.csv", lambda r: csv_template(r, TYPE_TEMPLATE)),
            ("UTF-8 BOM + header row", lambda r: bom_header(r, TYPE_HEADER)),
        ]),
        step(
            "empty-file-rejected",
            "POST",
            "/api/v1/employees/import.csv",
            upload("empty.csv", b""),
            [("400 CSV 文件不能为空", lambda r: ok(r, 400) and js(r).get("detail") == "CSV 文件不能为空")],
        ),
        step(
            "invalid-employee-rows",
            "POST",
            "/api/v1/employees/import.csv",
            upload("synthetic-employees.csv", csv_bytes(EMP_HEADER, BAD_EMPLOYEES)),
            [
                ("200 with 4 failed, 0 written", employee_rows),
                ("row reasons: missing name / bad status / bad email / missing number", employee_reasons),
            ],
        ),
        step(
            "invalid-certificate-type-rows",
            "POST",
            "/api/v1/certificate-types/import.csv",
            upload("synthetic-types.csv", csv_bytes(TYPE_HEADER, BAD_TYPES)),
            [
                ("200 with 2 failed, 0 written", type_rows),
                ("row reasons: missing code / non-integer validity", lambda r: msgs(r) == TYPE_REASONS),
            ],
        ),
        step(
            "create-employee-validation",
            "POST",
            "/api/v1/employees",
            {"json": {"employee_no": ""}},
            [("422 naming employee_no and name", create_validation)],
        ),
    ],
}


def doctor() -> int:
    overridden = apply_safe_env()
    from app.core.config import get_settings

    settings = get_settings()
    bindir = Path(sys.executable).parent
    tools = {t: any((bindir / name).exists() for name in (t, f"{t}.exe")) for t in ("ruff", "ty", "pytest", "uvicorn")}

    def app_answers(path: str, check) -> bool:
        try:
            with app_client(None) as (client, _):
                return bool(check(client.get(path)))
        except Exception:  # a failing startup or route is a failed check, never a crash
            return False

    checks = [
        (
            "repo-root",
            (ROOT / "backend" / "pyproject.toml").is_file() and (ROOT / "frontend" / "package.json").is_file(),
        ),
        (
            "python>=3.12 inside backend/.venv",
            sys.version_info >= (3, 12) and Path(sys.prefix).resolve() == (ROOT / "backend" / ".venv").resolve(),
        ),
        ("gate tools on PATH", all(tools.values())),
        (
            "safe settings: local, dev operator, no SDK, no auto-create, sentinel DB",
            settings.uses_dev_operator
            and not settings.access_sdk_enabled
            and not settings.auto_create_tables
            and settings.database_url == SENTINEL_DB,
        ),
        (
            "evidence dir is gitignored",
            subprocess.run(["git", "check-ignore", "-q", ".tmp/verify"], cwd=ROOT).returncode == 0,
        ),
        (
            "app starts (lifespan) and answers GET /api/v1/health with 200",
            app_answers("/api/v1/health", lambda r: ok(r, 200)),
        ),
        ("GET /api/v1/me returns the labelled dev operator", app_answers("/api/v1/me", lambda r: js(r) == ME)),
    ]
    report = {
        "run_id": EVIDENCE.name,
        "ok": all(c for _, c in checks),
        "checks": [{"check": n, "ok": c} for n, c in checks],
        "shell_values_overridden": overridden,
        "repo_env_file_present": (ROOT / ".env").exists(),
        "frontend_node_modules": (ROOT / "frontend" / "node_modules").is_dir(),
        "features": sorted(FEATURES),
    }
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    (EVIDENCE / "doctor.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    for name, passed in checks:
        print(f"[{'x' if passed else ' '}] {name}")
    print(
        f"overridden shell values: {overridden or 'none'} | repo .env present: {report['repo_env_file_present']}"
        f" | frontend node_modules: {report['frontend_node_modules']}"
    )
    print(f"doctor {'PASS' if report['ok'] else 'FAIL'} | evidence: {EVIDENCE.relative_to(ROOT)}")
    return 0 if report["ok"] else 1


def drive(base_url: str | None, features: list[str]) -> int:
    unknown = [f for f in features if f not in FEATURES]
    if unknown:
        print(f"unknown feature {', '.join(unknown)}; known: {', '.join(sorted(FEATURES))}", file=sys.stderr)
        return 2
    apply_safe_env()
    in_process = base_url is None
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    transport = f"http {base_url}" if base_url else "in-process ASGI, sentinel DB"
    failed, lines = False, [f"# verify-hr-certflow drive {EVIDENCE.name}", f"transport: {transport}", ""]
    try:
        with app_client(base_url) as (client, transport):
            for fid in features:
                steps = []
                for sid, method, path, kwargs, checks, in_process_only in FEATURES[fid]:
                    if in_process_only and not in_process:
                        # Do not send the request at all: a local server backed by a real DB could return PII.
                        steps.append(
                            {
                                "step": sid,
                                "request": {"method": method, "path": path, "kwargs": describe(kwargs)},
                                "status_code": None,
                                "request_id": None,
                                "error": None,
                                "body": None,
                                "checks": [
                                    {"check": "skipped: unobservable in socket mode, request not sent", "passed": None}
                                ],
                                "status": "SKIP",
                            }
                        )
                        lines.append(f"- {fid}/{sid}: SKIP (not sent: sentinel cause is only observable in-process)")
                        continue
                    r = call(client, method, path, kwargs, in_process)
                    results = [{"check": name, "passed": bool(pred(r))} for name, pred in checks]
                    status = "PASS" if all(c["passed"] for c in results) else "FAIL"
                    failed |= status == "FAIL"
                    steps.append(
                        {
                            "step": sid,
                            "request": {"method": method, "path": path, "kwargs": describe(kwargs)},
                            "status_code": r.status_code,
                            "request_id": r.headers.get("x-request-id"),
                            "error": getattr(r, "error", None),
                            "body": r.content.decode("utf-8", "replace")[:2000],
                            "checks": results,
                            "status": status,
                        }
                    )
                    lines.append(f"- {fid}/{sid}: {status} (HTTP {r.status_code})")
                out = {"feature": fid, "transport": transport, "steps": steps}
                (EVIDENCE / f"{fid}.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as exc:  # startup failure: a failed run with evidence, never a bare traceback
        failed = True
        detail = f"{type(exc).__name__}: {exc}"[:2000]
        lines.append(f"- startup: FAIL ({detail})")
        (EVIDENCE / "startup.json").write_text(
            json.dumps({"transport": transport, "features": features, "error": detail}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    (EVIDENCE / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines[2:]))
    print(f"drive {'PASS' if not failed else 'FAIL'} | evidence: {EVIDENCE.relative_to(ROOT)}")
    return 1 if failed else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("doctor")
    sub.add_parser("env", help="print the sentinel assignments for socket mode (Launch recipe)")
    p = sub.add_parser("drive")
    p.add_argument("--base-url", type=loopback_base_url, help="drive an instance started with the Launch recipe")
    p.add_argument("features", nargs="+")
    args = parser.parse_args()
    if args.command == "env":
        print(" ".join(f"{k}={v}" for k, v in SAFE_ENV.items()))
        return 0
    return doctor() if args.command == "doctor" else drive(args.base_url, args.features)


if __name__ == "__main__":
    raise SystemExit(main())
