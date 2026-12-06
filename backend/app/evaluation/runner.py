"""Durable evaluation orchestration; authoring labels never enter runtime jobs."""

from __future__ import annotations

import logging
import shutil
from collections import Counter
from dataclasses import replace
from datetime import timedelta
from io import BytesIO
from pathlib import Path

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.core.config import PROJECT_ROOT
from app.core.contracts import PacketResult
from app.database.models import (
    AuditEvent,
    CaseRevision,
    EvaluationCase,
    EvaluationResult,
    EvaluationRun,
    ExtractionRun,
    Job,
    NodeArtifact,
    PolicyDocument,
    PolicyVersion,
    ReferralCase,
    RunPolicy,
    TraceEvent,
    now,
    uid,
)
from app.evaluation.datasets import SPLITS, DatasetError, load_dataset
from app.evaluation.failures import CaseEvents, FailureEvent
from app.evaluation.metrics import CaseObservation, compute_metrics
from app.ingestion.storage import resolve_storage
from app.intelligence.providers import assets
from app.jobs.repository import CONFIGURATIONS, configuration_hash, enqueue

DATASETS = {
    "smoke-v1": PROJECT_ROOT / "data/evaluation/manifest.json",
    "benchmark-v1": PROJECT_ROOT / "data/benchmark-v1/evaluation/manifest.json",
}
ACTIVE = ("queued", "running")
TERMINAL = ("completed", "failed", "superseded")
LATENCY_SCOPE = (
    "Wall time from first persisted node trace start to last trace start plus measured "
    "duration; includes inter-node overhead and retry/backoff gaps, excludes initial queue "
    "wait and final publication. N/A if any attempt lacks a duration."
)
logger = logging.getLogger(__name__)


class EvaluationError(ValueError):
    def __init__(self, message: str, status_code: int = 422):
        super().__init__(message)
        self.status_code = status_code


def _manifest_path(dataset: str) -> Path:
    if dataset not in DATASETS:
        raise EvaluationError("Choose an allowlisted dataset: smoke-v1 or benchmark-v1.")
    return DATASETS[dataset]


def _validate_configurations(configurations: list[str]):
    if (
        not configurations
        or len(configurations) != len(set(configurations))
        or any(name not in {"baseline", "improved"} for name in configurations)
    ):
        raise EvaluationError("Select distinct configurations from baseline and improved.")
    if "improved" in configurations and not assets.availability()["verified"]:
        raise EvaluationError(
            "Improved is unavailable. Provision local assets with scripts/provision_models.py "
            "and verify them with scripts/check_models.py before enqueueing.",
            409,
        )
    if any(name not in CONFIGURATIONS for name in configurations):
        raise EvaluationError("Requested configuration is unavailable in CONFIGURATIONS.", 409)


def enqueue_evaluation(
    session: Session, *, dataset: str, split: str, configurations: list[str]
) -> EvaluationRun:
    """Validate and commit one queued evaluation using a fresh caller-owned session."""
    path = _manifest_path(dataset)
    if split not in SPLITS:
        raise EvaluationError("Select train, dev, or test explicitly.")
    _validate_configurations(configurations)
    frozen = load_dataset(path)
    cases = frozen.cases(split)
    if not cases:
        raise EvaluationError(f"The selected {split} split has no cases.")
    try:
        session.execute(text("BEGIN IMMEDIATE"))
        if session.scalar(select(EvaluationRun.id).where(EvaluationRun.status.in_(ACTIVE))):
            raise EvaluationError("An evaluation is already active; wait for it to finish.", 409)
        evaluation = EvaluationRun(
            dataset=dataset,
            dataset_hash=frozen.manifest_sha256,
            split=split,
            configurations=list(configurations),
            status="queued",
            total=len(cases) * len(configurations),
        )
        session.add(evaluation)
        session.commit()
        return evaluation
    except Exception:
        session.rollback()
        raise


def _initialize(session: Session, evaluation: EvaluationRun, created_dirs: list[Path]):
    # Local import reuses API ingestion without an import-time router cycle.
    from fastapi import UploadFile

    from app.api.cases import attach_upload, validated_uploads

    frozen = load_dataset(
        _manifest_path(evaluation.dataset), expected_manifest_hash=evaluation.dataset_hash
    )
    _validate_configurations(evaluation.configurations)
    expected = {
        policy["policy_id"]: frozen.manifest["files"][policy["path"]]
        for policy in frozen.manifest["policies"]
    }
    active = session.execute(
        select(PolicyDocument.policy_key, PolicyVersion.sha256).join(
            PolicyVersion, PolicyDocument.active_version_id == PolicyVersion.id
        )
    ).all()
    if dict(active) != expected:
        raise EvaluationError(
            "Active synthetic policies do not exactly match the frozen manifest. Explicitly "
            "import its listed policy files through /api/policies into a dedicated evaluation "
            "database (no extra active policies), then enqueue a new evaluation. "
            "Evaluation never imports or replaces user policies."
        )
    cases = frozen.cases(evaluation.split)
    if len(cases) * len(evaluation.configurations) != evaluation.total:
        raise EvaluationError("Frozen evaluation case count differs from queued total.")
    for authored in cases:
        paths = frozen.document_paths(authored)
        files = [UploadFile(filename=p.name, file=BytesIO(p.read_bytes())) for p in paths]
        try:
            uploads = validated_uploads(files)
        finally:
            for file in files:
                file.file.close()
        for path, upload in zip(paths, uploads, strict=True):
            relative = path.relative_to(frozen.root).as_posix()
            if upload[3] != frozen.manifest["files"][relative]:
                raise DatasetError(f"Source changed during ingestion: {relative}")
        for configuration in evaluation.configurations:
            case_id = uid()
            directory = resolve_storage(f"originals/{case_id}")
            if directory.exists():
                raise EvaluationError("New evaluation storage path already exists; retry setup.")
            created_dirs.append(directory)
            case = ReferralCase(id=case_id, reference=f"EVAL-{case_id}", revision=1, synthetic=True)
            session.add(case)
            session.flush()
            session.add(CaseRevision(case_id=case.id, revision=1, reason="Evaluation packet"))
            seen, duplicates, duplicate_versions = {}, [], {}
            for upload in uploads:
                if upload[3] in seen:
                    duplicates.append(upload[0])
                    duplicate_versions.setdefault(seen[upload[3]], []).append(upload[0])
                else:
                    version = attach_upload(session, case, upload)
                    seen[upload[3]] = version.id
            session.add(
                AuditEvent(
                    case_id=case.id,
                    action="packet.uploaded",
                    detail={
                        "document_count": len(seen),
                        "duplicate_names": duplicates,
                        "duplicate_versions": duplicate_versions,
                        "synthetic_acknowledged": True,
                    },
                )
            )
            job = enqueue(session, case, configuration)
            session.add(
                EvaluationCase(
                    evaluation_id=evaluation.id,
                    case_key=authored["case_key"],
                    configuration=configuration,
                    case_id=case.id,
                    run_id=job.run_id,
                )
            )
    evaluation.status = "running"


def _telemetry(session: Session, run: ExtractionRun) -> tuple[CaseEvents, list[dict]]:
    traces = session.scalars(
        select(TraceEvent)
        .where(TraceEvent.run_id == run.id)
        .order_by(TraceEvent.created_at, TraceEvent.id)
    ).all()
    job = session.scalar(select(Job).where(Job.run_id == run.id))
    failures = [
        FailureEvent(
            node=t.node,
            message=t.error or f"Attempt {t.status}",
            attempt=t.attempt,
            trace_id=t.id,
            document_version_id=t.inputs.get("document_version_id"),
            page_number=t.inputs.get("page_number"),
        )
        for t in traces
        if t.status in {"failed", "interrupted"}
    ]
    audits = session.scalars(
        select(AuditEvent).where(
            AuditEvent.case_id == run.case_id,
            AuditEvent.action.in_(("processing.failed", "processing.retry_scheduled")),
        )
    ).all()
    for audit in audits:
        detail = audit.detail
        if detail.get("run_id") != run.id:
            continue
        attempt = detail.get("attempt", 1)
        matched = [i for i, event in enumerate(failures) if event.attempt == attempt]
        if matched:
            for index in matched:
                event = failures[index]
                failures[index] = replace(event, code=detail.get("category"))
        else:
            failures.append(
                FailureEvent(
                    node="workflow",
                    message=detail["error"],
                    attempt=attempt,
                    code=detail.get("category"),
                )
            )
    if (
        job
        and job.status == "failed"
        and job.error
        and not any(f.attempt == job.attempt for f in failures)
    ):
        failures.append(
            FailureEvent(
                node=job.stage,
                message=job.error,
                attempt=max(1, job.attempt),
                code=job.error_category,
            )
        )
    if job and job.status == "failed":
        failures = [
            replace(event, code=job.error_category)
            if event.attempt == job.attempt and event.code is None
            else event
            for event in failures
        ]
    latency = None
    if traces and all(t.duration_ms is not None and t.status != "running" for t in traces):
        start = min(t.created_at for t in traces)
        end = max(t.created_at + timedelta(milliseconds=t.duration_ms) for t in traces)
        latency = (end - start).total_seconds() * 1000
    events = CaseEvents(
        latency_ms=latency,
        retry_count=max(0, job.attempt - 1) if job else None,
        failures=tuple(failures) if job or traces else None,
    )
    attempts = [
        {
            "trace_id": t.id,
            "node": t.node,
            "attempt": t.attempt,
            "status": t.status,
            "version": t.version,
            "error": t.error,
            "inputs": t.inputs,
            "started_at": t.created_at.isoformat(),
            "duration_ms": t.duration_ms,
        }
        for t in traces
    ]
    return events, attempts


def _observation(session: Session, mapping: EvaluationCase, authored: dict):
    run = session.get(ExtractionRun, mapping.run_id)
    result = PacketResult.model_validate(run.result) if run.result else None
    if result and (result.case_id != mapping.case_id or result.run_id != mapping.run_id):
        raise EvaluationError("Runtime result identity differs from frozen mapping.")
    if run.status != "completed" and result and result.status != "Failed":
        result = result.model_copy(update={"status": "Failed"})
    ranking = result.policy.retrieval if result and result.policy else None
    if ranking is None:
        artifact = session.scalar(
            select(NodeArtifact).where(
                NodeArtifact.run_id == run.id, NodeArtifact.node == "retrieve"
            )
        )
        ranking = artifact.payload.get("retrieval") if artifact else None
    policy_snapshot = [
        {"policy_version_id": version_id, "policy_id": key, "sha256": digest}
        for version_id, key, digest in session.execute(
            select(PolicyVersion.id, PolicyDocument.policy_key, PolicyVersion.sha256)
            .join(PolicyDocument, PolicyVersion.document_id == PolicyDocument.id)
            .join(RunPolicy, RunPolicy.policy_version_id == PolicyVersion.id)
            .where(RunPolicy.run_id == run.id)
            .order_by(PolicyDocument.policy_key)
        )
    ]
    policy_ids = None
    if ranking is not None:
        actual = {row["policy_version_id"]: row["policy_id"] for row in policy_snapshot}
        entries = [r.model_dump() if hasattr(r, "model_dump") else r for r in ranking]
        try:
            policy_ids = [
                actual[r["policy_version_id"]] for r in sorted(entries, key=lambda r: r["rank"])
            ]
        except KeyError as exc:
            raise EvaluationError(
                "Retrieved policy is absent from the run's frozen snapshot."
            ) from exc
    audits = session.scalars(
        select(AuditEvent).where(
            AuditEvent.case_id == mapping.case_id, AuditEvent.action == "processing.queued"
        )
    ).all()
    queued = next((a.detail for a in audits if a.detail.get("run_id") == run.id), None)
    if (
        queued is None
        or queued.get("config_hash") != run.config_hash
        or queued.get("configuration_name") != mapping.configuration
        or run.configuration != mapping.configuration
        or configuration_hash(queued["configuration"]) != run.config_hash
    ):
        raise EvaluationError("Run configuration audit does not match the frozen mapping.")
    events, attempts = _telemetry(session, run)
    upload = session.scalar(
        select(AuditEvent).where(
            AuditEvent.case_id == mapping.case_id, AuditEvent.action == "packet.uploaded"
        )
    )
    metadata = {
        "mapping_id": mapping.id,
        "case_key": mapping.case_key,
        "runtime_case_id": mapping.case_id,
        "run_id": mapping.run_id,
        "case_url": f"/api/cases/{mapping.case_id}?run_id={mapping.run_id}",
        "run_url": f"/api/runs/{mapping.run_id}",
        "configuration": run.configuration,
        "config_hash": run.config_hash,
        "configuration_snapshot": queued["configuration"],
        "policy_snapshot": policy_snapshot,
        "run_status": run.status,
        "duplicate_names": upload.detail.get("duplicate_names", []) if upload else [],
        "attempts": attempts,
        "retry_count": events.retry_count,
        "latency_ms": events.latency_ms,
        "latency_scope": LATENCY_SCOPE,
    }
    return CaseObservation(
        case_id=authored["case_id"],
        result=result,
        retrieved_policy_ids=policy_ids,
        requirement_results={r.id: r.state for r in result.policy.requirements}
        if result and result.policy
        else None,
        events=events,
    ), metadata


def _differences(left: dict, right: dict, prefix: str = "") -> list[dict]:
    differences = []
    for key in sorted(left.keys() | right.keys()):
        a, b = left.get(key), right.get(key)
        name = f"{prefix}.{key}" if prefix else key
        if isinstance(a, dict) and isinstance(b, dict):
            differences.extend(_differences(a, b, name))
        elif a != b:
            row = {"metric": name, "baseline": a, "improved": b}
            if type(a) in (int, float) and type(b) in (int, float):
                row["delta"] = b - a
            differences.append(row)
    return differences


def _finalize(session: Session, evaluation: EvaluationRun, mappings: list[EvaluationCase]):
    frozen = load_dataset(
        _manifest_path(evaluation.dataset), expected_manifest_hash=evaluation.dataset_hash
    )
    cases = frozen.cases(evaluation.split)
    expected = {(c["case_key"], name) for c in cases for name in evaluation.configurations}
    if {(m.case_key, m.configuration) for m in mappings} != expected:
        raise EvaluationError("Evaluation mappings differ from the frozen split/configurations.")
    by_key = {case["case_key"]: case for case in cases}
    configurations, scores = {}, {}
    for name in evaluation.configurations:
        selected = [m for m in mappings if m.configuration == name]
        observations, metadata = [], {}
        for mapping in selected:
            observation, details = _observation(session, mapping, by_key[mapping.case_key])
            observations.append(observation)
            metadata[observation.case_id] = details
        report = compute_metrics(cases, observations)
        report["methodology"]["latency_scope"] = LATENCY_SCOPE
        for row in report["cases"]:
            details = metadata[row["case_id"]]
            scores[(details["case_key"], name)] = dict(row)
            row.update(details)
            session.add(
                EvaluationResult(id=details["mapping_id"], evaluation_id=evaluation.id, report=row)
            )
        configurations[name] = report
    comparisons = []
    if set(evaluation.configurations) == {"baseline", "improved"}:
        for case in cases:
            key = case["case_key"]
            comparisons.append(
                {
                    "case_key": key,
                    "differences": _differences(
                        scores[(key, "baseline")], scores[(key, "improved")]
                    ),
                }
            )
    evaluation.report = {
        "schema_version": 1,
        "evaluation_id": evaluation.id,
        "dataset": evaluation.dataset,
        "dataset_hash": evaluation.dataset_hash,
        "hash_scope": "SHA-256 of full manifest bytes, including authoring labels",
        "inventory_hash": frozen.dataset_hash,
        "split": evaluation.split,
        "case_count": len(cases),
        "total_runs": evaluation.total,
        "configurations": configurations,
        "comparisons": comparisons,
    }
    evaluation.status, evaluation.completed_at = "completed", now()


def evaluation_progress(session: Session, evaluation_id: str) -> dict:
    """Counts come from persisted mappings/runs; never an estimated percentage."""
    statuses = Counter(
        session.scalars(
            select(ExtractionRun.status)
            .join(EvaluationCase, EvaluationCase.run_id == ExtractionRun.id)
            .where(EvaluationCase.evaluation_id == evaluation_id)
        ).all()
    )
    return {
        "mapped": sum(statuses.values()),
        "terminal": sum(statuses[state] for state in TERMINAL),
        "completed": statuses["completed"],
        "failed": statuses["failed"],
        "superseded": statuses["superseded"],
        "queued": statuses["queued"],
        "running": statuses["running"],
    }


def advance_evaluations(factory) -> int:
    """Initialize/finalize ready evaluations, without inference. Return transitions made."""
    with factory() as session:
        ids = session.scalars(
            select(EvaluationRun.id)
            .where(EvaluationRun.status.in_(ACTIVE))
            .order_by(EvaluationRun.created_at)
        ).all()
    advanced = 0
    for evaluation_id in ids:
        created_dirs = []
        previous_status = None
        try:
            with factory() as session:
                session.execute(text("BEGIN IMMEDIATE"))
                evaluation = session.get(EvaluationRun, evaluation_id)
                if evaluation.status not in ACTIVE:
                    session.rollback()
                    continue
                previous_status = evaluation.status
                if evaluation.status == "queued":
                    _initialize(session, evaluation, created_dirs)
                else:
                    mappings = session.scalars(
                        select(EvaluationCase).where(EvaluationCase.evaluation_id == evaluation.id)
                    ).all()
                    if len(mappings) != evaluation.total:
                        raise EvaluationError("Evaluation mapping count differs from frozen total.")
                    progress = evaluation_progress(session, evaluation.id)
                    if progress["superseded"]:
                        raise EvaluationError(
                            "A frozen evaluation run has a superseded job. "
                            "Evaluation packets must retain their original revision."
                        )
                    if progress["terminal"] != evaluation.total:
                        stranded = session.scalar(
                            select(Job.id)
                            .join(EvaluationCase, EvaluationCase.run_id == Job.run_id)
                            .join(ExtractionRun, ExtractionRun.id == Job.run_id)
                            .where(
                                EvaluationCase.evaluation_id == evaluation.id,
                                Job.status.in_(TERMINAL),
                                ExtractionRun.status.not_in(TERMINAL),
                            )
                            .limit(1)
                        )
                        if stranded:
                            raise EvaluationError(
                                "A frozen evaluation run has a terminal/superseded job but no "
                                "terminal run. Do not edit evaluation packets while processing."
                            )
                        session.rollback()
                        continue
                    _finalize(session, evaluation, mappings)
                session.commit()
                advanced += 1
        except Exception as exc:
            for directory in created_dirs:
                try:
                    if directory.exists():
                        shutil.rmtree(directory)
                except OSError:
                    logger.exception("Could not remove rolled-back evaluation files: %s", directory)
            message = getattr(exc, "detail", str(exc))
            logger.exception("Evaluation %s failed", evaluation_id)
            with factory() as session:
                session.execute(text("BEGIN IMMEDIATE"))
                evaluation = session.get(EvaluationRun, evaluation_id)
                if evaluation.status in ACTIVE and evaluation.status == previous_status:
                    evaluation.status, evaluation.completed_at = "failed", now()
                    evaluation.error = (
                        f"{type(exc).__name__}: {message}. Check the frozen dataset, active policy "
                        "files and verified configuration assets, then enqueue a new evaluation; "
                        "failed evaluations cannot be resumed."
                    )[:4000]
                    advanced += 1
                session.commit()
    return advanced
