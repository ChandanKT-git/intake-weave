import hashlib
import json
from copy import deepcopy
from datetime import timedelta

from sqlalchemy import or_, select, text, update
from sqlalchemy.orm import Session

from app.agent.graph import STAGES
from app.database.models import (
    AuditEvent,
    Document,
    ExtractionRun,
    Job,
    ReferralCase,
    RunDocument,
    TraceEvent,
    now,
    uid,
)
from app.intelligence.classifier import CLASSIFIER_VERSION
from app.intelligence.extractor import EXTRACTOR_VERSION
from app.intelligence.normalizer import NORMALIZER_VERSION
from app.intelligence.providers import assets
from app.reconciliation.engine import RECONCILIATION_VERSION
from app.retrieval.requirements import PARSER_VERSION
from app.retrieval.service import snapshot_policies

LEASE_SECONDS = 90
BASELINE_SNAPSHOT = {
    "version": "baseline-2",
    "graph": "administrative-graph-2",
    "graph_stages": list(STAGES),
    "ingest": "immutable-originals-2",
    "parser": "digital-1",
    "classifier": CLASSIFIER_VERSION,
    "extractor": EXTRACTOR_VERSION,
    "normalizer": NORMALIZER_VERSION,
    "validate_evidence": "exact-span-1",
    "reconcile": RECONCILIATION_VERSION,
    "retrieve": "bm25-plus-1",
    "validate_requirements": PARSER_VERSION,
    "summarize": "evidence-template-2",
    "await_review": "human-gate-1",
}


class ConfigurationRegistry(dict):
    def __contains__(self, name):
        # Existing API membership guards must reflect verification, not just known names.
        return super().__contains__(name) and (
            name != "improved" or assets.availability()["verified"]
        )


CONFIGURATIONS = ConfigurationRegistry(
    baseline=BASELINE_SNAPSHOT,
    improved={
        **BASELINE_SNAPSHOT,
        "version": "improved-1",
        "ocr": assets.ADAPTER_VERSION,
        "extractor": assets.ADAPTER_VERSION,
        "retrieve": "hybrid-rrf60-rerank20-uncalibrated-1",
        "summarize": "evidence-template-3",
        "adapter_version": assets.ADAPTER_VERSION,
        "expected_versions": assets.EXPECTED_VERSIONS,
        "snapshots": assets.SNAPSHOTS,
        "llm_name": assets.LLM_NAME,
        "llm_digest": assets.LLM_DIGEST,
        "ollama_version": assets.OLLAMA_VERSION,
        "ollama_archive_sha256": assets.OLLAMA_ARCHIVE_SHA,
    },
)


def configuration_hash(snapshot: dict) -> str:
    return hashlib.sha256(json.dumps(snapshot, sort_keys=True).encode()).hexdigest()


class LeaseLost(RuntimeError):
    pass


def enqueue(session: Session, case: ReferralCase, configuration: str = "baseline") -> Job:
    if configuration not in CONFIGURATIONS:
        raise ValueError(
            "Improved processing is unavailable until local models are provisioned and verified."
        )
    snapshot = deepcopy(CONFIGURATIONS[configuration])
    config_hash = configuration_hash(snapshot)
    run = ExtractionRun(
        id=uid(),
        case_id=case.id,
        input_revision=case.revision,
        configuration=configuration,
        config_hash=config_hash,
        status="queued",
    )
    session.add(run)
    session.flush()
    snapshot_policies(session, run.id)
    versions = session.scalars(
        select(Document.active_version_id).where(
            Document.case_id == case.id, Document.active.is_(True)
        )
    ).all()
    session.add_all(
        RunDocument(run_id=run.id, document_version_id=version) for version in versions if version
    )
    job = Job(
        case_id=case.id,
        run_id=run.id,
        input_revision=case.revision,
        idempotency_key=f"{case.id}:{case.revision}:{run.id}:{config_hash}",
    )
    session.add(job)
    case.current_run_id = run.id
    case.status = "Processing"
    case.updated_at = now()
    session.add(
        AuditEvent(
            case_id=case.id,
            action="processing.queued",
            detail={
                "run_id": run.id,
                "revision": case.revision,
                "configuration_name": configuration,
                "configuration": snapshot,
                "config_hash": config_hash,
            },
        )
    )
    session.flush()
    return job


def claim(factory, owner: str) -> Job | None:
    with factory() as session:
        session.execute(text("BEGIN IMMEDIATE"))
        expired = session.scalars(
            select(Job).where(
                Job.status == "running", Job.lease_until < now(), Job.attempt >= Job.max_attempts
            )
        ).all()
        for job in expired:
            session.execute(
                update(TraceEvent)
                .where(TraceEvent.run_id == job.run_id, TraceEvent.status == "running")
                .values(
                    status="interrupted", error="Worker lease expired; duration was not measured."
                )
            )
            job.status, job.error_category, job.error = (
                "failed",
                "worker",
                "The worker lease expired after the final permitted attempt. Reprocess the case to try again.",
            )
            case = session.get(ReferralCase, job.case_id)
            if case and case.current_run_id == job.run_id:
                case.status = "Failed"
            run = session.get(ExtractionRun, job.run_id)
            if run:
                run.status = "failed"
        job = session.scalar(
            select(Job)
            .where(
                or_(Job.status == "queued", (Job.status == "running") & (Job.lease_until < now())),
                Job.available_at <= now(),
                Job.attempt < Job.max_attempts,
            )
            .order_by(Job.created_at)
            .limit(1)
        )
        if not job:
            session.commit()
            return None
        case = session.get(ReferralCase, job.case_id)
        if not case or case.current_run_id != job.run_id or case.revision != job.input_revision:
            job.status = "superseded"
            run = session.get(ExtractionRun, job.run_id)
            if run:
                run.status = "superseded"
            session.execute(
                update(TraceEvent)
                .where(TraceEvent.run_id == job.run_id, TraceEvent.status == "running")
                .values(status="interrupted", error="Run superseded; duration was not measured.")
            )
            session.commit()
            return None
        if job.status == "running":
            session.execute(
                update(TraceEvent)
                .where(TraceEvent.run_id == job.run_id, TraceEvent.status == "running")
                .values(
                    status="interrupted",
                    error="Worker lease expired; retry resumes completed nodes.",
                )
            )
        job.status = "running"
        job.attempt += 1
        job.lease_owner = owner
        job.lease_until = now() + timedelta(seconds=LEASE_SECONDS)
        run = session.get(ExtractionRun, job.run_id)
        run.status = "running"
        session.commit()
        return job


def heartbeat(factory, job_id: str, owner: str):
    with factory() as session, session.begin():
        affected = session.execute(
            update(Job)
            .where(
                Job.id == job_id,
                Job.status == "running",
                Job.lease_owner == owner,
                Job.lease_until >= now(),
            )
            .values(lease_until=now() + timedelta(seconds=LEASE_SECONDS))
        ).rowcount
        if affected != 1:
            raise LeaseLost("The job lease is no longer owned by this worker.")


def require_lease(session: Session, job_id: str, owner: str) -> Job:
    job = session.scalar(
        select(Job).where(
            Job.id == job_id,
            Job.status == "running",
            Job.lease_owner == owner,
            Job.lease_until >= now(),
        )
    )
    if not job:
        raise LeaseLost("The job lease expired or was replaced.")
    return job


def fail(factory, job: Job, owner: str, category: str, message: str, retryable: bool):
    with factory() as session:
        session.execute(text("BEGIN IMMEDIATE"))
        current = require_lease(session, job.id, owner)
        current.error_category, current.error = category, message[:4000]
        retry = retryable and current.attempt < current.max_attempts
        current.status = "queued" if retry else "failed"
        current.available_at = now() + timedelta(seconds=2**current.attempt)
        current.lease_owner = None
        current.lease_until = None
        run = session.get(ExtractionRun, job.run_id)
        run.status = "queued" if retry else "failed"
        case = session.get(ReferralCase, job.case_id)
        if case.current_run_id == job.run_id and case.revision == job.input_revision:
            case.status = "Processing" if retry else "Failed"
            case.updated_at = now()
        session.add(
            AuditEvent(
                case_id=job.case_id,
                actor="Local worker",
                action="processing.retry_scheduled" if retry else "processing.failed",
                detail={
                    "run_id": job.run_id,
                    "attempt": current.attempt,
                    "category": category,
                    "error": current.error,
                },
            )
        )
        session.commit()
