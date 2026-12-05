from datetime import UTC, date, datetime
from uuid import uuid4

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    String,
    Text,
    UniqueConstraint,
    event,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def now() -> datetime:
    return datetime.now(UTC)


def uid() -> str:
    return str(uuid4())


class Base(DeclarativeBase):
    pass


class ReferralCase(Base):
    __tablename__ = "cases"
    id: Mapped[str] = mapped_column(String, primary_key=True, default=uid)
    reference: Mapped[str] = mapped_column(String, unique=True)
    revision: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String, default="New", index=True)
    patient_name: Mapped[str | None] = mapped_column(String, nullable=True)
    service: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    current_run_id: Mapped[str | None] = mapped_column(String, nullable=True)
    synthetic: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class CaseRevision(Base):
    __tablename__ = "case_revisions"
    __table_args__ = (UniqueConstraint("case_id", "revision"),)
    id: Mapped[str] = mapped_column(String, primary_key=True, default=uid)
    case_id: Mapped[str] = mapped_column(ForeignKey("cases.id"), index=True)
    revision: Mapped[int] = mapped_column(Integer)
    reason: Mapped[str] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Document(Base):
    __tablename__ = "documents"
    id: Mapped[str] = mapped_column(String, primary_key=True)
    case_id: Mapped[str] = mapped_column(ForeignKey("cases.id"), index=True)
    name: Mapped[str] = mapped_column(String)
    active_version_id: Mapped[str | None] = mapped_column(String, nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class DocumentVersion(Base):
    __tablename__ = "document_versions"
    __table_args__ = (UniqueConstraint("document_id", "version"),)
    id: Mapped[str] = mapped_column(String, primary_key=True)
    document_id: Mapped[str] = mapped_column(ForeignKey("documents.id"), index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    sha256: Mapped[str] = mapped_column(String)
    storage_key: Mapped[str] = mapped_column(String)
    media_type: Mapped[str] = mapped_column(String)
    byte_size: Mapped[int] = mapped_column(Integer)
    original_name: Mapped[str] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class ExtractionRun(Base):
    __tablename__ = "extraction_runs"
    id: Mapped[str] = mapped_column(String, primary_key=True)
    case_id: Mapped[str] = mapped_column(ForeignKey("cases.id"), index=True)
    input_revision: Mapped[int] = mapped_column(Integer)
    configuration: Mapped[str] = mapped_column(String)
    config_hash: Mapped[str] = mapped_column(String)
    status: Mapped[str] = mapped_column(String)
    result: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PageRecord(Base):
    __tablename__ = "page_artifacts"
    __table_args__ = (UniqueConstraint("run_id", "document_version_id", "page_number"),)
    id: Mapped[str] = mapped_column(String, primary_key=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("extraction_runs.id"), index=True)
    document_version_id: Mapped[str] = mapped_column(ForeignKey("document_versions.id"))
    page_number: Mapped[int] = mapped_column(Integer)
    payload: Mapped[dict] = mapped_column(JSON)


class ObservationRecord(Base):
    __tablename__ = "observations"
    id: Mapped[str] = mapped_column(String, primary_key=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("extraction_runs.id"), index=True)
    field: Mapped[str] = mapped_column(String)
    payload: Mapped[dict] = mapped_column(JSON)


class FindingRecord(Base):
    __tablename__ = "findings"
    id: Mapped[str] = mapped_column(String, primary_key=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("extraction_runs.id"), index=True)
    category: Mapped[str] = mapped_column(String, index=True)
    payload: Mapped[dict] = mapped_column(JSON)


class AuditEvent(Base):
    __tablename__ = "audit_events"
    id: Mapped[str] = mapped_column(String, primary_key=True, default=uid)
    case_id: Mapped[str | None] = mapped_column(ForeignKey("cases.id"), nullable=True, index=True)
    actor: Mapped[str] = mapped_column(String, default="Local operator (not authenticated)")
    action: Mapped[str] = mapped_column(String)
    detail: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class TraceEvent(Base):
    __tablename__ = "trace_events"
    __table_args__ = (UniqueConstraint("run_id", "node", "attempt"),)
    id: Mapped[str] = mapped_column(String, primary_key=True, default=uid)
    run_id: Mapped[str] = mapped_column(ForeignKey("extraction_runs.id"), index=True)
    node: Mapped[str] = mapped_column(String)
    attempt: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    version: Mapped[str] = mapped_column(String)
    inputs: Mapped[dict] = mapped_column(JSON)
    outputs: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Job(Base):
    __tablename__ = "jobs"
    id: Mapped[str] = mapped_column(String, primary_key=True, default=uid)
    case_id: Mapped[str] = mapped_column(ForeignKey("cases.id"), index=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("extraction_runs.id"), unique=True)
    input_revision: Mapped[int] = mapped_column(Integer)
    idempotency_key: Mapped[str] = mapped_column(String, unique=True)
    status: Mapped[str] = mapped_column(String, default="queued", index=True)
    stage: Mapped[str] = mapped_column(String, default="queued")
    attempt: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3)
    lease_owner: Mapped[str | None] = mapped_column(String, nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_category: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class NodeArtifact(Base):
    __tablename__ = "node_artifacts"
    __table_args__ = (UniqueConstraint("run_id", "node", "config_hash", "input_revision"),)
    id: Mapped[str] = mapped_column(String, primary_key=True, default=uid)
    run_id: Mapped[str] = mapped_column(ForeignKey("extraction_runs.id"), index=True)
    node: Mapped[str] = mapped_column(String)
    config_hash: Mapped[str] = mapped_column(String)
    input_revision: Mapped[int] = mapped_column(Integer)
    payload: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class RunDocument(Base):
    __tablename__ = "run_documents"
    __table_args__ = (UniqueConstraint("run_id", "document_version_id"),)
    id: Mapped[str] = mapped_column(String, primary_key=True, default=uid)
    run_id: Mapped[str] = mapped_column(ForeignKey("extraction_runs.id"), index=True)
    document_version_id: Mapped[str] = mapped_column(ForeignKey("document_versions.id"))


class Correction(Base):
    __tablename__ = "corrections"
    id: Mapped[str] = mapped_column(String, primary_key=True, default=uid)
    case_id: Mapped[str] = mapped_column(ForeignKey("cases.id"), index=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("extraction_runs.id"))
    revision: Mapped[int] = mapped_column(Integer)
    field: Mapped[str] = mapped_column(String)
    value: Mapped[str] = mapped_column(Text)
    normalized_value: Mapped[str | None] = mapped_column(Text, nullable=True)
    observation_id: Mapped[str | None] = mapped_column(ForeignKey("observations.id"), nullable=True)
    verified: Mapped[bool] = mapped_column(Boolean)
    rationale: Mapped[str] = mapped_column(Text)
    actor: Mapped[str] = mapped_column(String, default="Local operator (not authenticated)")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class ReviewAction(Base):
    __tablename__ = "review_actions"
    id: Mapped[str] = mapped_column(String, primary_key=True, default=uid)
    case_id: Mapped[str] = mapped_column(ForeignKey("cases.id"), index=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("extraction_runs.id"))
    revision: Mapped[int] = mapped_column(Integer)
    finding_id: Mapped[str] = mapped_column(ForeignKey("findings.id"))
    disposition: Mapped[str] = mapped_column(String)
    rationale: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class ReviewNote(Base):
    __tablename__ = "review_notes"
    id: Mapped[str] = mapped_column(String, primary_key=True, default=uid)
    case_id: Mapped[str] = mapped_column(ForeignKey("cases.id"), index=True)
    text: Mapped[str] = mapped_column(Text)
    actor: Mapped[str] = mapped_column(String, default="Local operator (not authenticated)")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Approval(Base):
    __tablename__ = "approvals"
    __table_args__ = (UniqueConstraint("case_id", "revision"),)
    id: Mapped[str] = mapped_column(String, primary_key=True, default=uid)
    case_id: Mapped[str] = mapped_column(ForeignKey("cases.id"), index=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("extraction_runs.id"))
    revision: Mapped[int] = mapped_column(Integer)
    actor: Mapped[str] = mapped_column(String, default="Local operator (not authenticated)")
    rationale: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


def _immutable(mapper, connection, target):
    raise ValueError(f"{type(target).__name__} is append-only")


for model in (
    CaseRevision,
    DocumentVersion,
    PageRecord,
    ObservationRecord,
    FindingRecord,
    AuditEvent,
    NodeArtifact,
    RunDocument,
    Correction,
    ReviewAction,
    ReviewNote,
    Approval,
):
    event.listen(model, "before_update", _immutable)
    event.listen(model, "before_delete", _immutable)


class PolicyDocument(Base):
    __tablename__ = "policy_documents"
    __table_args__ = (
        ForeignKeyConstraint(
            ["active_version_id", "id"],
            ["policy_versions.id", "policy_versions.document_id"],
            name="fk_policy_active_version",
        ),
    )
    id: Mapped[str] = mapped_column(String, primary_key=True, default=uid)
    policy_key: Mapped[str] = mapped_column(String, unique=True)
    active_version_id: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class PolicyVersion(Base):
    __tablename__ = "policy_versions"
    __table_args__ = (
        UniqueConstraint("document_id", "version"),
        UniqueConstraint("id", "document_id"),
        CheckConstraint("version > 0"),
    )
    id: Mapped[str] = mapped_column(String, primary_key=True, default=uid)
    document_id: Mapped[str] = mapped_column(ForeignKey("policy_documents.id"), index=True)
    version: Mapped[int] = mapped_column(Integer)
    declared_version: Mapped[str] = mapped_column(String)
    service: Mapped[str] = mapped_column(String, index=True)
    payer: Mapped[str] = mapped_column(String, index=True)
    effective_from: Mapped[date] = mapped_column(Date)
    original_name: Mapped[str] = mapped_column(String)
    sha256: Mapped[str] = mapped_column(String)
    storage_key: Mapped[str] = mapped_column(String, unique=True)
    media_type: Mapped[str] = mapped_column(String)
    byte_size: Mapped[int] = mapped_column(Integer)
    source_text: Mapped[str] = mapped_column(Text)
    text_sha256: Mapped[str] = mapped_column(String)
    provenance: Mapped[list] = mapped_column(JSON)
    parser_version: Mapped[str] = mapped_column(String)
    index_status: Mapped[str] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class PolicyChunk(Base):
    __tablename__ = "policy_chunks"
    __table_args__ = (
        UniqueConstraint("id", "policy_version_id"),
        UniqueConstraint("policy_version_id", "source_start"),
        CheckConstraint("source_start >= 0 AND source_end > source_start"),
    )
    id: Mapped[str] = mapped_column(String, primary_key=True, default=uid)
    policy_version_id: Mapped[str] = mapped_column(ForeignKey("policy_versions.id"), index=True)
    quote: Mapped[str] = mapped_column(Text)
    source_start: Mapped[int] = mapped_column(Integer)
    source_end: Mapped[int] = mapped_column(Integer)
    source_text_sha256: Mapped[str] = mapped_column(String)
    page_number: Mapped[int] = mapped_column(Integer)


class Requirement(Base):
    __tablename__ = "policy_requirements"
    __table_args__ = (
        ForeignKeyConstraint(
            ["chunk_id", "policy_version_id"],
            ["policy_chunks.id", "policy_chunks.policy_version_id"],
        ),
        CheckConstraint("kind IN ('document', 'field', 'unsupported')"),
        CheckConstraint("source_start >= 0 AND source_end > source_start"),
    )
    id: Mapped[str] = mapped_column(String, primary_key=True, default=uid)
    policy_version_id: Mapped[str] = mapped_column(ForeignKey("policy_versions.id"), index=True)
    chunk_id: Mapped[str] = mapped_column(String)
    kind: Mapped[str] = mapped_column(String)
    target: Mapped[str] = mapped_column(String)
    quote: Mapped[str] = mapped_column(Text)
    source_start: Mapped[int] = mapped_column(Integer)
    source_end: Mapped[int] = mapped_column(Integer)
    explanation: Mapped[str] = mapped_column(Text)


class RunPolicySnapshot(Base):
    # A seal also freezes an empty policy set; retries must never discover later uploads.
    __tablename__ = "run_policy_snapshots"
    run_id: Mapped[str] = mapped_column(ForeignKey("extraction_runs.id"), primary_key=True)
    version_count: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class RunPolicy(Base):
    __tablename__ = "run_policies"
    __table_args__ = (
        UniqueConstraint("run_id", "policy_version_id"),
        UniqueConstraint("run_id", "policy_document_id"),
        ForeignKeyConstraint(
            ["policy_version_id", "policy_document_id"],
            ["policy_versions.id", "policy_versions.document_id"],
        ),
    )
    id: Mapped[str] = mapped_column(String, primary_key=True, default=uid)
    run_id: Mapped[str] = mapped_column(ForeignKey("extraction_runs.id"), index=True)
    policy_document_id: Mapped[str] = mapped_column(ForeignKey("policy_documents.id"))
    policy_version_id: Mapped[str] = mapped_column(ForeignKey("policy_versions.id"))


for model in (PolicyVersion, PolicyChunk, Requirement, RunPolicy, RunPolicySnapshot):
    event.listen(model, "before_update", _immutable)
    event.listen(model, "before_delete", _immutable)


@event.listens_for(PolicyDocument, "before_update")
def _policy_identity_immutable(mapper, connection, target):
    from sqlalchemy import inspect

    if any(
        inspect(target).attrs[key].history.has_changes()
        for key in ("id", "policy_key", "created_at")
    ):
        _immutable(mapper, connection, target)


event.listen(PolicyDocument, "before_delete", _immutable)


class EvaluationRun(Base):
    __tablename__ = "evaluation_runs"
    id: Mapped[str] = mapped_column(String, primary_key=True, default=uid)
    dataset: Mapped[str] = mapped_column(String)
    dataset_hash: Mapped[str] = mapped_column(String)
    split: Mapped[str] = mapped_column(String)
    configurations: Mapped[list] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String, default="queued")
    total: Mapped[int] = mapped_column(Integer)
    report: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class EvaluationCase(Base):
    __tablename__ = "evaluation_cases"
    __table_args__ = (UniqueConstraint("evaluation_id", "case_key", "configuration"),)
    id: Mapped[str] = mapped_column(String, primary_key=True, default=uid)
    evaluation_id: Mapped[str] = mapped_column(ForeignKey("evaluation_runs.id"), index=True)
    case_key: Mapped[str] = mapped_column(String)
    configuration: Mapped[str] = mapped_column(String)
    case_id: Mapped[str] = mapped_column(ForeignKey("cases.id"), unique=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("extraction_runs.id"), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class EvaluationResult(Base):
    __tablename__ = "evaluation_results"
    id: Mapped[str] = mapped_column(ForeignKey("evaluation_cases.id"), primary_key=True)
    evaluation_id: Mapped[str] = mapped_column(ForeignKey("evaluation_runs.id"), index=True)
    report: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


for model in (EvaluationCase, EvaluationResult):
    event.listen(model, "before_update", _immutable)
    event.listen(model, "before_delete", _immutable)
