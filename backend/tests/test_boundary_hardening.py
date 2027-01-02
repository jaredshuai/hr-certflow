from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.api.routes import certificate_types as certificate_types_route
from app.api.routes import certificates as certificates_route
from app.api.routes import employees as employees_route
from app.api.routes import internal as internal_route
from app.api.routes import reminders as reminders_route
from app.api.routes import reviews as reviews_route
from app.core.config import Settings, get_settings
from app.db.session import get_db
from app.domain.enums import CertificateStatus, DocumentStatus, EmploymentStatus, ReviewStatus
from app.main import create_app
from app.models import (
    AuditLog,
    CertificateDocument,
    CertificateType,
    Employee,
    EmployeeCertificate,
    ReminderTask,
    ReviewTask,
)
from app.schemas.certificates import (
    CertificateTypeCreate,
    CertificateTypeUpdate,
    EmployeeCertificateCreate,
    EmployeeCertificateUpdate,
)
from app.schemas.documents import ReviewApproveItem, UploadIntentCreate
from app.schemas.employees import EmployeeCreate, EmployeeUpdate
from app.schemas.reminders import ReminderPolicyCreate, ReminderPolicyUpdate


class _NoopDb:
    def scalars(self, _statement: Any) -> Any:
        class _Empty:
            def all(self) -> list[Any]:
                return []

        return _Empty()


def _offline_client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    get_settings.cache_clear()
    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.setenv("AUTH_REQUIRED", "false")
    monkeypatch.delenv("APP_ID", raising=False)
    get_settings.cache_clear()
    app = create_app()
    app.dependency_overrides[get_db] = lambda: _NoopDb()
    return TestClient(app)


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/audit-logs",
        "/api/v1/employees",
        "/api/v1/certificates",
        "/api/v1/documents",
    ],
)
@pytest.mark.parametrize(
    "query",
    [
        "limit=0",
        "limit=-5",
        "limit=501",
        "offset=-1",
    ],
)
def test_collection_list_endpoints_reject_out_of_range_pagination(
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    query: str,
) -> None:
    with _offline_client(monkeypatch) as client:
        response = client.get(f"{path}?{query}")
    assert response.status_code == 422
    get_settings.cache_clear()


@pytest.mark.parametrize(
    ("path", "max_bytes"),
    [
        ("/api/v1/employees/import.csv", employees_route.MAX_CSV_IMPORT_SIZE_BYTES),
        ("/api/v1/certificate-types/import.csv", certificate_types_route.MAX_CSV_IMPORT_SIZE_BYTES),
    ],
)
def test_csv_import_rejects_oversized_files_with_400(
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    max_bytes: int,
) -> None:
    oversized = b"a" * (max_bytes + 1)
    with _offline_client(monkeypatch) as client:
        response = client.post(path, files={"file": ("too-big.csv", oversized, "text/csv")})
    assert response.status_code == 400
    assert "5MB" in response.json()["detail"]
    get_settings.cache_clear()


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/employees/import.csv",
        "/api/v1/certificate-types/import.csv",
    ],
)
def test_csv_import_rejects_undecodable_binary_payload_with_400(
    monkeypatch: pytest.MonkeyPatch,
    path: str,
) -> None:
    # 0xFF 0xFE 0x80 is invalid in both UTF-8 and GB18030.
    bad_bytes = b"\xff\xfe\x80\x80"
    with _offline_client(monkeypatch) as client:
        response = client.post(path, files={"file": ("corrupt.csv", bad_bytes, "text/csv")})
    assert response.status_code == 400
    assert "编码" in response.json()["detail"]
    get_settings.cache_clear()


def test_trigger_header_validation_rejects_media_type_prefix_spoof() -> None:
    settings = Settings(
        app_env="dev",
        company_scheduler_job_name="hr-certflow-certificate-expiry-scan",
        pod_namespace="hr-certflow-dev",
    )
    base_headers = {
        "X-Job-Run-Id": "run-12345678",
        "X-Idempotency-Key": "hr-certflow-certificate-expiry-scan:1735689600",
        "X-CronJob-Name": "hr-certflow-dev/hr-certflow-certificate-expiry-scan",
        "X-Trigger-Type": "scheduled",
        "X-Scheduled-At": "2026-01-01T00:00:00Z",
    }

    req_bad, err_bad = internal_route.validate_trigger_headers(
        {**base_headers, "Content-Type": "application/json-evil"},
        settings=settings,
    )
    assert req_bad is None
    assert err_bad == "INVALID_CONTENT_TYPE"

    req_ok, err_ok = internal_route.validate_trigger_headers(
        {**base_headers, "Content-Type": "application/json; charset=utf-8"},
        settings=settings,
    )
    assert err_ok is None
    assert req_ok is not None


def test_schemas_reject_blank_required_strings_and_normalize_upload_content_type() -> None:
    with pytest.raises(ValueError, match="original_filename must not be blank"):
        UploadIntentCreate(original_filename="   ", content_type="application/pdf", file_size=10)

    normalized = UploadIntentCreate(
        original_filename="  cert.png  ",
        content_type="IMAGE/PNG; charset=binary",
        file_size=10,
    )
    assert normalized.original_filename == "cert.png"
    assert normalized.content_type == "image/png"

    with pytest.raises(ValueError, match="employee_no must not be blank"):
        EmployeeCreate(employee_no="   ", name="张三")
    with pytest.raises(ValueError, match="name must not be blank"):
        EmployeeUpdate(name=" \t ")

    with pytest.raises(ValueError, match="code must not be blank"):
        CertificateTypeCreate(code="   ", name="安全员证")
    with pytest.raises(ValueError, match="name must not be blank"):
        CertificateTypeUpdate(name="   ")

    emp_id = uuid.uuid4()
    type_id = uuid.uuid4()
    with pytest.raises(ValueError, match="holder_name must not be blank"):
        EmployeeCertificateCreate(employee_id=emp_id, certificate_type_id=type_id, holder_name="   ")
    with pytest.raises(ValueError, match="holder_name must not be blank"):
        EmployeeCertificateUpdate(holder_name="   ")
    with pytest.raises(ValueError, match="holder_name must not be blank"):
        ReviewApproveItem(employee_id=emp_id, certificate_type_id=type_id, holder_name="   ")

    with pytest.raises(ValueError, match="name must not be blank"):
        ReminderPolicyCreate(name="   ")
    with pytest.raises(ValueError, match="name must not be blank"):
        ReminderPolicyUpdate(name="   ")


def test_list_review_tasks_reuses_single_object_storage_instance(monkeypatch: pytest.MonkeyPatch) -> None:
    now = datetime.now(UTC)
    doc = CertificateDocument(
        id=uuid.uuid4(),
        status=DocumentStatus.PENDING_REVIEW,
        storage_bucket="bucket",
        storage_key="k/demo.pdf",
        original_filename="demo.pdf",
    )
    tasks = []
    for _ in range(3):
        task = ReviewTask(
            id=uuid.uuid4(),
            document_id=doc.id,
            status=ReviewStatus.PENDING,
            created_at=now,
            updated_at=now,
        )
        task.document = doc
        tasks.append(task)

    class _Db:
        def scalars(self, _stmt: Any) -> Any:
            class _Res:
                def all(self) -> list[ReviewTask]:
                    return tasks

            return _Res()

    created_instances = 0

    class _CountingStorage:
        def __init__(self, settings: Settings) -> None:
            nonlocal created_instances
            created_instances += 1
            self.settings = settings

        def create_read_url(self, *, bucket: str, key: str) -> str:
            return f"https://signed.example.test/{bucket}/{key}"

    monkeypatch.setattr(reviews_route, "get_settings", lambda: Settings())
    monkeypatch.setattr(reviews_route, "ObjectStorage", _CountingStorage)

    result = reviews_route.list_review_tasks(status=None, db=_Db())  # type: ignore[arg-type]

    assert len(result) == 3
    assert created_instances == 1
    assert all(item.document_read_url for item in result)


def test_certificate_trace_matches_secondary_certificate_from_multi_cert_approval() -> None:
    now = datetime(2026, 6, 1, 10, 0, tzinfo=UTC)
    first_cert_id = uuid.uuid4()
    second_cert_id = uuid.uuid4()
    employee = Employee(
        id=uuid.uuid4(),
        employee_no="E100",
        name="李四",
        employment_status=EmploymentStatus.ACTIVE,
        created_at=now,
        updated_at=now,
    )
    cert_type = CertificateType(id=uuid.uuid4(), code="ELEC", name="电工证")
    second_cert = EmployeeCertificate(
        id=second_cert_id,
        employee_id=employee.id,
        certificate_type_id=cert_type.id,
        holder_name="李四",
        valid_to=date(2027, 6, 1),
        status=CertificateStatus.ACTIVE,
        created_at=now,
        updated_at=now,
    )
    multi_approve_log = AuditLog(
        id=uuid.uuid4(),
        action="review_task.approve",
        resource_type="review_task",
        resource_id=str(uuid.uuid4()),
        actor_name="HR",
        after={
            "certificate_id": str(first_cert_id),
            "certificate_ids": [str(first_cert_id), str(second_cert_id)],
        },
        created_at=now,
    )

    class _TraceAuditDb:
        def __init__(self) -> None:
            self.calls = 0

        def scalars(self, _stmt: Any) -> Any:
            self.calls += 1
            rows = [] if self.calls == 1 else [multi_approve_log]

            class _Res:
                def all(self) -> list[AuditLog]:
                    return rows

            return _Res()

    logs = certificates_route._load_certificate_trace_audit_logs(_TraceAuditDb(), second_cert)  # type: ignore[arg-type]
    assert [log.id for log in logs] == [multi_approve_log.id]


def test_reminder_timeline_audit_loader_delegates_to_shared_helper(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}
    task_id = uuid.uuid4()
    cert_id = uuid.uuid4()
    policy_id = uuid.uuid4()
    task = ReminderTask(
        id=task_id,
        employee_certificate_id=cert_id,
        policy_id=policy_id,
        trigger_date=date(2026, 6, 1),
        idempotency_key=f"{cert_id}:2026-07-01",
    )

    def _fake_loader(db: Any, resource_ids: Any) -> list[AuditLog]:
        captured["db"] = db
        captured["resource_ids"] = set(resource_ids)
        return []

    monkeypatch.setattr("app.services.audit.load_audit_logs_for_resources", _fake_loader)
    sentinel_db = object()

    assert reminders_route._load_reminder_timeline_audit_logs(sentinel_db, task) == []  # type: ignore[arg-type]
    assert captured["db"] is sentinel_db
    assert captured["resource_ids"] == {str(task_id), str(cert_id), str(policy_id)}
