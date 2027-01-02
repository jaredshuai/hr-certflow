from __future__ import annotations

import csv
import logging
from datetime import UTC, datetime
from io import StringIO
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import Response
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.api.access import certificate_collection, certificate_document_item, require_permission
from app.api.deps import (
    RequestContext,
    audit_context_kwargs,
    get_current_operator,
    get_request_context,
)
from app.core.config import get_settings
from app.db.session import get_db
from app.domain.enums import DocumentStatus
from app.models import AiExtractionResult, AuditLog, CertificateDocument, EmployeeCertificate, ReviewTask
from app.schemas.certificates import EmployeeCertificateRead, TraceAuditLogRead
from app.schemas.documents import (
    ALLOWED_UPLOAD_CONTENT_TYPES,
    AiExtractionResultRead,
    CertificateDocumentPageRead,
    CertificateDocumentRead,
    CertificateDocumentTraceRead,
    RecognitionDispatchRead,
    RecognitionStatusRead,
    ReviewTaskRead,
    UploadIntentCreate,
    UploadIntentRead,
)
from app.services.audit import record_audit
from app.services.recognition_service import is_parsing_stale
from app.services.storage import ObjectStorage

router = APIRouter()

logger = logging.getLogger(__name__)

# S-07：boto3/httpx 的异常文本常带内网 endpoint、bucket、key 甚至签名 URL 片段，
# 只进服务端日志；failure_reason 对外仅保留业务校验文案或统一提示。
_UPLOAD_CONFIRM_FAILED_REASON = "上传确认失败，请稍后重试或联系管理员"


class UploadValidationError(ValueError):
    """上传确认的业务校验失败（大小/类型不一致）；文案面向用户，可落 failure_reason 并回显。

    存储层同样可能抛 ``ValueError``（含 endpoint/bucket/key 细节），所以对外文案只认这个子类。
    """


def _failure_reason(exc: Exception) -> str:
    """供 failure_reason 落库与回显：业务校验文案直接用，其余只给统一提示。"""
    if isinstance(exc, UploadValidationError):
        message = str(exc).splitlines()[0] if str(exc) else exc.__class__.__name__
        return message[:500]
    return _UPLOAD_CONFIRM_FAILED_REASON


def _normalize_content_type(value: str | None) -> str | None:
    return value.split(";")[0].strip().lower() if value else None


def _validate_uploaded_object(
    document: CertificateDocument,
    *,
    content_length: int,
    content_type: str | None,
) -> None:
    if document.file_size is not None and content_length != document.file_size:
        raise UploadValidationError(
            f"上传对象大小不一致：期望 {document.file_size} 字节，实际 {content_length} 字节"
        )

    normalized_content_type = _normalize_content_type(content_type or document.content_type)
    if normalized_content_type not in ALLOWED_UPLOAD_CONTENT_TYPES:
        allowed = ", ".join(sorted(ALLOWED_UPLOAD_CONTENT_TYPES))
        raise UploadValidationError(f"上传对象类型必须是: {allowed}")


def _document_statement(
    *,
    keyword: str | None = None,
    employee_id: UUID | None = None,
    status_filter: DocumentStatus | None = None,
    created_at_from: datetime | None = None,
    created_at_to: datetime | None = None,
):
    statement = select(CertificateDocument)
    if keyword:
        like = f"%{keyword.strip()}%"
        statement = statement.where(
            or_(
                CertificateDocument.original_filename.ilike(like),
                CertificateDocument.storage_key.ilike(like),
                CertificateDocument.failure_reason.ilike(like),
            )
        )
    if employee_id:
        statement = statement.where(CertificateDocument.employee_id == employee_id)
    if status_filter:
        statement = statement.where(CertificateDocument.status == status_filter)
    if created_at_from:
        statement = statement.where(CertificateDocument.created_at >= created_at_from)
    if created_at_to:
        statement = statement.where(CertificateDocument.created_at <= created_at_to)
    return statement


def build_certificate_documents_csv(rows: list[CertificateDocument]) -> str:
    output = StringIO()
    writer = csv.writer(output)
    writer.writerow([
        "文件名",
        "状态",
        "文件类型",
        "文件大小",
        "SHA256",
        "存储 Key",
        "失败原因",
        "创建时间",
        "更新时间",
    ])
    for row in rows:
        writer.writerow([
            row.original_filename,
            row.status.value,
            row.content_type or "",
            row.file_size or "",
            row.sha256 or "",
            row.storage_key,
            row.failure_reason or "",
            row.created_at.isoformat() if row.created_at else "",
            row.updated_at.isoformat() if row.updated_at else "",
        ])
    return "\ufeff" + output.getvalue()


def _load_document_trace_audit_logs(
    db: Session,
    *,
    document: CertificateDocument,
    ai_results: list[AiExtractionResult],
    review_tasks: list[ReviewTask],
    certificates: list[EmployeeCertificate],
) -> list[AuditLog]:
    from app.services.audit import load_audit_logs_for_resources

    resource_ids = {str(document.id)}
    resource_ids.update(str(result.id) for result in ai_results)
    resource_ids.update(str(task.id) for task in review_tasks)
    resource_ids.update(str(certificate.id) for certificate in certificates)

    return load_audit_logs_for_resources(db, resource_ids)


@router.get(
    "",
    response_model=list[CertificateDocumentRead],
    dependencies=[Depends(require_permission("certificate.manage", certificate_collection))],
)
def list_documents(
    db: Session = Depends(get_db),
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[CertificateDocument]:
    statement = (
        select(CertificateDocument)
        .order_by(CertificateDocument.created_at.desc())
        .limit(limit)
        .offset(offset)
    )
    return list(db.scalars(statement).all())


@router.get(
    "/page",
    response_model=CertificateDocumentPageRead,
    dependencies=[Depends(require_permission("certificate.manage", certificate_collection))],
)
def page_documents(
    db: Session = Depends(get_db),
    current: int = 1,
    page_size: int = 20,
    keyword: str | None = None,
    employee_id: UUID | None = None,
    status: DocumentStatus | None = None,
    created_at_from: datetime | None = None,
    created_at_to: datetime | None = None,
) -> CertificateDocumentPageRead:
    current = max(current, 1)
    page_size = min(max(page_size, 1), 200)
    filtered = _document_statement(
        keyword=keyword,
        employee_id=employee_id,
        status_filter=status,
        created_at_from=created_at_from,
        created_at_to=created_at_to,
    )
    total = int(db.scalar(select(func.count()).select_from(filtered.subquery())) or 0)
    rows = db.scalars(
        filtered.order_by(CertificateDocument.created_at.desc()).limit(page_size).offset((current - 1) * page_size)
    ).all()
    return CertificateDocumentPageRead(data=[CertificateDocumentRead.model_validate(row) for row in rows], total=total)


@router.get(
    "/export.csv",
    dependencies=[Depends(require_permission("certificate.manage", certificate_collection))],
)
def export_documents_csv(
    db: Session = Depends(get_db),
    keyword: str | None = None,
    employee_id: UUID | None = None,
    status: DocumentStatus | None = None,
    created_at_from: datetime | None = None,
    created_at_to: datetime | None = None,
) -> Response:
    rows = list(
        db.scalars(
            _document_statement(
                keyword=keyword,
                employee_id=employee_id,
                status_filter=status,
                created_at_from=created_at_from,
                created_at_to=created_at_to,
            ).order_by(CertificateDocument.created_at.desc())
        ).all()
    )
    return Response(
        content=build_certificate_documents_csv(rows),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="certificate-documents.csv"'},
    )


@router.get(
    "/{document_id}/trace",
    response_model=CertificateDocumentTraceRead,
    dependencies=[Depends(require_permission("certificate.manage", certificate_document_item))],
)
def get_certificate_document_trace(
    document_id: UUID,
    db: Session = Depends(get_db),
) -> CertificateDocumentTraceRead:
    document = db.get(CertificateDocument, document_id)
    if not document:
        raise HTTPException(status_code=404, detail="Document not found")

    ai_results = list(
        db.scalars(
            select(AiExtractionResult)
            .where(AiExtractionResult.document_id == document.id)
            .order_by(AiExtractionResult.created_at.desc())
        ).all()
    )
    review_tasks = list(
        db.scalars(
            select(ReviewTask)
            .where(ReviewTask.document_id == document.id)
            .order_by(ReviewTask.created_at.desc())
        ).all()
    )
    certificates = list(
        db.scalars(
            select(EmployeeCertificate)
            .where(EmployeeCertificate.source_document_id == document.id)
            .order_by(EmployeeCertificate.created_at.desc())
        ).all()
    )
    audit_logs = _load_document_trace_audit_logs(
        db,
        document=document,
        ai_results=ai_results,
        review_tasks=review_tasks,
        certificates=certificates,
    )

    return CertificateDocumentTraceRead(
        source_document=CertificateDocumentRead.model_validate(document),
        ai_results=[AiExtractionResultRead.model_validate(result) for result in ai_results],
        review_tasks=[ReviewTaskRead.model_validate(task) for task in review_tasks],
        certificates=[EmployeeCertificateRead.model_validate(certificate) for certificate in certificates],
        audit_logs=[
            TraceAuditLogRead(
                id=log.id,
                action=log.action,
                resource_type=log.resource_type,
                resource_id=log.resource_id,
                actor_name=log.actor_name,
                request_id=log.request_id,
                ip_address=log.ip_address,
                created_at=log.created_at,
            )
            for log in audit_logs
        ],
    )


@router.post(
    "/upload-intents",
    response_model=UploadIntentRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_permission("certificate.manage", certificate_collection))],
)
def create_upload_intent(
    payload: UploadIntentCreate,
    db: Session = Depends(get_db),
    request_context: RequestContext | None = Depends(get_request_context),
) -> UploadIntentRead:
    settings = get_settings()
    storage = ObjectStorage(settings)
    intent = storage.create_upload_intent(
        original_filename=payload.original_filename,
        content_type=payload.content_type,
    )
    document = CertificateDocument(
        employee_id=payload.employee_id,
        status=DocumentStatus.PENDING_UPLOAD,
        storage_bucket=intent.bucket,
        storage_key=intent.key,
        original_filename=payload.original_filename,
        content_type=payload.content_type,
        file_size=payload.file_size,
    )
    db.add(document)
    db.flush()
    record_audit(
        db,
        action="certificate_document.upload_intent.create",
        resource_type="certificate_document",
        resource_id=str(document.id),
        after={
            "storage_bucket": intent.bucket,
            "storage_key": intent.key,
            "original_filename": payload.original_filename,
        },
        **audit_context_kwargs(request_context),
    )
    db.commit()
    db.refresh(document)
    return UploadIntentRead(
        document_id=document.id,
        storage_bucket=intent.bucket,
        storage_key=intent.key,
        upload_url=intent.upload_url,
        read_url=intent.read_url,
    )


def _document_read_with_duplicates(db: Session, document: CertificateDocument) -> CertificateDocumentRead:
    duplicate_ids: list[UUID] = []
    if document.sha256:
        duplicate_ids = list(
            db.scalars(
                select(CertificateDocument.id).where(
                    CertificateDocument.sha256 == document.sha256,
                    CertificateDocument.id != document.id,
                    CertificateDocument.status != DocumentStatus.ARCHIVED,
                )
            ).all()
        )
    return CertificateDocumentRead.model_validate(document).model_copy(
        update={"duplicate_document_ids": duplicate_ids}
    )


@router.post(
    "/{document_id}/confirm-upload",
    response_model=CertificateDocumentRead,
    dependencies=[Depends(require_permission("certificate.manage", certificate_document_item))],
)
def confirm_document_upload(
    document_id: UUID,
    db: Session = Depends(get_db),
    request_context: RequestContext | None = Depends(get_request_context),
) -> CertificateDocumentRead:
    document = db.get(CertificateDocument, document_id)
    if not document:
        raise HTTPException(status_code=404, detail="Document not found")
    if document.status in {DocumentStatus.PARSING, DocumentStatus.PENDING_REVIEW, DocumentStatus.CONFIRMED}:
        raise HTTPException(status_code=409, detail="Document is already in workflow")
    if document.status == DocumentStatus.ARCHIVED:
        raise HTTPException(status_code=409, detail="Document is archived")
    if document.status == DocumentStatus.UPLOADED and document.sha256:
        return _document_read_with_duplicates(db, document)

    settings = get_settings()
    storage = ObjectStorage(settings)
    try:
        metadata = storage.head_object(bucket=document.storage_bucket, key=document.storage_key)
        _validate_uploaded_object(
            document,
            content_length=metadata.content_length,
            content_type=metadata.content_type,
        )
        sha256 = storage.calculate_sha256(bucket=document.storage_bucket, key=document.storage_key)
    except Exception as exc:
        reason = _failure_reason(exc)
        if not isinstance(exc, UploadValidationError):
            # 原始异常（含内网细节，包括存储层抛的 ValueError）仅进服务端日志，不落 failure_reason。
            logger.exception("Upload confirmation failed for document %s", document_id)
        document.status = DocumentStatus.FAILED
        document.failure_reason = reason
        record_audit(
            db,
            action="certificate_document.upload.confirm.failed",
            resource_type="certificate_document",
            resource_id=str(document.id),
            after={
                "status": DocumentStatus.FAILED.value,
                "failure_reason": reason,
            },
            **audit_context_kwargs(request_context),
        )
        db.commit()
        raise HTTPException(status_code=409, detail="Upload confirmation failed") from exc

    document.status = DocumentStatus.UPLOADED
    document.file_size = metadata.content_length
    document.content_type = _normalize_content_type(metadata.content_type) or document.content_type
    document.sha256 = sha256
    document.failure_reason = None
    record_audit(
        db,
        action="certificate_document.upload.confirm",
        resource_type="certificate_document",
        resource_id=str(document.id),
        after={
            "status": DocumentStatus.UPLOADED.value,
            "storage_bucket": document.storage_bucket,
            "storage_key": document.storage_key,
            "file_size": document.file_size,
            "content_type": document.content_type,
            "sha256": document.sha256,
        },
        **audit_context_kwargs(request_context),
    )
    db.commit()
    db.refresh(document)
    return _document_read_with_duplicates(db, document)


@router.post(
    "/{document_id}/recognize-async",
    response_model=RecognitionDispatchRead,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_permission("certificate.manage", certificate_document_item))],
)
def recognize_document_async(
    document_id: UUID,
    db: Session = Depends(get_db),
    request_context: RequestContext | None = Depends(get_request_context),
    user: str = Depends(get_current_operator),
) -> RecognitionDispatchRead:
    document = db.get(CertificateDocument, document_id)
    if not document:
        raise HTTPException(status_code=404, detail="Document not found")
    if document.status == DocumentStatus.PENDING_UPLOAD or (
        document.status == DocumentStatus.FAILED and not document.sha256
    ):
        raise HTTPException(status_code=409, detail="Document upload is not confirmed")
    if document.status in {DocumentStatus.CONFIRMED, DocumentStatus.ARCHIVED}:
        raise HTTPException(status_code=409, detail="Document is already closed")
    timeout_minutes = get_settings().recognition_parsing_timeout_minutes
    if document.status == DocumentStatus.PARSING and not is_parsing_stale(
        document, now=datetime.now(UTC), timeout_minutes=timeout_minutes
    ):
        raise HTTPException(status_code=409, detail="原件正在识别中，请稍后查看结果")

    document.status = DocumentStatus.PARSING
    record_audit(
        db,
        action="certificate_document.recognize.dispatched",
        resource_type="certificate_document",
        resource_id=str(document.id),
        after={"status": DocumentStatus.PARSING.value, "user": user},
        **audit_context_kwargs(request_context),
    )
    db.commit()

    from app.tasks.documents import run_certificate_recognition

    actor_source = request_context.actor_source if request_context else None
    task = run_certificate_recognition.delay(str(document.id), user, actor_source)
    return RecognitionDispatchRead(
        document_id=document.id,
        status=DocumentStatus.PARSING,
        task_id=task.id,
    )


@router.get(
    "/{document_id}/recognition-status",
    response_model=RecognitionStatusRead,
    dependencies=[Depends(require_permission("certificate.manage", certificate_document_item))],
)
def get_recognition_status(
    document_id: UUID,
    db: Session = Depends(get_db),
) -> RecognitionStatusRead:
    document = db.get(CertificateDocument, document_id)
    if not document:
        raise HTTPException(status_code=404, detail="Document not found")

    ai_result_id = None
    if document.status == DocumentStatus.PENDING_REVIEW or document.status == DocumentStatus.CONFIRMED:
        latest_result = db.scalar(
            select(AiExtractionResult)
            .where(AiExtractionResult.document_id == document.id)
            .order_by(AiExtractionResult.created_at.desc())
            .limit(1)
        )
        if latest_result:
            ai_result_id = latest_result.id

    return RecognitionStatusRead(
        document_id=document.id,
        status=document.status,
        ai_result_id=ai_result_id,
        failure_reason=document.failure_reason,
    )
