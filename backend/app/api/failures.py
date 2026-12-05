from collections import Counter
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.schemas import ApiModel, CategoryCount
from app.database.models import ExtractionRun, Job, TraceEvent
from app.database.session import get_session

router = APIRouter(prefix="/failures", tags=["Failures"])
DbSession = Annotated[Session, Depends(get_session)]
Category = Literal[
    "ingestion",
    "ocr",
    "classification",
    "extraction",
    "normalization",
    "retrieval",
    "validation",
    "agent",
    "workflow",
]


def category_for(node: str, code: str | None = None) -> str:
    if code and code.startswith("ocr"):
        return "ocr"
    if code and (code.startswith("model") or code == "configuration_unavailable"):
        return "agent"
    stage = node.split(":")[0]
    return {
        "ingest": "ingestion",
        "parse": "ingestion",
        "ocr": "ocr",
        "classify": "classification",
        "extract": "extraction",
        "validate_evidence": "validation",
        "reconcile": "normalization",
        "retrieve": "retrieval",
        "validate_requirements": "validation",
        "summarize": "agent",
    }.get(stage, "workflow")


class FailureView(ApiModel):
    id: str
    kind: Literal["node_attempt", "job", "rejected_candidate"]
    category: str
    run_id: str
    case_id: str
    node: str | None
    attempt: int | None
    message: str
    created_at: datetime
    field: str | None = None
    document_version_id: str | None = None
    page_number: int | None = None


class FailureList(ApiModel):
    items: list[FailureView]
    total: int
    page: int
    page_size: int
    categories: list[CategoryCount]


@router.get("", response_model=FailureList)
def list_failures(
    session: DbSession,
    category: Category | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=100),
):
    events = []
    traces = session.execute(
        select(TraceEvent, ExtractionRun.case_id)
        .join(ExtractionRun, ExtractionRun.id == TraceEvent.run_id)
        .where(TraceEvent.status.in_(["failed", "interrupted"]))
    ).all()
    traced_runs = set()
    for trace, case_id in traces:
        traced_runs.add(trace.run_id)
        events.append(
            FailureView(
                id=trace.id,
                kind="node_attempt",
                category=category_for(trace.node),
                run_id=trace.run_id,
                case_id=case_id,
                node=trace.node,
                attempt=trace.attempt,
                message=trace.error or "This attempt did not complete.",
                created_at=trace.created_at,
            )
        )
    for job in session.scalars(select(Job).where(Job.status == "failed")):
        if job.run_id not in traced_runs:
            events.append(
                FailureView(
                    id=job.id,
                    kind="job",
                    category=category_for(job.stage, job.error_category),
                    run_id=job.run_id,
                    case_id=job.case_id,
                    node=job.stage,
                    attempt=job.attempt,
                    message=job.error or "Processing did not complete.",
                    created_at=job.created_at,
                )
            )
    runs = session.execute(
        select(
            ExtractionRun.id,
            ExtractionRun.case_id,
            ExtractionRun.created_at,
            ExtractionRun.result["rejected_candidates"],
        ).where(ExtractionRun.status == "completed")
    ).all()
    for run_id, case_id, created_at, rejected in runs:
        for index, candidate in enumerate(rejected or []):
            events.append(
                FailureView(
                    id=f"{run_id}:rejected:{index}",
                    kind="rejected_candidate",
                    category="extraction",
                    run_id=run_id,
                    case_id=case_id,
                    node="extract",
                    attempt=None,
                    message=candidate["reason"],
                    created_at=created_at,
                    field=candidate["field"],
                    document_version_id=candidate["document_version_id"],
                    page_number=candidate["page_number"],
                )
            )
    counts = Counter(e.category for e in events)
    filtered = [e for e in events if category is None or e.category == category]
    filtered.sort(key=lambda e: (e.created_at, e.id), reverse=True)
    return FailureList(
        items=filtered[(page - 1) * page_size : page * page_size],
        total=len(filtered),
        page=page,
        page_size=page_size,
        categories=[CategoryCount(category=c, count=n) for c, n in sorted(counts.items())],
    )
