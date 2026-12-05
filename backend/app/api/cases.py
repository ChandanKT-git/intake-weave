import hashlib
from collections import Counter
from datetime import UTC, date, datetime, time, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.api.schemas import (
    ApprovalView,
    AuditView,
    CaseDetail,
    CaseList,
    CaseStatus,
    CaseSummary,
    CorrectionView,
    CreateCaseResponse,
    DocumentView,
    JobView,
    NoteView,
    QueueStats,
    Readiness,
    ReprocessRequest,
    ReviewView,
)
from app.core.config import settings
from app.core.contracts import PacketResult
from app.database.models import (
    Approval,
    AuditEvent,
    CaseRevision,
    Correction,
    Document,
    DocumentVersion,
    EvaluationCase,
    ExtractionRun,
    FindingRecord,
    Job,
    ReferralCase,
    ReviewAction,
    ReviewNote,
    RunDocument,
    TraceEvent,
    uid,
)
from app.database.session import get_session
from app.ingestion.parser import IngestionError, inspect_bytes
from app.ingestion.storage import store_bytes
from app.jobs.repository import CONFIGURATIONS, enqueue
from app.review.service import advance_revision, audit, locked_case, readiness

router = APIRouter(prefix="/cases", tags=["Referrals"])
DbSession = Annotated[Session, Depends(get_session)]


def summary(session: Session, case: ReferralCase) -> CaseSummary:
    run = session.get(ExtractionRun, case.current_run_id) if case.current_run_id else None
    job = session.scalar(select(Job).where(Job.run_id == case.current_run_id)) if run else None
    document_count = session.scalar(
        select(func.count())
        .select_from(Document)
        .where(Document.case_id == case.id, Document.active.is_(True))
    )
    open_count = 0
    if run and run.result:
        state = readiness(session, case)
        closed = set(state.resolved_finding_ids + state.dismissed_finding_ids)
        open_count = sum(
            f["id"] not in closed and f["severity"] == "blocker" for f in run.result["findings"]
        )
    return CaseSummary(
        id=case.id,
        reference=case.reference,
        revision=case.revision,
        status=case.status,
        patient_name=case.patient_name,
        service=case.service,
        current_run_id=case.current_run_id,
        created_at=case.created_at.replace(tzinfo=UTC),
        updated_at=case.updated_at.replace(tzinfo=UTC),
        document_count=document_count,
        open_finding_count=open_count,
        processing_stage=job.stage if job and job.status in {"queued", "running"} else None,
        configuration=run.configuration if run else None,
    )


def build_detail(session: Session, case: ReferralCase, run_id: str | None = None) -> CaseDetail:
    selected_run_id = run_id or case.current_run_id
    run = session.get(ExtractionRun, selected_run_id) if selected_run_id else None
    if run_id and (not run or run.case_id != case.id):
        raise HTTPException(404, "This extraction run does not belong to the referral.")
    historical = selected_run_id != case.current_run_id
    if historical:
        versions = session.scalars(
            select(DocumentVersion)
            .join(RunDocument, RunDocument.document_version_id == DocumentVersion.id)
            .where(RunDocument.run_id == selected_run_id)
        ).all()
        if not versions and run and run.result:
            versions = session.scalars(
                select(DocumentVersion).where(
                    DocumentVersion.id.in_([d["version_id"] for d in run.result["documents"]])
                )
            ).all()
    else:
        versions = session.scalars(
            select(DocumentVersion)
            .join(Document, Document.active_version_id == DocumentVersion.id)
            .where(Document.case_id == case.id, Document.active.is_(True))
        ).all()
    state = (
        readiness(session, case)
        if not historical
        else Readiness(
            can_approve=False,
            blockers=[
                "Historical evidence is read-only. Return to the current revision to review."
            ],
            resolved_finding_ids=[],
            dismissed_finding_ids=[],
            verified_field_count=0,
            policy_validation="historical",
        )
    )
    job = session.scalar(select(Job).where(Job.run_id == selected_run_id)) if run else None
    return CaseDetail(
        case=summary(session, case),
        result=PacketResult.model_validate(run.result) if run and run.result else None,
        documents=[
            DocumentView(
                id=v.document_id,
                version_id=v.id,
                name=v.original_name,
                media_type=v.media_type,
                byte_size=v.byte_size,
                sha256=v.sha256,
                version=v.version,
            )
            for v in versions
        ],
        corrections=[
            CorrectionView.model_validate(r)
            for r in session.scalars(
                select(Correction)
                .where(Correction.case_id == case.id, Correction.run_id == selected_run_id)
                .order_by(Correction.revision)
            )
        ],
        reviews=[
            ReviewView.model_validate(r)
            for r in session.scalars(
                select(ReviewAction)
                .where(ReviewAction.case_id == case.id, ReviewAction.run_id == selected_run_id)
                .order_by(ReviewAction.revision)
            )
        ],
        notes=[
            NoteView.model_validate(r)
            for r in session.scalars(
                select(ReviewNote)
                .where(ReviewNote.case_id == case.id)
                .order_by(ReviewNote.created_at)
            )
        ],
        audit=[
            AuditView.model_validate(r)
            for r in session.scalars(
                select(AuditEvent)
                .where(AuditEvent.case_id == case.id)
                .order_by(AuditEvent.created_at.desc())
            )
        ],
        approvals=[
            ApprovalView.model_validate(r)
            for r in session.scalars(
                select(Approval)
                .where(Approval.case_id == case.id)
                .order_by(Approval.created_at.desc())
            )
        ],
        readiness=state,
        job=JobView.model_validate(job) if job else None,
        historical=historical,
        evaluation_id=session.scalar(
            select(EvaluationCase.evaluation_id).where(EvaluationCase.case_id == case.id)
        ),
    )


@router.get("", response_model=CaseList)
def list_cases(
    session: DbSession,
    q: str = Query("", max_length=200),
    status: CaseStatus | None = None,
    service: str | None = Query(None, max_length=200),
    from_date: date | None = None,
    to_date: date | None = None,
    sort: Literal["updated_at", "patient_name", "service"] = "updated_at",
    order: Literal["asc", "desc"] = "desc",
    page: int = Query(1, ge=1),
    page_size: int = Query(15, ge=1, le=100),
):
    operational = ~ReferralCase.id.in_(select(EvaluationCase.case_id))
    query = select(ReferralCase).where(operational)
    if q:
        query = query.where(
            or_(
                func.lower(ReferralCase.patient_name).contains(q.lower(), autoescape=True),
                func.lower(ReferralCase.reference).contains(q.lower(), autoescape=True),
            )
        )
    if status:
        query = query.where(ReferralCase.status == status)
    if service:
        query = query.where(ReferralCase.service == service)
    if from_date:
        query = query.where(ReferralCase.created_at >= datetime.combine(from_date, time.min))
    if to_date:
        query = query.where(
            ReferralCase.created_at < datetime.combine(to_date + timedelta(days=1), time.min)
        )
    total = session.scalar(select(func.count()).select_from(query.subquery()))
    column = getattr(ReferralCase, sort)
    rows = session.scalars(
        query.order_by(column.asc() if order == "asc" else column.desc(), ReferralCase.id)
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    counts = Counter(
        dict(
            session.execute(
                select(ReferralCase.status, func.count())
                .where(operational)
                .group_by(ReferralCase.status)
            ).all()
        )
    )
    latencies = session.scalars(
        select(func.sum(TraceEvent.duration_ms))
        .join(ExtractionRun, ExtractionRun.id == TraceEvent.run_id)
        .where(
            ExtractionRun.status == "completed",
            TraceEvent.duration_ms.is_not(None),
            ~ExtractionRun.case_id.in_(select(EvaluationCase.case_id)),
        )
        .group_by(TraceEvent.run_id)
    ).all()
    categories = session.execute(
        select(FindingRecord.category, func.count())
        .join(ReferralCase, ReferralCase.current_run_id == FindingRecord.run_id)
        .where(operational)
        .group_by(FindingRecord.category)
        .order_by(func.count().desc())
    ).all()
    services = session.scalars(
        select(ReferralCase.service)
        .where(ReferralCase.service.is_not(None), operational)
        .distinct()
        .order_by(ReferralCase.service)
    ).all()
    return CaseList(
        items=[summary(session, case) for case in rows],
        total=total,
        page=page,
        page_size=page_size,
        services=services,
        stats=QueueStats(
            total=sum(counts.values()),
            needs_review=counts["Needs review"],
            processing=counts["New"] + counts["Processing"],
            ready=counts["Ready"],
            failed=counts["Failed"],
            escalated=counts["Escalated"],
            mean_processing_ms=sum(latencies) / len(latencies) if latencies else None,
            common_findings=[{"category": c, "count": n} for c, n in categories],
        ),
    )


def validated_uploads(files: list[UploadFile]) -> list[tuple[str, bytes, str, str]]:
    if not 1 <= len(files) <= settings.max_packet_files:
        raise HTTPException(422, f"Choose 1 to {settings.max_packet_files} documents.")
    uploads = []
    for file in files:
        name = (file.filename or "").replace("\\", "/").split("/")[-1]
        if not name or len(name) > 200 or any(ord(char) < 32 for char in name):
            raise HTTPException(422, "Use a document filename of 1–200 printable characters.")
        data = file.file.read(settings.max_file_bytes + 1)
        try:
            media_type = inspect_bytes(name, data)
        except IngestionError as exc:
            raise HTTPException(422, f"{name}: {exc}") from exc
        uploads.append((name, data, media_type, hashlib.sha256(data).hexdigest()))
    return uploads


def attach_upload(
    session: Session, case: ReferralCase, upload, document: Document | None = None
) -> DocumentVersion:
    name, data, media_type, digest = upload
    if document is None:
        document = Document(id=uid(), case_id=case.id, name=name)
        session.add(document)
        session.flush()
        version = 1
    else:
        previous = session.get(DocumentVersion, document.active_version_id)
        version = previous.version + 1
    version_id = uid()
    extension = {"application/pdf": ".pdf", "image/png": ".png", "image/jpeg": ".jpg"}[media_type]
    key = f"originals/{case.id}/{version_id}{extension}"
    store_bytes(data, key, digest)
    record = DocumentVersion(
        id=version_id,
        document_id=document.id,
        version=version,
        sha256=digest,
        storage_key=key,
        media_type=media_type,
        byte_size=len(data),
        original_name=name,
    )
    session.add(record)
    document.active_version_id = version_id
    document.name = name
    session.flush()
    return record


@router.post("", response_model=CreateCaseResponse, status_code=201)
def create_case(
    session: DbSession,
    files: Annotated[list[UploadFile], File()],
    synthetic_only: Annotated[bool, Form()],
    configuration: Annotated[str, Form()] = "baseline",
):
    if not synthetic_only:
        raise HTTPException(422, "Confirm that every document contains synthetic data only.")
    if configuration not in CONFIGURATIONS:
        raise HTTPException(
            409,
            "The requested configuration is unavailable. Provision local models before selecting it.",
        )
    uploads = validated_uploads(files)
    with session.begin():
        case_id = uid()
        case = ReferralCase(
            id=case_id, reference=f"IW-{case_id[:8].upper()}", status="New", revision=1
        )
        session.add(case)
        session.flush()
        session.add(CaseRevision(case_id=case.id, revision=1, reason="Synthetic packet uploaded"))
        seen, duplicates, duplicate_versions = {}, [], {}
        for upload in uploads:
            if upload[3] in seen:
                duplicates.append(upload[0])
                duplicate_versions.setdefault(seen[upload[3]], []).append(upload[0])
                continue
            version = attach_upload(session, case, upload)
            seen[upload[3]] = version.id
        audit(
            session,
            case,
            "packet.uploaded",
            {
                "document_count": len(seen),
                "duplicate_names": duplicates,
                "duplicate_versions": duplicate_versions,
                "synthetic_acknowledged": True,
            },
        )
        enqueue(session, case, configuration)
    return CreateCaseResponse.model_validate(case)


@router.get("/{case_id}", response_model=CaseDetail)
def get_case(case_id: str, session: DbSession, run_id: str | None = None):
    case = session.get(ReferralCase, case_id)
    if not case:
        raise HTTPException(404, "Referral not found.")
    return build_detail(session, case, run_id)


@router.post("/{case_id}/reprocess", response_model=CaseDetail)
def reprocess(case_id: str, request: ReprocessRequest, session: DbSession):
    if request.configuration not in CONFIGURATIONS:
        raise HTTPException(
            409, "The requested configuration is unavailable. Provision local models first."
        )
    case = locked_case(session, case_id, request.expected_revision)
    advance_revision(
        session, case, "Intentional reprocessing requested; prior approval invalidated"
    )
    enqueue(session, case, request.configuration)
    session.commit()
    return build_detail(session, case)


@router.post("/{case_id}/documents", response_model=CaseDetail)
def add_document(
    case_id: str,
    session: DbSession,
    files: Annotated[list[UploadFile], File()],
    expected_revision: Annotated[int, Form()],
    synthetic_only: Annotated[bool, Form()],
    replace_document_id: Annotated[str | None, Form()] = None,
):
    if not synthetic_only:
        raise HTTPException(422, "Only acknowledged synthetic documents can be attached.")
    uploads = validated_uploads(files)
    case = locked_case(session, case_id, expected_revision)
    docs = session.scalars(
        select(Document).where(Document.case_id == case.id, Document.active.is_(True))
    ).all()
    replacement = next((d for d in docs if d.id == replace_document_id), None)
    if replace_document_id and (not replacement or len(uploads) != 1):
        raise HTTPException(422, "Replace one existing document with exactly one file.")
    existing_hashes = set(
        session.scalars(
            select(DocumentVersion.sha256)
            .join(Document, Document.active_version_id == DocumentVersion.id)
            .where(Document.case_id == case.id)
        ).all()
    )
    fresh = [
        u
        for index, u in enumerate(uploads)
        if u[3] not in existing_hashes and u[3] not in {previous[3] for previous in uploads[:index]}
    ]
    if not fresh:
        raise HTTPException(409, "These exact document contents are already in this packet.")
    if len(docs) + len(fresh) - bool(replacement) > settings.max_packet_files:
        raise HTTPException(422, "The packet would exceed its document limit.")
    versions = [attach_upload(session, case, upload, replacement) for upload in fresh]
    advance_revision(session, case, "Document evidence changed; prior approval invalidated")
    audit(
        session,
        case,
        "document.replaced" if replacement else "document.added",
        {"version_ids": [v.id for v in versions]},
    )
    enqueue(session, case)
    session.commit()
    return build_detail(session, case)
