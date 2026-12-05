from collections import defaultdict
from uuid import NAMESPACE_URL, uuid5

from app.core.contracts import (
    DocumentKind,
    DocumentResult,
    FieldObservation,
    Finding,
    ReconciledField,
)
from app.intelligence.extractor import EXPECTED_FIELDS, LABELS

RECONCILIATION_VERSION = "coverage-aware-1"
REQUIRED_DOCUMENTS = {
    DocumentKind.REFERRAL,
    DocumentKind.NOTE,
    DocumentKind.INSURANCE,
    DocumentKind.ORDER,
}
CRITICAL_FIELDS = {
    "patient_name",
    "date_of_birth",
    "member_id",
    "payer",
    "requested_service",
    "referring_provider",
}
COMPARABLE_FIELDS = CRITICAL_FIELDS | {"diagnosis_code", "procedure_code", "order_date"}


def reconcile(
    documents: list[DocumentResult], observations: list[FieldObservation], run_id: str
) -> tuple[list[ReconciledField], list[Finding]]:
    findings: list[Finding] = []
    fields: list[ReconciledField] = []
    pages = [page for doc in documents for page in doc.pages]
    complete = all(
        page.quality == "readable" and page.kind != DocumentKind.UNKNOWN for page in pages
    )
    kinds = {page.kind for page in pages}
    by_field: dict[str, list[FieldObservation]] = defaultdict(list)
    for observation in observations:
        by_field[observation.field].append(observation)

    def add(key: str, **values):
        findings.append(
            Finding(
                id=str(uuid5(NAMESPACE_URL, f"{run_id}:finding:{key}")),
                severity="blocker",
                **values,
            )
        )

    for page in pages:
        if page.quality != "readable":
            add(
                f"quality:{page.id}",
                category="quality",
                title=f"Page {page.page_number} needs readable evidence",
                explanation=page.issue or "Page coverage is incomplete.",
                document_version_ids=[page.document_version_id],
            )
        if page.kind == DocumentKind.UNKNOWN:
            add(
                f"class:{page.id}",
                category="unverified",
                title="Document type needs review",
                explanation=page.classification_reason,
                document_version_ids=[page.document_version_id],
            )
    for kind in sorted(REQUIRED_DOCUMENTS - kinds):
        label = kind.replace("_", " ")
        add(
            f"document:{kind}",
            category="missing" if complete else "unverified",
            title=f"Missing {label}" if complete else f"Cannot verify {label}",
            explanation=f"No {label} was identified in the readable packet."
            if complete
            else f"Unreadable or unknown pages prevent confirming whether a {label} is present.",
        )

    for field in LABELS:
        items = by_field[field]
        ids = [item.id for item in items]
        valid = [
            item
            for item in items
            if item.normalization_status == "valid" and item.evidence.verified
        ]
        values = {item.normalized_value for item in valid}
        uncertain = len(valid) != len(items)
        if not items:
            state = "missing" if complete else "unverified"
            value = None
            reason = (
                "No source value found in a fully readable, classified packet."
                if complete
                else "Incomplete page coverage prevents verifying this field."
            )
        elif len(values) > 1 and field in COMPARABLE_FIELDS:
            state, value = "mismatch", None
            reason = "Source documents contain different normalized values. Choose supported evidence; do not merge or guess."
        elif uncertain or len(values) > 1:
            state, value = "ambiguous", None
            reason = "At least one source value needs interpretation or independent review."
        elif not complete:
            state, value = "unverified", next(iter(values))
            reason = "A value is supported here, but unreadable or unknown pages prevent complete cross-document verification."
        elif (
            len({(item.evidence.document_version_id, item.evidence.page_number) for item in valid})
            > 1
        ):
            state, value = "matching", next(iter(values))
            reason = "Normalized values agree across the cited source pages."
        else:
            state, value = "not_comparable", next(iter(values))
            reason = "One supported source; there is no independent value to compare."
        fields.append(
            ReconciledField(
                field=field, value=value, state=state, observation_ids=ids, reason=reason
            )
        )
        if state in {"mismatch", "ambiguous"} or (
            state in {"missing", "unverified"} and field in CRITICAL_FIELDS
        ):
            category = {
                "mismatch": "conflict",
                "ambiguous": "ambiguous",
                "missing": "missing",
                "unverified": "unverified",
            }[state]
            add(
                f"field:{field}",
                category=category,
                field=field,
                title=f"{LABELS[field][0]}: {state.replace('_', ' ')}",
                explanation=reason,
                observation_ids=ids,
                document_version_ids=sorted({i.evidence.document_version_id for i in items}),
            )

    for document in documents:
        for kind in sorted({page.kind for page in document.pages} - {DocumentKind.UNKNOWN}):
            relevant = [page for page in document.pages if page.kind == kind]
            readable = all(page.quality == "readable" for page in relevant)
            page_ids = {page.id for page in relevant}
            present = {
                o.field
                for o in observations
                if o.evidence.page_id in page_ids and o.normalization_status == "valid"
            }
            for missing in sorted(EXPECTED_FIELDS.get(kind, set()) - present):
                add(
                    f"coverage:{document.version_id}:{kind}:{missing}",
                    category="missing" if readable else "unverified",
                    field=missing,
                    title=f"{LABELS[missing][0]} not verified in {kind.replace('_', ' ')}",
                    explanation="This document type requires a usable source value. A value from another document does not fill this source's gap.",
                    document_version_ids=[document.version_id],
                )
    return fields, findings
