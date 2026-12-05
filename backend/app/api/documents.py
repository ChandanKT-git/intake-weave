import hashlib

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse
from sqlalchemy import select

from app.api.cases import DbSession
from app.core.contracts import PageArtifact
from app.database.models import DocumentVersion, PageRecord
from app.ingestion.storage import resolve_storage

router = APIRouter(prefix="/documents", tags=["Original evidence"])


@router.get("/{version_id}/original")
def original_document(version_id: str, session: DbSession):
    version = session.get(DocumentVersion, version_id)
    if not version:
        raise HTTPException(404, "Document version not found.")
    path = resolve_storage(version.storage_key)
    if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != version.sha256:
        raise HTTPException(
            409,
            "Original document failed its integrity check. Do not rely on this evidence; re-upload the source.",
        )
    return FileResponse(
        path,
        media_type=version.media_type,
        filename=version.original_name,
        content_disposition_type="inline",
        headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "sandbox",
        },
    )


@router.get("/{version_id}/pages/{page_number}", response_model=PageArtifact)
def page_artifact(
    version_id: str, page_number: int, session: DbSession, run_id: str = Query(min_length=1)
):
    page = session.scalar(
        select(PageRecord).where(
            PageRecord.document_version_id == version_id,
            PageRecord.run_id == run_id,
            PageRecord.page_number == page_number,
        )
    )
    if not page:
        raise HTTPException(
            404, "No page artifact matches this exact document version and extraction run."
        )
    return PageArtifact.model_validate(page.payload)
