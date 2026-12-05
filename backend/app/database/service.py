from pathlib import Path

from alembic.config import Config
from sqlalchemy.orm import Session

from alembic import command
from app.core.config import ROOT, settings
from app.core.contracts import PacketResult
from app.database.models import (
    AuditEvent,
    CaseRevision,
    Document,
    DocumentVersion,
    ExtractionRun,
    FindingRecord,
    ObservationRecord,
    PageRecord,
    ReferralCase,
    now,
)
from app.ingestion.parser import inspect_file
from app.ingestion.storage import store_bytes


def migrate(database_url: str | None = None):
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    config = Config(str(ROOT / "alembic.ini"))
    config.attributes["database_url"] = database_url or settings.database_url
    command.upgrade(config, "head")


def save_result(
    session: Session, result: PacketResult, paths: list[Path], root: Path | None = None
) -> bool:
    if session.get(ExtractionRun, result.run_id):
        return False
    if session.get(ReferralCase, result.case_id):
        raise ValueError("Use the revision-controlled reprocessing workflow for an existing case.")
    patient = next((f.value for f in result.fields if f.field == "patient_name"), None)
    service = next((f.value for f in result.fields if f.field == "requested_service"), None)
    case = ReferralCase(
        id=result.case_id,
        reference=f"IW-{result.case_id[:8].upper()}",
        status=result.status,
        patient_name=patient,
        service=service,
        current_run_id=result.run_id,
    )
    session.add(case)
    session.flush()
    session.add(CaseRevision(case_id=case.id, revision=1, reason="Synthetic packet imported"))
    imported_at = now()
    session.add(
        ExtractionRun(
            id=result.run_id,
            case_id=case.id,
            input_revision=1,
            configuration=result.configuration,
            config_hash=result.configuration_version,
            status="completed",
            result=result.model_dump(mode="json"),
            created_at=imported_at,
            completed_at=imported_at,
        )
    )
    session.flush()
    by_name = {path.name: path for path in paths}
    for doc in result.documents:
        data, _ = inspect_file(by_name[doc.name])
        suffix = {"application/pdf": ".pdf", "image/png": ".png", "image/jpeg": ".jpg"}[
            doc.media_type
        ]
        key = f"originals/{case.id}/{doc.version_id}{suffix}"
        store_bytes(data, key, doc.sha256, root)
        session.add(
            Document(id=doc.id, case_id=case.id, name=doc.name, active_version_id=doc.version_id)
        )
        session.flush()
        session.add(
            DocumentVersion(
                id=doc.version_id,
                document_id=doc.id,
                version=1,
                sha256=doc.sha256,
                storage_key=key,
                media_type=doc.media_type,
                byte_size=doc.byte_size,
                original_name=doc.name,
            )
        )
        session.flush()
        session.add_all(
            PageRecord(
                id=f"{result.run_id}:{page.id}",
                run_id=result.run_id,
                document_version_id=doc.version_id,
                page_number=page.page_number,
                payload=page.model_dump(mode="json"),
            )
            for page in doc.pages
        )
    session.add_all(
        ObservationRecord(
            id=o.id, run_id=result.run_id, field=o.field, payload=o.model_dump(mode="json")
        )
        for o in result.observations
    )
    session.add_all(
        FindingRecord(
            id=f.id, run_id=result.run_id, category=f.category, payload=f.model_dump(mode="json")
        )
        for f in result.findings
    )
    session.add(
        AuditEvent(
            case_id=case.id,
            action="packet.processed",
            detail={
                "run_id": result.run_id,
                "configuration": result.configuration_version,
                "document_count": len(result.documents),
                "revision": 1,
            },
        )
    )
    session.flush()
    return True
