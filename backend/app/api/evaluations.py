"""Queue and inspect persisted evaluations; no inference in request handlers."""

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.database.models import EvaluationRun
from app.database.session import get_session
from app.evaluation.datasets import DatasetError
from app.evaluation.runner import EvaluationError, enqueue_evaluation, evaluation_progress

router = APIRouter(prefix="/evaluations", tags=["Evaluations"])
DbSession = Annotated[Session, Depends(get_session)]
Configuration = Literal["baseline", "improved"]


class EvaluationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dataset: Literal["smoke-v1", "benchmark-v1"]
    split: Literal["train", "dev", "test"]
    configurations: list[Configuration] = Field(min_length=1, max_length=2)

    @field_validator("configurations")
    @classmethod
    def distinct_configurations(cls, value):
        if len(set(value)) != len(value):
            raise ValueError("Configurations must be distinct.")
        return value


class EvaluationProgress(BaseModel):
    mapped: int
    terminal: int
    completed: int
    failed: int
    superseded: int
    queued: int
    running: int


class EvaluationSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    dataset: str
    dataset_hash: str
    split: Literal["train", "dev", "test"]
    configurations: list[Configuration]
    status: Literal["queued", "running", "completed", "failed"]
    total: int
    progress: EvaluationProgress
    error: str | None
    created_at: datetime
    completed_at: datetime | None


class EvaluationDetail(EvaluationSummary):
    report: dict[str, JsonValue] | None


class EvaluationList(BaseModel):
    items: list[EvaluationSummary]
    total: int
    limit: int
    offset: int


def evaluation_view(session: Session, evaluation: EvaluationRun) -> EvaluationDetail:
    return EvaluationDetail(
        **{
            key: getattr(evaluation, key)
            for key in EvaluationDetail.model_fields
            if key != "progress"
        },
        progress=EvaluationProgress(**evaluation_progress(session, evaluation.id)),
    )


def _get(session: Session, evaluation_id: str) -> EvaluationRun:
    evaluation = session.get(EvaluationRun, evaluation_id)
    if not evaluation:
        raise HTTPException(404, "Evaluation not found.")
    return evaluation


@router.post("", response_model=EvaluationDetail, status_code=202)
def create_evaluation(request: EvaluationRequest, session: DbSession):
    try:
        evaluation = enqueue_evaluation(session, **request.model_dump())
    except EvaluationError as exc:
        raise HTTPException(exc.status_code, str(exc)) from exc
    except DatasetError as exc:
        raise HTTPException(422, str(exc)) from exc
    return evaluation_view(session, evaluation)


@router.get("", response_model=EvaluationList)
def list_evaluations(
    session: DbSession,
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    rows = session.scalars(
        select(EvaluationRun)
        .order_by(EvaluationRun.created_at.desc(), EvaluationRun.id)
        .limit(limit)
        .offset(offset)
    ).all()
    return EvaluationList(
        items=[evaluation_view(session, row) for row in rows],
        total=session.scalar(select(func.count()).select_from(EvaluationRun)),
        limit=limit,
        offset=offset,
    )


@router.get("/{evaluation_id}", response_model=EvaluationDetail)
def get_evaluation(evaluation_id: str, session: DbSession):
    return evaluation_view(session, _get(session, evaluation_id))


@router.get("/{evaluation_id}/export", response_model=EvaluationDetail)
def export_evaluation(evaluation_id: str, session: DbSession, response: Response):
    evaluation = _get(session, evaluation_id)
    response.headers["Content-Disposition"] = (
        f'attachment; filename="evaluation-{evaluation.id}.json"'
    )
    return evaluation_view(session, evaluation)
