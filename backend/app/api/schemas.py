from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.core.contracts import PacketResult, PolicyEvaluation

CaseStatus = Literal["New", "Processing", "Needs review", "Ready", "Failed", "Escalated"]


class ApiModel(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="forbid")


class CategoryCount(ApiModel):
    category: str
    count: int


class QueueStats(ApiModel):
    total: int
    needs_review: int
    processing: int
    ready: int
    failed: int
    escalated: int
    mean_processing_ms: float | None
    common_findings: list[CategoryCount]


class CaseSummary(ApiModel):
    id: str
    reference: str
    revision: int
    status: CaseStatus
    patient_name: str | None
    service: str | None
    current_run_id: str | None
    created_at: datetime
    updated_at: datetime
    document_count: int
    open_finding_count: int
    processing_stage: str | None
    configuration: str | None


class CaseList(ApiModel):
    items: list[CaseSummary]
    total: int
    page: int
    page_size: int
    stats: QueueStats
    services: list[str]


class RevisionRequest(ApiModel):
    expected_revision: int = Field(ge=1)


class CorrectionRequest(RevisionRequest):
    field: str = Field(min_length=1, max_length=100)
    value: str = Field(min_length=1, max_length=1000)
    observation_id: str | None = None
    rationale: str = Field(min_length=10, max_length=2000)


class CorrectionView(ApiModel):
    id: str
    run_id: str
    field: str
    value: str
    normalized_value: str | None
    observation_id: str | None
    verified: bool
    rationale: str
    actor: str
    created_at: datetime
    revision: int


class FindingReviewRequest(RevisionRequest):
    finding_id: str
    disposition: Literal["valid", "invalid", "escalated"]
    rationale: str = Field(min_length=10, max_length=2000)


class ReviewView(ApiModel):
    id: str
    run_id: str
    finding_id: str
    disposition: str
    rationale: str
    created_at: datetime
    revision: int


class NoteRequest(RevisionRequest):
    text: str = Field(min_length=1, max_length=4000)


class NoteView(ApiModel):
    id: str
    text: str
    actor: str
    created_at: datetime


class AuditView(ApiModel):
    id: str
    actor: str
    action: str
    detail: dict
    created_at: datetime


class ApprovalView(ApiModel):
    id: str
    revision: int
    run_id: str
    actor: str
    rationale: str
    created_at: datetime


class ApprovalRequest(RevisionRequest):
    rationale: str = Field(min_length=10, max_length=2000)


class ReprocessRequest(RevisionRequest):
    configuration: Literal["baseline", "improved"] = "baseline"


class Readiness(ApiModel):
    can_approve: bool
    blockers: list[str]
    resolved_finding_ids: list[str]
    dismissed_finding_ids: list[str]
    verified_field_count: int
    policy_validation: str
    policy: PolicyEvaluation | None = None


class JobView(ApiModel):
    id: str
    run_id: str
    status: str
    attempt: int
    max_attempts: int
    stage: str
    error: str | None
    error_category: str | None


class DocumentView(ApiModel):
    id: str
    version_id: str
    name: str
    media_type: str
    byte_size: int
    sha256: str
    version: int


class CaseDetail(ApiModel):
    case: CaseSummary
    result: PacketResult | None
    documents: list[DocumentView]
    corrections: list[CorrectionView]
    reviews: list[ReviewView]
    notes: list[NoteView]
    audit: list[AuditView]
    approvals: list[ApprovalView]
    readiness: Readiness
    job: JobView | None
    historical: bool = False
    evaluation_id: str | None = None


class CreateCaseResponse(ApiModel):
    id: str
    reference: str
    revision: int
    status: CaseStatus


class HealthResponse(ApiModel):
    status: str
    synthetic_only: bool = True
    configurations: dict[str, str]
