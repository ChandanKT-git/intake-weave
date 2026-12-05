"""Synthetic policy API. Parsing runs in FastAPI's sync endpoint thread pool."""

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.core.config import settings
from app.database.models import PolicyChunk, PolicyDocument, PolicyVersion, Requirement
from app.database.session import get_session
from app.retrieval.service import import_policy

router = APIRouter(prefix="/policies", tags=["Synthetic policies"])
DbSession = Annotated[Session, Depends(get_session)]


class PolicyView(BaseModel):
    id: str
    document_id: str
    policy_key: str
    version: int
    declared_version: str
    active: bool
    service: str
    payer: str
    effective_from: date
    synthetic: bool = True
    disclaimer: str = "Synthetic demo only; not clinical guidance or a coverage determination."
    index_status: str
    parser_version: str
    source: dict
    sections: list[dict]
    requirements: list[dict]


class PolicyList(BaseModel):
    items: list[PolicyView]


def policy_view(session: Session, version: PolicyVersion) -> PolicyView:
    document = session.get(PolicyDocument, version.document_id)
    chunks = session.scalars(
        select(PolicyChunk)
        .where(PolicyChunk.policy_version_id == version.id)
        .order_by(PolicyChunk.source_start)
    ).all()
    requirements = session.scalars(
        select(Requirement)
        .where(Requirement.policy_version_id == version.id)
        .order_by(Requirement.source_start)
    ).all()
    return PolicyView(
        id=version.id,
        document_id=document.id,
        policy_key=document.policy_key,
        version=version.version,
        declared_version=version.declared_version,
        active=document.active_version_id == version.id,
        service=version.service,
        payer=version.payer,
        effective_from=version.effective_from,
        index_status=version.index_status,
        parser_version=version.parser_version,
        source={
            "name": version.original_name,
            "media_type": version.media_type,
            "byte_size": version.byte_size,
            "sha256": version.sha256,
            "text_sha256": version.text_sha256,
            "text": version.source_text,
            "offset_unit": "unicode_codepoint",
            "offset_end": "exclusive",
            "provenance": version.provenance,
        },
        sections=[
            {
                "id": c.id,
                "quote": c.quote,
                "source_start": c.source_start,
                "source_end": c.source_end,
                "source_text_sha256": c.source_text_sha256,
                "page_number": c.page_number,
            }
            for c in chunks
        ],
        requirements=[
            {
                "id": r.id,
                "policy_version_id": r.policy_version_id,
                "chunk_id": r.chunk_id,
                "kind": r.kind,
                "target": r.target,
                "quote": r.quote,
                "source_start": r.source_start,
                "source_end": r.source_end,
                "explanation": r.explanation,
                "supported": r.kind != "unsupported",
            }
            for r in requirements
        ],
    )


@router.get("", response_model=PolicyList)
def list_policies(session: DbSession):
    versions = session.scalars(
        select(PolicyVersion).order_by(PolicyVersion.document_id, PolicyVersion.version.desc())
    ).all()
    return PolicyList(items=[policy_view(session, version) for version in versions])


@router.get("/{version_id}", response_model=PolicyView)
def get_policy(version_id: str, session: DbSession):
    version = session.get(PolicyVersion, version_id)
    if not version:
        raise HTTPException(404, "Policy version not found.")
    return policy_view(session, version)


@router.post("", response_model=PolicyView, status_code=201)
def upload_policy(
    session: DbSession,
    files: Annotated[UploadFile, File()],
    synthetic_only: Annotated[bool, Form()],
):
    data = files.file.read(settings.max_file_bytes + 1)
    try:
        session.execute(text("BEGIN IMMEDIATE"))
        version = import_policy(session, data, files.filename or "", synthetic_only)
        response = policy_view(session, version)
        session.commit()
    except ValueError as exc:
        session.rollback()
        raise HTTPException(422, str(exc)) from exc
    except Exception:
        session.rollback()
        raise
    return response
