import hashlib

from app.core.contracts import Evidence, PageArtifact


class EvidenceError(ValueError):
    pass


def validate_evidence(evidence: Evidence, raw_value: str, page: PageArtifact) -> None:
    if (
        evidence.document_version_id != page.document_version_id
        or evidence.page_id != page.id
        or evidence.page_number != page.page_number
    ):
        raise EvidenceError("The citation identifies a different document version or page.")
    digest = hashlib.sha256(page.text.encode()).hexdigest()
    if digest != page.text_sha256 or evidence.source_text_sha256 != digest:
        raise EvidenceError("The source text hash does not match the immutable page artifact.")
    if not 0 <= evidence.start < evidence.end <= len(page.text):
        raise EvidenceError("Evidence offsets are outside the source page.")
    span = page.text[evidence.start : evidence.end]
    if evidence.quote != span:
        raise EvidenceError("The evidence quote does not exactly match the referenced source span.")
    if not raw_value.strip() or raw_value not in span:
        raise EvidenceError("The raw extracted value is not present in the referenced source span.")
    allowed_boxes = [
        line.box
        for line in page.lines
        if line.box and line.start >= evidence.start and line.end <= evidence.end
    ]
    if any(box not in allowed_boxes for box in evidence.boxes):
        raise EvidenceError("Evidence geometry is not grounded in the referenced source lines.")
    if not evidence.verified:
        raise EvidenceError("The candidate has not been verified.")
