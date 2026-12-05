from fastapi import APIRouter, HTTPException
from sqlalchemy import select

from app.api.cases import DbSession, build_detail
from app.api.schemas import (
    ApprovalRequest,
    CaseDetail,
    CorrectionRequest,
    FindingReviewRequest,
    NoteRequest,
)
from app.database.models import Approval, Correction, ReviewAction, ReviewNote, now
from app.intelligence.extractor import LABELS
from app.intelligence.normalizer import normalize
from app.review.service import (
    advance_revision,
    audit,
    current_corrections,
    current_result,
    locked_case,
    readiness,
)

router = APIRouter(prefix="/cases", tags=["Human review"])


@router.post("/{case_id}/corrections", response_model=CaseDetail)
def save_correction(case_id: str, request: CorrectionRequest, session: DbSession):
    case = locked_case(session, case_id, request.expected_revision)
    result = current_result(session, case)
    if request.field not in LABELS:
        raise HTTPException(422, "Choose a supported field.")
    observation = next((o for o in result.observations if o.id == request.observation_id), None)
    if request.observation_id and (not observation or observation.field != request.field):
        raise HTTPException(
            422, "The selected evidence must belong to this field and the current extraction run."
        )
    normalized = normalize(request.field, request.value)
    verified = bool(
        observation
        and observation.raw_value == request.value
        and observation.evidence.verified
        and normalized.status == "valid"
    )
    previous = current_corrections(session, case).get(request.field)
    advance_revision(session, case, "Reviewer correction saved; prior approval invalidated")
    correction = Correction(
        case_id=case.id,
        run_id=result.run_id,
        revision=case.revision,
        field=request.field,
        value=request.value,
        normalized_value=normalized.value,
        observation_id=request.observation_id,
        verified=verified,
        rationale=request.rationale,
    )
    session.add(correction)
    audit(
        session,
        case,
        "field.corrected",
        {
            "field": request.field,
            "old_value": previous.value
            if previous
            else next((f.value for f in result.fields if f.field == request.field), None),
            "new_value": request.value,
            "observation_id": request.observation_id,
            "source_verified": verified,
            "rationale": request.rationale,
        },
    )
    session.commit()
    return build_detail(session, case)


@router.post("/{case_id}/reviews", response_model=CaseDetail)
def review_finding(case_id: str, request: FindingReviewRequest, session: DbSession):
    case = locked_case(session, case_id, request.expected_revision)
    result = current_result(session, case)
    finding = next((f for f in result.findings if f.id == request.finding_id), None)
    if not finding:
        raise HTTPException(422, "This finding is not part of the current extraction run.")
    if request.disposition == "invalid" and finding.category not in {"conflict", "ambiguous"}:
        raise HTTPException(
            422,
            "Missing or unverified evidence cannot be dismissed. Attach readable evidence and reprocess.",
        )
    advance_revision(session, case, "Finding review saved; prior approval invalidated")
    session.add(
        ReviewAction(
            case_id=case.id,
            run_id=result.run_id,
            revision=case.revision,
            finding_id=finding.id,
            disposition=request.disposition,
            rationale=request.rationale,
        )
    )
    if request.disposition == "escalated":
        case.status = "Escalated"
    previous = session.scalar(
        select(ReviewAction)
        .where(
            ReviewAction.case_id == case.id,
            ReviewAction.finding_id == finding.id,
            ReviewAction.revision < case.revision,
        )
        .order_by(ReviewAction.revision.desc())
        .limit(1)
    )
    audit(
        session,
        case,
        "finding.reviewed",
        {
            "finding_id": finding.id,
            "previous_disposition": previous.disposition if previous else None,
            "disposition": request.disposition,
            "rationale": request.rationale,
            "resolution": "Not implied by disposition",
        },
    )
    session.commit()
    return build_detail(session, case)


@router.post("/{case_id}/notes", response_model=CaseDetail)
def add_note(case_id: str, request: NoteRequest, session: DbSession):
    case = locked_case(session, case_id, request.expected_revision)
    if not request.text.strip():
        raise HTTPException(422, "Write a note before saving.")
    note = ReviewNote(case_id=case.id, text=request.text.strip())
    session.add(note)
    case.updated_at = now()
    audit(session, case, "note.added", {"text": note.text})
    session.commit()
    return build_detail(session, case)


@router.post("/{case_id}/approve", response_model=CaseDetail)
def approve_case(case_id: str, request: ApprovalRequest, session: DbSession):
    case = locked_case(session, case_id, request.expected_revision)
    state = readiness(session, case)
    if not state.can_approve:
        raise HTTPException(409, "Approval is blocked. " + " ".join(state.blockers))
    if session.scalar(
        select(Approval.id).where(Approval.case_id == case.id, Approval.revision == case.revision)
    ):
        raise HTTPException(409, "This revision is already approved.")
    session.add(
        Approval(
            case_id=case.id,
            run_id=case.current_run_id,
            revision=case.revision,
            rationale=request.rationale,
        )
    )
    case.status = "Ready"
    case.updated_at = now()
    audit(
        session,
        case,
        "case.approved",
        {
            "rationale": request.rationale,
            "policy_validation": state.policy_validation,
            "verified_field_count": state.verified_field_count,
        },
    )
    session.commit()
    return build_detail(session, case)
