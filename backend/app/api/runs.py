from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.schemas import ApiModel, JobView, RevisionRequest
from app.database.models import AuditEvent, ExtractionRun, Job, NodeArtifact, TraceEvent, now
from app.database.session import get_session
from app.review.service import locked_case

router = APIRouter(prefix="/runs", tags=["Traces"])
DbSession = Annotated[Session, Depends(get_session)]


class RunView(ApiModel):
    id: str
    case_id: str
    input_revision: int
    configuration: str
    config_hash: str
    status: str
    created_at: datetime
    completed_at: datetime | None


class TraceView(ApiModel):
    id: str
    node: str
    attempt: int
    status: str
    duration_ms: int | None
    version: str
    inputs: dict
    outputs: dict | None
    error: str | None
    created_at: datetime


class RunList(ApiModel):
    items: list[RunView]
    total: int
    page: int
    page_size: int


class RunDetail(ApiModel):
    run: RunView
    job: JobView | None
    nodes: list[TraceView]
    cached_nodes: list[str]
    measured_node_ms: int | None


def run_detail(session: Session, run: ExtractionRun) -> RunDetail:
    traces = session.scalars(
        select(TraceEvent)
        .where(TraceEvent.run_id == run.id)
        .order_by(TraceEvent.created_at, TraceEvent.id)
    ).all()
    measured = [t.duration_ms for t in traces if t.duration_ms is not None]
    job = session.scalar(select(Job).where(Job.run_id == run.id))
    return RunDetail(
        run=RunView.model_validate(run),
        job=JobView.model_validate(job) if job else None,
        nodes=[TraceView.model_validate(t) for t in traces],
        cached_nodes=list(
            session.scalars(select(NodeArtifact.node).where(NodeArtifact.run_id == run.id))
        ),
        measured_node_ms=sum(measured) if measured else None,
    )


@router.get("", response_model=RunList)
def list_runs(
    session: DbSession,
    case_id: str | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=100),
):
    query = select(ExtractionRun)
    if case_id:
        query = query.where(ExtractionRun.case_id == case_id)
    total = session.scalar(select(func.count()).select_from(query.subquery()))
    runs = session.scalars(
        query.order_by(ExtractionRun.created_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    return RunList(
        items=[RunView.model_validate(r) for r in runs], total=total, page=page, page_size=page_size
    )


@router.get("/{run_id}", response_model=RunDetail)
def get_run(run_id: str, session: DbSession):
    run = session.get(ExtractionRun, run_id)
    if not run:
        raise HTTPException(404, "This processing run was not found.")
    return run_detail(session, run)


@router.post("/{run_id}/retry", response_model=RunDetail)
def retry_run(run_id: str, request: RevisionRequest, session: DbSession):
    run = session.get(ExtractionRun, run_id)
    if not run:
        raise HTTPException(404, "This processing run was not found.")
    case_id = run.case_id
    session.rollback()
    case = locked_case(session, case_id, request.expected_revision)
    run = session.get(ExtractionRun, run_id)
    job = session.scalar(select(Job).where(Job.run_id == run_id))
    if not job or job.status != "failed" or run.status != "failed":
        raise HTTPException(409, "Only a failed durable processing run can be retried.")
    if case.current_run_id != run_id or case.revision != run.input_revision:
        raise HTTPException(
            409, "The case changed after this run. Reprocess its current revision instead."
        )
    job.status, job.stage = "queued", "retry_queued"
    job.available_at, job.completed_at = now(), None
    job.max_attempts = job.attempt + 3
    job.lease_owner, job.lease_until = None, None
    job.error, job.error_category = None, None
    run.status, run.completed_at = "queued", None
    case.status, case.updated_at = "Processing", now()
    session.add(
        AuditEvent(
            case_id=case.id,
            action="processing.retry_requested",
            detail={"run_id": run_id, "revision": case.revision, "next_attempt": job.attempt + 1},
        )
    )
    session.commit()
    return run_detail(session, run)
