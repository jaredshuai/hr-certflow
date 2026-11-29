#!/usr/bin/env python3
"""verify-hr-certflow helper: doctor | drive. Synthetic data only; never touches real services.

  uv run --project backend --extra dev python .agents/skills/verify-hr-certflow/scripts/verify.py doctor
  uv run --project backend --extra dev python .agents/skills/verify-hr-certflow/scripts/verify.py drive \
      [--base-url http://127.0.0.1:PORT] FEATURE...

Evidence is written to .tmp/verify/<run-id>/ (gitignored) and survives cleanup. Exit 0 = all checks passed.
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
from datetime import UTC, datetime
from pathlib import Path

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
    "AUTO_CREATE_TABLES": "false",
    "TRUSTED_PROXY_CIDRS": "",
    "DATABASE_URL": SENTINEL_DB,
    "REDIS_URL": "redis://127.0.0.1:1/0",
}
# Names only: every other outbound setting is forced empty (each is a Settings field in app/core/config.py).
EMPTY_KEYS = (
    "S3_ENDPOINT_URL S3_BUCKET S3_ACCESS_KEY_ID S3_SECRET_ACCESS_KEY DIFY_BASE_URL DIFY_API_KEY "
    "WECOM_WEBHOOK_URL FEISHU_WEBHOOK_URL DINGTALK_WEBHOOK_URL NOTIFICATION_HR_RECIPIENTS "
    "SMTP_HOST SMTP_USERNAME SMTP_PASSWORD MAIL_FROM"
)
SAFE_ENV.update(dict.fromkeys(EMPTY_KEYS.split(), ""))


def apply_safe_env() -> list[str]:
    overridden = [k for k in SAFE_ENV if os.environ.get(k) not in (None, "", SAFE_ENV[k])]
    os.environ.update(SAFE_ENV)
    os.environ.pop("CI", None)  # CI=true turns the helm-render pytest skips into failures on machines without helm
    return overridden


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
    return all(m in msg for m, msg in zip(EMP_REASONS, msgs(r), strict=True))


def type_rows(r) -> bool:
    return ok(r, 200) and (js(r).get("failed"), js(r).get("created")) == (2, 0)


def create_validation(r) -> bool:
    locs = {tuple(e["loc"]) for e in js(r).get("detail", [])}
    return ok(r, 422) and locs == {("body", "employee_no"), ("body", "name")}


def csv_template(r, filename: str) -> bool:
    return ok(r, 200) and filename in r.headers.get("content-disposition", "")


def bom_header(r, header: str) -> bool:
    return r.content.startswith(b"\xef\xbb\xbf" + header.encode())


def step(sid: str, method: str, path: str, request: dict, checks: list) -> tuple:
    return sid, method, path, request, checks


# feature -> [(step-id, METHOD, path, request kwargs, [(check name, predicate(response))])]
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
            ("500: DB-backed route stops at the sentinel (127.0.0.1:1)", lambda r: ok(r, 500)),
        ]),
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


def make_client(base_url: str | None):
    if base_url:
        import httpx

        return httpx.Client(base_url=base_url, timeout=10, follow_redirects=False), f"http {base_url}"
    from app.main import create_app
    from fastapi.testclient import TestClient

    # raise_server_exceptions=False: a server error becomes a recorded 500 instead of a traceback
    return (
        TestClient(create_app(), client=("127.0.0.1", 50000), raise_server_exceptions=False),
        "in-process ASGI, sentinel DB",
    )


def doctor() -> int:
    overridden = apply_safe_env()
    from app.core.config import get_settings

    settings = get_settings()
    tools = {t: (Path(sys.executable).parent / t).exists() for t in ("ruff", "ty", "pytest", "uvicorn")}
    client, _ = make_client(None)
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
        ("app answers GET /api/v1/health with 200", client.get("/api/v1/health").status_code == 200),
        ("GET /api/v1/me returns the labelled dev operator", client.get("/api/v1/me").json() == ME),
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
    apply_safe_env()
    client, transport = make_client(base_url)
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    failed, lines = False, [f"# verify-hr-certflow drive {EVIDENCE.name}", f"transport: {transport}", ""]
    for fid in features:
        if fid not in FEATURES:
            print(f"unknown feature {fid!r}; known: {', '.join(sorted(FEATURES))}", file=sys.stderr)
            return 2
        steps = []
        for sid, method, path, kwargs, checks in FEATURES[fid]:
            r = getattr(client, method.lower())(path, **kwargs)
            results = [{"check": name, "passed": bool(pred(r))} for name, pred in checks]
            status = "PASS" if all(c["passed"] for c in results) else "FAIL"
            failed |= status == "FAIL"
            steps.append(
                {
                    "step": sid,
                    "method": method,
                    "path": path,
                    "status_code": r.status_code,
                    "request_id": r.headers.get("x-request-id"),
                    "body": r.content.decode("utf-8", "replace")[:2000],
                    "checks": results,
                    "status": status,
                }
            )
            lines.append(f"- {fid}/{sid}: {status} (HTTP {r.status_code})")
        out = {"feature": fid, "transport": transport, "steps": steps}
        (EVIDENCE / f"{fid}.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    (EVIDENCE / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines[2:]))
    print(f"drive {'PASS' if not failed else 'FAIL'} | evidence: {EVIDENCE.relative_to(ROOT)}")
    return 1 if failed else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("doctor")
    p = sub.add_parser("drive")
    p.add_argument("--base-url", help="drive an instance started with the Launch recipe instead of in-process")
    p.add_argument("features", nargs="+")
    args = parser.parse_args()
    return doctor() if args.command == "doctor" else drive(args.base_url, args.features)


if __name__ == "__main__":
    raise SystemExit(main())
