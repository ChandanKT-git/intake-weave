from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.api.schemas import Readiness
from app.core.contracts import PacketResult
from app.database.models import (
    Approval,
    AuditEvent,
    CaseRevision,
    Correction,
    EvaluationCase,
    ExtractionRun,
    ReferralCase,
    ReviewAction,
    now,
)
from app.reconciliation.engine import CRITICAL_FIELDS
from app.retrieval.service import (
    evaluate_policies,
    policy_snapshot_current,
    verified_correction_observation,
)


def locked_case(session: Session, case_id: str, expected_revision: int) -> ReferralCase:
    session.execute(text("BEGIN IMMEDIATE"))
    case = session.get(ReferralCase, case_id)
    if not case:
        raise HTTPException(404, "Referral not found.")
    if session.scalar(select(EvaluationCase.id).where(EvaluationCase.case_id == case.id)):
        raise HTTPException(
            409, "Evaluation cases are frozen and read-only. Upload a separate packet to review it."
        )
    if case.revision != expected_revision:
        raise HTTPException(
            409, "This referral changed since you opened it. Refresh before saving."
        )
    return case


def current_result(session: Session, case: ReferralCase) -> PacketResult:
    run = session.get(ExtractionRun, case.current_run_id) if case.current_run_id else None
    if not run or run.status != "completed" or not run.result:
        raise HTTPException(409, "Processing must finish before this referral can be reviewed.")
    return PacketResult.model_validate(run.result)


def advance_revision(session: Session, case: ReferralCase, reason: str):
    case.revision += 1
    case.status = "Needs review"
    case.updated_at = now()
    session.add(CaseRevision(case_id=case.id, revision=case.revision, reason=reason))


def audit(session: Session, case: ReferralCase, action: str, detail: dict):
    session.add(
        AuditEvent(
            case_id=case.id,
            action=action,
            detail={**detail, "revision": case.revision, "run_id": case.current_run_id},
        )
    )


def current_corrections(session: Session, case: ReferralCase) -> dict[str, Correction]:
    rows = session.scalars(
        select(Correction)
        .where(Correction.case_id == case.id, Correction.run_id == case.current_run_id)
        .order_by(Correction.revision)
    ).all()
    return {row.field: row for row in rows}


def readiness(session: Session, case: ReferralCase) -> Readiness:
    run = session.get(ExtractionRun, case.current_run_id) if case.current_run_id else None
    if not run or run.status != "completed" or not run.result:
        return Readiness(
            can_approve=False,
            blockers=["Current processing has not completed."],
            resolved_finding_ids=[],
            dismissed_finding_ids=[],
            verified_field_count=0,
            policy_validation="not_run",
        )
    result = PacketResult.model_validate(run.result)
    corrections = current_corrections(session, case)
    verified_corrections = {
        target
        for target, correction in corrections.items()
        if verified_correction_observation(
            correction,
            case_id=case.id,
            run_id=run.id,
            documents=result.documents,
            observations=result.observations,
        )
        is not None
    }
    policy = evaluate_policies(
        session,
        run_id=run.id,
        documents=result.documents,
        observations=result.observations,
        fields=result.fields,
        as_of=run.created_at.date(),
        corrections=corrections,
    )
    snapshot_current = policy_snapshot_current(session, run.id)
    policy_finding_ids = {f["id"] for f in policy["findings"]}
    satisfied_requirements = {r["id"] for r in policy["requirements"] if r["state"] == "satisfied"}
    reviews = {
        row.finding_id: row
        for row in session.scalars(
            select(ReviewAction)
            .where(ReviewAction.case_id == case.id, ReviewAction.run_id == run.id)
            .order_by(ReviewAction.revision)
        ).all()
    }
    blockers = []
    if session.scalar(select(EvaluationCase.id).where(EvaluationCase.case_id == case.id)):
        blockers.append(
            "Evaluation cases are frozen and read-only. Upload a separate packet to review it."
        )
    resolved, dismissed = [], []
    verified_fields = set()
    for field in result.fields:
        correction = corrections.get(field.field)
        verified = (
            field.field in verified_corrections
            if correction
            else field.value is not None and field.state in {"matching", "not_comparable"}
        )
        if verified:
            verified_fields.add(field.field)
        elif field.field in CRITICAL_FIELDS or correction:
            blockers.append(
                f"{field.field.replace('_', ' ').capitalize()} needs verified, unambiguous evidence."
            )
    for finding in result.findings:
        review = reviews.get(finding.id)
        if finding.category == "policy":
            if (
                snapshot_current
                and finding.id not in policy_finding_ids
                and (
                    finding.requirement_id in satisfied_requirements
                    or policy["status"] == "completed"
                )
            ):
                resolved.append(finding.id)
        elif (
            finding.category in {"conflict", "ambiguous"} and finding.field in verified_corrections
        ):
            resolved.append(finding.id)
        elif (
            review
            and review.disposition == "invalid"
            and finding.category in {"conflict", "ambiguous"}
        ):
            dismissed.append(finding.id)
        elif finding.severity == "blocker":
            blockers.append(finding.title)
        if review and review.disposition == "escalated":
            blockers.append(f"Escalation is open: {finding.title}")
    blockers.extend(f["title"] for f in policy["findings"] if f["severity"] == "blocker")
    if policy["status"] != "completed":
        blockers.append("Applicable synthetic policy requirements have not been validated.")
    if not snapshot_current:
        blockers.append(
            "Active synthetic policies differ from the sealed run snapshot. Reprocess before approval."
        )
    if case.status == "Escalated":
        blockers.append("Resolve the case escalation before approval.")
    if session.scalar(
        select(Approval.id).where(Approval.case_id == case.id, Approval.revision == case.revision)
    ):
        blockers.append("This revision is already approved.")
    return Readiness(
        can_approve=not blockers,
        blockers=list(dict.fromkeys(blockers)),
        resolved_finding_ids=resolved,
        dismissed_finding_ids=dismissed,
        verified_field_count=len(verified_fields),
        policy_validation=policy["status"] if snapshot_current else "unverified",
        policy=policy,
    )
