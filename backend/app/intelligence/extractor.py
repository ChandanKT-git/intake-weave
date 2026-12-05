import re
from uuid import NAMESPACE_URL, uuid5

from app.core.contracts import (
    DocumentKind,
    Evidence,
    FieldObservation,
    PageArtifact,
    RejectedCandidate,
)
from app.intelligence.evidence import EvidenceError, validate_evidence
from app.intelligence.normalizer import NORMALIZER_VERSION, normalize

EXTRACTOR_VERSION = "label-fields-1"
LABELS = {
    "patient_name": ("Patient name", "Patient", "Name"),
    "date_of_birth": ("Date of birth", "DOB", "Birth date"),
    "member_id": ("Member ID", "Subscriber ID", "Policy member ID"),
    "payer": ("Payer", "Health plan", "Insurer"),
    "requested_service": ("Requested service", "Service", "Referral for"),
    "referring_provider": ("Referring provider", "Provider", "Ordering provider"),
    "diagnosis_code": ("Diagnosis code", "ICD-10", "Diagnosis"),
    "procedure_code": ("Procedure code", "CPT", "Procedure"),
    "order_date": ("Order date", "Date ordered"),
    "signature": ("Signature", "Signed by"),
    "clinical_indication": ("Clinical indication", "Reason for referral"),
}
PATTERNS = {
    field: re.compile(
        r"^\s*(?:" + "|".join(re.escape(a) for a in aliases) + r")\s*:\s*(\S.*?)\s*$", re.I
    )
    for field, aliases in LABELS.items()
}
EXPECTED_FIELDS = {
    DocumentKind.REFERRAL: {
        "patient_name",
        "date_of_birth",
        "member_id",
        "payer",
        "requested_service",
        "referring_provider",
    },
    DocumentKind.NOTE: {"patient_name", "date_of_birth", "diagnosis_code", "clinical_indication"},
    DocumentKind.INSURANCE: {"patient_name", "date_of_birth", "member_id", "payer"},
    DocumentKind.ORDER: {
        "patient_name",
        "date_of_birth",
        "requested_service",
        "procedure_code",
        "order_date",
        "signature",
    },
    DocumentKind.LAB: {"patient_name", "date_of_birth"},
}


def extract(
    page: PageArtifact, document_name: str, run_id: str
) -> tuple[list[FieldObservation], list[RejectedCandidate]]:
    observations, rejected = [], []
    if page.kind == DocumentKind.UNKNOWN:
        return observations, rejected
    for line in page.lines:
        for field, pattern in PATTERNS.items():
            match = pattern.fullmatch(line.text)
            if not match:
                continue
            raw = match.group(1)
            identifier = str(uuid5(NAMESPACE_URL, f"{run_id}:{page.id}:{field}:{line.start}"))
            evidence = Evidence(
                id=f"e-{identifier}",
                document_version_id=page.document_version_id,
                document_name=document_name,
                page_id=page.id,
                page_number=page.page_number,
                quote=line.text,
                start=line.start,
                end=line.end,
                boxes=[line.box] if line.box else [],
                source_text_sha256=page.text_sha256,
                verified=True,
            )
            try:
                validate_evidence(evidence, raw, page)
            except EvidenceError as exc:
                rejected.append(
                    RejectedCandidate(
                        field=field,
                        raw_value=raw,
                        document_version_id=page.document_version_id,
                        page_number=page.page_number,
                        reason=str(exc),
                    )
                )
                continue
            normalized = normalize(field, raw)
            observations.append(
                FieldObservation(
                    id=identifier,
                    run_id=run_id,
                    field=field,
                    raw_value=raw,
                    normalized_value=normalized.value,
                    normalization_status=normalized.status,
                    normalization_reason=normalized.reason,
                    method=f"{page.method}:label-rule",
                    rule_version=f"{EXTRACTOR_VERSION}/{NORMALIZER_VERSION}",
                    evidence=evidence,
                )
            )
    return observations, rejected
