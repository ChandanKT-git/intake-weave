from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class DocumentKind(StrEnum):
    REFERRAL = "referral_form"
    NOTE = "clinical_note"
    INSURANCE = "insurance_card"
    ORDER = "service_order"
    LAB = "lab_report"
    UNKNOWN = "unknown"


class FrozenModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Box(FrozenModel):
    x0: float = Field(ge=0, le=1)
    y0: float = Field(ge=0, le=1)
    x1: float = Field(ge=0, le=1)
    y1: float = Field(ge=0, le=1)

    @model_validator(mode="after")
    def valid_extent(self):
        if self.x0 >= self.x1 or self.y0 >= self.y1:
            raise ValueError("Box must have a positive extent")
        return self


class TextLine(FrozenModel):
    text: str
    start: int = Field(ge=0)
    end: int = Field(ge=0)
    box: Box | None = None


class PageArtifact(FrozenModel):
    id: str
    document_version_id: str
    page_number: int = Field(ge=1)
    width: float = Field(gt=0)
    height: float = Field(gt=0)
    rotation: Literal[0, 90, 180, 270] = 0
    coordinate_system: str = "normalized_unrotated_cropbox"
    text: str
    text_sha256: str
    lines: list[TextLine]
    method: Literal["digital", "ocr", "unavailable"]
    quality: Literal["readable", "partial", "unreadable"]
    issue: str | None = None
    kind: DocumentKind = DocumentKind.UNKNOWN
    classification_reason: str = "Not classified"


class Evidence(FrozenModel):
    id: str
    document_version_id: str
    document_name: str
    page_id: str
    page_number: int = Field(ge=1)
    quote: str = Field(min_length=1)
    start: int = Field(ge=0)
    end: int = Field(gt=0)
    boxes: list[Box] = []
    source_text_sha256: str
    verified: bool


class FieldObservation(FrozenModel):
    id: str
    run_id: str
    field: str
    raw_value: str
    normalized_value: str | None
    normalization_status: Literal["valid", "ambiguous", "invalid"]
    normalization_reason: str | None = None
    method: str
    rule_version: str
    confidence: float | None = Field(default=None, ge=0, le=1)
    confidence_meaning: str = "Not scored; deterministic rule output"
    evidence: Evidence


class RejectedCandidate(FrozenModel):
    field: str
    raw_value: str
    document_version_id: str
    page_number: int
    reason: str


class DocumentResult(FrozenModel):
    id: str
    version_id: str
    name: str
    sha256: str
    media_type: Literal["application/pdf", "image/png", "image/jpeg"]
    byte_size: int
    pages: list[PageArtifact]
    duplicate_names: list[str] = []


ComparisonState = Literal[
    "matching", "mismatch", "missing", "ambiguous", "not_comparable", "unverified"
]


class ReconciledField(FrozenModel):
    field: str
    value: str | None
    state: ComparisonState
    observation_ids: list[str]
    reason: str


class Finding(FrozenModel):
    id: str
    category: Literal["conflict", "missing", "ambiguous", "unverified", "quality", "policy"]
    field: str | None = None
    title: str
    explanation: str
    severity: Literal["blocker", "information"]
    observation_ids: list[str] = []
    document_version_ids: list[str] = []
    requirement_id: str | None = None


class RequirementCheck(FrozenModel):
    id: str
    policy_version_id: str
    kind: Literal["document", "field", "unsupported"]
    target: str
    state: Literal["satisfied", "missing", "unverified", "unsupported"]
    quote: str
    source_start: int
    source_end: int
    explanation: str
    observation_ids: list[str] = []


class RetrievedPassage(FrozenModel):
    chunk_id: str
    policy_version_id: str
    score: float
    quote: str
    rank: int


class PolicyEvaluation(FrozenModel):
    status: Literal["completed", "unverified"]
    policy_versions: list[str]
    requirements: list[RequirementCheck]
    retrieval: list[RetrievedPassage]
    findings: list[Finding]


class PacketResult(FrozenModel):
    schema_version: str = "1.0"
    case_id: str
    run_id: str
    configuration: str = "baseline"
    configuration_version: str = "baseline-1"
    status: Literal["Needs review", "Failed"] = "Needs review"
    synthetic: bool = True
    documents: list[DocumentResult]
    observations: list[FieldObservation]
    rejected_candidates: list[RejectedCandidate]
    fields: list[ReconciledField]
    findings: list[Finding]
    summary: str
    policy_validation: str = "not_run"
    policy: PolicyEvaluation | None = None
    ready: Literal[False] = False
