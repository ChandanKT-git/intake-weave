"""Synthetic policy import, enqueue-time snapshots and evidence-only evaluation.

Mutation helpers flush but never commit; callers own the write transaction.
"""

import hashlib
from collections.abc import Mapping
from datetime import date
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import event, func, select, text
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.contracts import (
    DocumentKind,
    DocumentResult,
    FieldObservation,
    Finding,
    ReconciledField,
)
from app.database.models import (
    Correction,
    EvaluationCase,
    ExtractionRun,
    PolicyChunk,
    PolicyDocument,
    PolicyVersion,
    ReferralCase,
    Requirement,
    RunPolicy,
    RunPolicySnapshot,
    uid,
)
from app.ingestion.parser import inspect_bytes, parse_bounded
from app.ingestion.storage import store_bytes
from app.intelligence.evidence import EvidenceError, validate_evidence
from app.intelligence.normalizer import normalize
from app.retrieval.bm25 import rank_chunks
from app.retrieval.chunker import chunk_text
from app.retrieval.requirements import PARSER_VERSION, parse_requirements


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@event.listens_for(Session, "after_rollback")
def _remove_rolled_back_policy_files(session):
    for path in session.info.pop("policy_upload_paths", []):
        path.unlink(missing_ok=True)


@event.listens_for(Session, "after_commit")
def _keep_committed_policy_files(session):
    session.info.pop("policy_upload_paths", None)


def import_policy(session: Session, data: bytes, name: str, synthetic_only: bool) -> PolicyVersion:
    from app.review.service import advance_revision, audit

    if not synthetic_only:
        raise ValueError("Confirm that the policy contains synthetic data only.")
    name = name.replace("\\", "/").split("/")[-1]
    if not name or len(name) > 200 or any(ord(c) < 32 for c in name):
        raise ValueError("Use a policy filename of 1–200 printable characters.")
    if not data or len(data) > settings.max_file_bytes:
        raise ValueError("Policy is empty or exceeds the upload size limit.")
    suffix = Path(name).suffix.lower()
    if suffix not in {".txt", ".pdf"}:
        raise ValueError(
            "Only UTF-8 synthetic text and digitally readable PDF policies are supported."
        )
    media = "text/plain" if suffix == ".txt" else inspect_bytes(name, data)
    version_id, digest = uid(), _digest(data)
    key = f"policies/{version_id}{suffix}"
    path = store_bytes(data, key, digest)
    session.info.setdefault("policy_upload_paths", []).append(path)
    try:
        if suffix == ".txt":
            source = data.decode("utf-8")
            if any(ord(c) < 32 and c not in "\r\n\t" for c in source) or "\ufffd" in source:
                raise ValueError("Policy must be readable UTF-8 text without control characters.")
            provenance = [
                {
                    "page_number": 1,
                    "source_start": 0,
                    "source_end": len(source),
                    "text_sha256": _digest(source.encode()),
                    "method": "text",
                }
            ]
        else:
            pages = parse_bounded(path, version_id, expected_hash=digest)
            if not pages or any(p.method != "digital" or p.quality != "readable" for p in pages):
                raise ValueError(
                    "Every policy PDF page must be digitally readable; OCR is not available in BASELINE."
                )
            source, provenance = "", []
            for page in pages:
                start = len(source)
                source += page.text
                provenance.append(
                    {
                        "page_number": page.page_number,
                        "source_start": start,
                        "source_end": len(source),
                        "text_sha256": page.text_sha256,
                        "method": "digital",
                        "page_id": page.id,
                    }
                )
        if len(source) > settings.max_pages * 250_000:
            raise ValueError("Policy exceeds the bounded text limit.")
        passages = chunk_text(source, provenance)
        parsed = parse_requirements(passages)
        document = session.scalar(
            select(PolicyDocument).where(PolicyDocument.policy_key == parsed.policy_key)
        )
        if document is None:
            document = PolicyDocument(id=uid(), policy_key=parsed.policy_key)
            session.add(document)
            session.flush()
        previous = document.active_version_id
        number = (
            session.scalar(
                select(func.max(PolicyVersion.version)).where(
                    PolicyVersion.document_id == document.id
                )
            )
            or 0
        ) + 1
        record = PolicyVersion(
            id=version_id,
            document_id=document.id,
            version=number,
            declared_version=parsed.declared_version,
            service=parsed.service,
            payer=parsed.payer,
            effective_from=parsed.effective_from,
            original_name=name,
            sha256=digest,
            storage_key=key,
            media_type=media,
            byte_size=len(data),
            source_text=source,
            text_sha256=_digest(source.encode()),
            provenance=provenance,
            parser_version=PARSER_VERSION,
            index_status="ready",
        )
        session.add(record)
        session.flush()
        chunks = {}
        for passage in passages:
            chunk = PolicyChunk(
                id=str(uuid5(NAMESPACE_URL, f"{version_id}:chunk:{passage.start}")),
                policy_version_id=version_id,
                quote=passage.quote,
                source_start=passage.start,
                source_end=passage.end,
                source_text_sha256=record.text_sha256,
                page_number=passage.page_number,
            )
            chunks[passage.start] = chunk
            session.add(chunk)
        session.flush()
        for requirement in parsed.requirements:
            p = requirement.passage
            session.add(
                Requirement(
                    id=str(uuid5(NAMESPACE_URL, f"{version_id}:requirement:{p.start}")),
                    policy_version_id=version_id,
                    chunk_id=chunks[p.start].id,
                    kind=requirement.kind,
                    target=requirement.target,
                    quote=p.quote,
                    source_start=p.start,
                    source_end=p.end,
                    explanation=requirement.explanation,
                )
            )
        session.flush()
        document.active_version_id = version_id
        # New policies can also make formerly unique applicability ambiguous. Without
        # re-evaluating evidence, invalidate all current completed runs conservatively.
        for case in session.scalars(
            select(ReferralCase)
            .join(ExtractionRun, ExtractionRun.id == ReferralCase.current_run_id)
            .where(
                ExtractionRun.status == "completed",
                ~ReferralCase.id.in_(select(EvaluationCase.case_id)),
            )
        ).all():
            advance_revision(session, case, "Synthetic policy changed; prior approval invalidated")
            audit(
                session,
                case,
                "policy.changed",
                {
                    "policy_document_id": document.id,
                    "previous_version_id": previous,
                    "policy_version_id": version_id,
                    "reason": "Conservative invalidation; applicability must be re-evaluated in a new run.",
                },
            )
        session.flush()
        return record
    except Exception:
        path.unlink(missing_ok=True)
        raise


def snapshot_policies(session: Session, run_id: str) -> list[RunPolicy]:
    """Call once in the enqueue transaction after flushing the queued ExtractionRun."""
    sealed = session.get(RunPolicySnapshot, run_id)
    if not sealed:
        run = session.get(ExtractionRun, run_id)
        if not run or run.status != "queued":
            raise ValueError("Policy snapshots must be frozen while enqueueing a queued run.")
        versions = session.scalars(
            select(PolicyVersion)
            .join(PolicyDocument, PolicyDocument.active_version_id == PolicyVersion.id)
            .order_by(PolicyVersion.id)
        ).all()
        session.add_all(
            RunPolicy(run_id=run_id, policy_document_id=v.document_id, policy_version_id=v.id)
            for v in versions
        )
        session.flush()
        session.add(RunPolicySnapshot(run_id=run_id, version_count=len(versions)))
        session.flush()
    return list(
        session.scalars(
            select(RunPolicy)
            .where(RunPolicy.run_id == run_id)
            .order_by(RunPolicy.policy_version_id)
        )
    )


def _field_state(target, run_id, documents, observations, fields, complete):
    matching = [f for f in fields if f.field == target]
    items = [o for o in observations if o.field == target]
    ids = sorted(o.id for o in items)
    if len(matching) != 1:
        return "unverified", None, ids, "No unique reconciled field is available."
    field = matching[0]
    if field.state == "missing" and not items and not field.observation_ids and complete:
        return "missing", None, [], "No value was found in the fully readable, classified packet."
    if (
        not complete
        or field.state not in {"matching", "not_comparable"}
        or not field.value
        or not items
    ):
        return (
            "unverified",
            None,
            ids,
            "Conflicting, uncertain or absent evidence cannot satisfy this field.",
        )
    if len(set(ids)) != len(ids) or set(ids) != set(field.observation_ids):
        return (
            "unverified",
            None,
            ids,
            "The reconciled field does not identify all source observations.",
        )
    pages = {(doc.version_id, page.id): page for doc in documents for page in doc.pages}
    for item in items:
        page = pages.get((item.evidence.document_version_id, item.evidence.page_id))
        normalized = normalize(target, item.raw_value)
        if (
            item.run_id != run_id
            or item.normalization_status != "valid"
            or not item.normalized_value
            or normalized.status != "valid"
            or normalized.value != item.normalized_value
            or item.normalized_value != field.value
            or not page
            or page.quality != "readable"
            or page.kind == DocumentKind.UNKNOWN
        ):
            return (
                "unverified",
                None,
                ids,
                "A source observation is invalid, uncertain or belongs to another run.",
            )
        try:
            validate_evidence(item.evidence, item.raw_value, page)
        except EvidenceError:
            return "unverified", None, ids, "An observation failed exact evidence validation."
    return (
        "satisfied",
        normalize(target, field.value).value,
        ids,
        "Valid, grounded observations support the reconciled value.",
    )


def verified_correction_observation(
    correction: Correction,
    *,
    case_id: str,
    run_id: str,
    documents: list[DocumentResult],
    observations: list[FieldObservation],
) -> FieldObservation | None:
    """Recheck a human selection against its exact immutable source, not its flag alone."""
    if (
        not isinstance(correction, Correction)
        or not correction.verified
        or correction.case_id != case_id
        or correction.run_id != run_id
        or not correction.observation_id
    ):
        return None
    cited = [o for o in observations if o.id == correction.observation_id]
    if len(cited) != 1:
        return None
    item = cited[0]
    if (
        item.field != correction.field
        or correction.value != item.raw_value
        or correction.normalized_value != item.normalized_value
    ):
        return None
    selected = ReconciledField(
        field=item.field,
        value=item.normalized_value,
        state="not_comparable",
        observation_ids=[item.id],
        reason="Explicit reviewer source selection.",
    )
    state, _, _, _ = _field_state(item.field, run_id, documents, [item], [selected], True)
    return item if state == "satisfied" else None


def policy_snapshot_current(session: Session, run_id: str) -> bool:
    """A seal is mandatory, including for an empty enqueue-time policy set."""
    seal = session.get(RunPolicySnapshot, run_id)
    pinned = set(
        session.execute(
            select(RunPolicy.policy_document_id, RunPolicy.policy_version_id).where(
                RunPolicy.run_id == run_id
            )
        ).all()
    )
    active = set(session.execute(select(PolicyDocument.id, PolicyDocument.active_version_id)).all())
    return bool(seal and seal.version_count == len(pinned) and pinned == active)


def evaluate_policies(
    session: Session,
    *,
    run_id: str,
    documents: list[DocumentResult],
    observations: list[FieldObservation],
    fields: list[ReconciledField],
    as_of: date,
    corrections: Mapping[str, Correction] | None = None,
) -> dict:
    """Evaluate the sealed snapshot with source-verified overlays, without mutating inputs."""
    if corrections:
        run = session.get(ExtractionRun, run_id)
        fields = list(fields)
        observations = list(observations)
        for target, correction in corrections.items():
            item = verified_correction_observation(
                correction,
                case_id=run.case_id if run else "",
                run_id=run_id,
                documents=documents,
                observations=observations,
            )
            if item and item.field != target:
                item = None
            fields = [f for f in fields if f.field != target]
            fields.append(
                ReconciledField(
                    field=target,
                    value=item.normalized_value if item else None,
                    state="not_comparable" if item else "unverified",
                    observation_ids=[item.id] if item else [],
                    reason="Reviewer correction revalidated against source evidence.",
                )
            )
            # Only an explicit, grounded selection may exclude conflicting observations.
            if item:
                observations = [o for o in observations if o.field != target] + [item]
    result = {
        "status": "unverified",
        "policy_versions": [],
        "requirements": [],
        "retrieval": [],
        "findings": [],
    }

    def finding(key, explanation, target=None, ids=None, requirement_id=None):
        result["findings"].append(
            Finding(
                id=str(uuid5(NAMESPACE_URL, f"{run_id}:policy:{key}")),
                category="policy",
                field=target,
                title="Synthetic policy requirement needs review",
                explanation=explanation,
                severity="blocker",
                observation_ids=ids or [],
                requirement_id=requirement_id,
            ).model_dump(mode="json")
        )

    seal = session.get(RunPolicySnapshot, run_id)
    versions = list(
        session.scalars(
            select(PolicyVersion)
            .join(RunPolicy, RunPolicy.policy_version_id == PolicyVersion.id)
            .where(RunPolicy.run_id == run_id)
            .order_by(PolicyVersion.id)
        )
    )
    result["policy_versions"] = [v.id for v in versions]
    if not seal or seal.version_count != len(versions):
        finding(
            "snapshot",
            "No complete enqueue-time policy snapshot is available. Reprocess; do not use current policies.",
        )
        return result
    pages = [p for d in documents for p in d.pages]
    complete = (
        bool(documents)
        and all(d.pages for d in documents)
        and all(
            p.document_version_id == d.version_id
            and p.quality == "readable"
            and p.kind != DocumentKind.UNKNOWN
            and _digest(p.text.encode()) == p.text_sha256
            for d in documents
            for p in d.pages
        )
        and len({p.id for p in pages}) == len(pages)
    )
    service = _field_state("requested_service", run_id, documents, observations, fields, complete)
    payer = _field_state("payer", run_id, documents, observations, fields, complete)
    if service[0] != "satisfied" or payer[0] != "satisfied":
        finding(
            "applicability",
            "Service and payer applicability requires unambiguous grounded evidence.",
        )
        return result
    applicable = [
        v
        for v in versions
        if v.service == service[1] and v.payer == payer[1] and v.effective_from <= as_of
    ]
    if len(applicable) != 1:
        finding(
            "applicability",
            "No uniquely applicable effective synthetic policy exists in this run's snapshot.",
        )
        return result
    version = applicable[0]
    result["policy_versions"] = [version.id]
    requirements = list(
        session.scalars(
            select(Requirement)
            .where(Requirement.policy_version_id == version.id)
            .order_by(Requirement.source_start, Requirement.id)
        )
    )
    chunks = list(
        session.scalars(select(PolicyChunk).where(PolicyChunk.policy_version_id == version.id))
    )
    result["retrieval"] = rank_chunks(
        chunks, f"{service[1]} {payer[1]} Required document Required field"
    )
    if (
        version.index_status != "ready"
        or not requirements
        or _digest(version.source_text.encode()) != version.text_sha256
    ):
        finding("index", "The pinned policy index is not verifiable.")
        return result
    for requirement in requirements:
        ids = []
        if requirement.kind == "unsupported":
            state, explanation = "unsupported", requirement.explanation
        elif requirement.kind == "field":
            state, _, ids, explanation = _field_state(
                requirement.target, run_id, documents, observations, fields, complete
            )
        else:
            relevant = [p for p in pages if p.kind == requirement.target]
            if relevant and all(
                p.quality == "readable" and _digest(p.text.encode()) == p.text_sha256
                for p in relevant
            ):
                state, explanation = (
                    "satisfied",
                    "The required document type has readable classified source pages.",
                )
            elif not relevant and complete:
                state, explanation = (
                    "missing",
                    "The required document type is absent from the fully readable, classified packet.",
                )
            else:
                state, explanation = (
                    "unverified",
                    "Unreadable, unknown or absent page coverage prevents verification.",
                )
        if (
            version.source_text[requirement.source_start : requirement.source_end]
            != requirement.quote
        ):
            state, explanation = (
                "unverified",
                "The policy requirement does not match its immutable source passage.",
            )
        result["requirements"].append(
            {
                "id": requirement.id,
                "policy_version_id": version.id,
                "kind": requirement.kind,
                "target": requirement.target,
                "state": state,
                "quote": requirement.quote,
                "source_start": requirement.source_start,
                "source_end": requirement.source_end,
                "explanation": explanation,
                "observation_ids": ids,
            }
        )
        if state != "satisfied":
            finding(
                requirement.id,
                explanation,
                requirement.target if requirement.kind == "field" else None,
                ids,
                requirement.id,
            )
    if all(r["state"] in {"satisfied", "missing"} for r in result["requirements"]):
        result["status"] = "completed"
    return result


def seed_policies(session: Session, folder: Path) -> list[PolicyVersion]:
    """Explicit local CLI helper; never called at API startup. Caller commits."""
    records = []
    for path in sorted(folder.iterdir()):
        if not path.is_file() or path.suffix.lower() not in {".txt", ".pdf"}:
            continue
        with path.open("rb") as stream:
            data = stream.read(settings.max_file_bytes + 1)
        existing = session.scalar(
            select(PolicyVersion).where(PolicyVersion.sha256 == _digest(data))
        )
        records.append(existing or import_policy(session, data, path.name, True))
    return records


if __name__ == "__main__":
    import argparse

    from app.database.session import session_factory

    parser = argparse.ArgumentParser(
        description="Explicitly seed synthetic policies into a migrated database."
    )
    parser.add_argument("folder", type=Path)
    args = parser.parse_args()
    with session_factory()() as session:
        session.execute(text("BEGIN IMMEDIATE"))
        imported = seed_policies(session, args.folder)
        session.commit()
        print(f"Seeded {len(imported)} synthetic policy files.")
