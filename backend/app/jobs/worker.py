import argparse
import logging
import signal
import threading
import time
from collections.abc import Callable
from copy import deepcopy
from uuid import uuid4

from sqlalchemy import select, text

from app.agent.graph import build_graph
from app.core.contracts import (
    DocumentResult,
    FieldObservation,
    PacketResult,
    PageArtifact,
    ReconciledField,
)
from app.database.models import (
    AuditEvent,
    DocumentVersion,
    ExtractionRun,
    FindingRecord,
    Job,
    NodeArtifact,
    ObservationRecord,
    PageRecord,
    PolicyChunk,
    PolicyVersion,
    ReferralCase,
    RunDocument,
    RunPolicy,
    TraceEvent,
    now,
)
from app.database.service import migrate
from app.database.session import session_factory
from app.ingestion.ocr import ocr_bounded
from app.ingestion.parser import IngestionError, parse_bounded
from app.ingestion.storage import resolve_storage
from app.intelligence.classifier import classify
from app.intelligence.evidence import validate_evidence
from app.intelligence.extractor import extract
from app.intelligence.providers.local import extract_local
from app.jobs.repository import (
    CONFIGURATIONS,
    LeaseLost,
    claim,
    configuration_hash,
    fail,
    heartbeat,
    require_lease,
)
from app.reconciliation.engine import reconcile
from app.retrieval.bm25 import rank_chunks
from app.retrieval.service import evaluate_policies
from app.retrieval.vector_search import hybrid_rank

logger = logging.getLogger("intake-weave.worker")


class Executor:
    def __init__(self, factory, job: Job, owner: str):
        self.factory, self.job, self.owner = factory, job, owner

    def node(self, name: str, version: str, inputs: dict, execute: Callable[[], dict]) -> dict:
        with self.factory() as session:
            cached = session.scalar(
                select(NodeArtifact).where(
                    NodeArtifact.run_id == self.job.run_id, NodeArtifact.node == name
                )
            )
            if cached:
                run = session.get(ExtractionRun, self.job.run_id)
                if (
                    cached.config_hash != run.config_hash
                    or cached.input_revision != self.job.input_revision
                ):
                    raise IngestionError(
                        "configuration_changed",
                        "The checkpoint does not match this run. Reprocess the case to start a new run.",
                    )
                return cached.payload
        with self.factory() as session:
            session.execute(text("BEGIN IMMEDIATE"))
            job = require_lease(session, self.job.id, self.owner)
            job.stage = name
            trace = TraceEvent(
                run_id=job.run_id,
                node=name,
                attempt=job.attempt,
                status="running",
                version=version,
                inputs=inputs,
            )
            session.add(trace)
            session.commit()
            trace_id = trace.id
        start = time.perf_counter()
        try:
            output = execute()
        except Exception as exc:
            with self.factory() as session, session.begin():
                trace = session.get(TraceEvent, trace_id)
                trace.status, trace.error = "failed", str(exc)[:4000]
                trace.duration_ms = round((time.perf_counter() - start) * 1000)
            raise
        with self.factory() as session:
            session.execute(text("BEGIN IMMEDIATE"))
            job = require_lease(session, self.job.id, self.owner)
            run = session.get(ExtractionRun, job.run_id)
            session.add(
                NodeArtifact(
                    run_id=job.run_id,
                    node=name,
                    config_hash=run.config_hash,
                    input_revision=job.input_revision,
                    payload=output,
                )
            )
            trace = session.get(TraceEvent, trace_id)
            trace.status = "completed"
            trace.duration_ms = round((time.perf_counter() - start) * 1000)
            trace.outputs = {
                key: len(value) if isinstance(value, list) else value
                for key, value in output.items()
                if not isinstance(value, dict)
            }
            session.commit()
        return output

    def process(self) -> PacketResult:
        with self.factory() as session:
            run = session.get(ExtractionRun, self.job.run_id)
            snapshot = deepcopy(CONFIGURATIONS.get(run.configuration))
            if snapshot is None:
                raise IngestionError(
                    "configuration_unavailable",
                    "The selected configuration is unsupported. Reprocess with a supported configuration.",
                )
            if run.config_hash != configuration_hash(snapshot):
                raise IngestionError(
                    "configuration_changed",
                    "The processing configuration changed. Reprocess the case to start a new run; existing checkpoints cannot be reused.",
                )
            if run.configuration not in CONFIGURATIONS:
                raise IngestionError(
                    "configuration_unavailable",
                    "Local models are not provisioned and verified. Verify the pinned assets and reprocess; no baseline fallback is used.",
                )
            improved = run.configuration == "improved"
            versions = session.scalars(
                select(DocumentVersion)
                .join(RunDocument, RunDocument.document_version_id == DocumentVersion.id)
                .where(RunDocument.run_id == self.job.run_id)
                .order_by(DocumentVersion.id)
            ).all()
            upload = session.scalar(
                select(AuditEvent).where(
                    AuditEvent.case_id == self.job.case_id,
                    AuditEvent.action == "packet.uploaded",
                )
            )
            duplicate_versions = upload.detail.get("duplicate_versions", {}) if upload else {}
        version_names = {v.id: v.original_name for v in versions}

        def parse_all(_):
            parsed = []
            for version in versions:
                payload = self.node(
                    f"parse:{version.id}",
                    snapshot["parser"],
                    {"document_version_id": version.id, "sha256": version.sha256},
                    lambda v=version: {
                        "pages": [
                            p.model_dump(mode="json")
                            for p in parse_bounded(
                                resolve_storage(v.storage_key), v.id, expected_hash=v.sha256
                            )
                        ]
                    },
                )
                if improved:
                    digital_pages = [PageArtifact.model_validate(p) for p in payload["pages"]]
                    payload = self.node(
                        f"ocr:{version.id}",
                        snapshot["ocr"],
                        {"document_version_id": version.id, "sha256": version.sha256},
                        lambda v=version, pages=digital_pages: {
                            "pages": [
                                p.model_dump(mode="json")
                                for p in ocr_bounded(
                                    resolve_storage(v.storage_key), v.id, pages, v.sha256
                                )
                            ]
                        },
                    )
                parsed.extend(payload["pages"])
            return {"parsed": parsed}

        def extract_all(state):
            observations, rejected, model_validated, model_new = [], [], 0, 0
            for raw in state["pages"]:
                page = PageArtifact.model_validate(raw)
                found, invalid = extract(
                    page, version_names[page.document_version_id], run.id
                )
                if improved:
                    model_found, model_invalid = extract_local(
                        page, version_names[page.document_version_id], run.id
                    )
                    # A value the label rule already found keeps its rule provenance.
                    rule_spans = {(o.field, o.raw_value, o.evidence.start) for o in found}
                    additions = [
                        o
                        for o in model_found
                        if (o.field, o.raw_value, o.evidence.start) not in rule_spans
                    ]
                    found += additions
                    model_validated += len(model_found)
                    model_new += len(additions)
                    invalid += model_invalid
                observations.extend(o.model_dump(mode="json") for o in found)
                rejected.extend(r.model_dump(mode="json") for r in invalid)
            output = {"observations": observations, "rejected_candidates": rejected}
            if improved:
                output["model_candidates_validated"] = model_validated
                output["model_candidates_new"] = model_new
            return output

        def verify_all(state):
            pages = {p["id"]: PageArtifact.model_validate(p) for p in state["pages"]}
            for raw in state["observations"]:
                observation = FieldObservation.model_validate(raw)
                validate_evidence(
                    observation.evidence, observation.raw_value, pages[observation.evidence.page_id]
                )
            return {"verified_observations": len(state["observations"])}

        def compare(state):
            pages = [PageArtifact.model_validate(p) for p in state["pages"]]
            documents = [
                DocumentResult(
                    id=v.document_id,
                    version_id=v.id,
                    name=v.original_name,
                    sha256=v.sha256,
                    media_type=v.media_type,
                    byte_size=v.byte_size,
                    duplicate_names=duplicate_versions.get(v.id, []),
                    pages=[p for p in pages if p.document_version_id == v.id],
                )
                for v in versions
            ]
            observations = [FieldObservation.model_validate(o) for o in state["observations"]]
            fields, findings = reconcile(documents, observations, run.id)
            return {
                "documents": [d.model_dump(mode="json") for d in documents],
                "fields": [f.model_dump(mode="json") for f in fields],
                "findings": [f.model_dump(mode="json") for f in findings],
            }

        def retrieve(state):
            values = {
                f["field"]: f["value"]
                for f in state["fields"]
                if f["state"] in {"matching", "not_comparable"}
            }
            with self.factory() as session:
                chunks = list(
                    session.scalars(
                        select(PolicyChunk)
                        .join(PolicyVersion)
                        .join(RunPolicy, RunPolicy.policy_version_id == PolicyVersion.id)
                        .where(
                            RunPolicy.run_id == run.id,
                            PolicyVersion.service == values.get("requested_service"),
                            PolicyVersion.payer == values.get("payer"),
                            PolicyVersion.effective_from <= run.created_at.date(),
                        )
                    )
                )
                query = f"{values.get('requested_service', '')} {values.get('payer', '')} Required document Required field"
                lexical = rank_chunks(chunks, query)
                if not improved:
                    return {"retrieval": lexical}
                ranked = hybrid_rank(
                    query,
                    [
                        {"id": p["chunk_id"], "text": p["quote"], "bm25_score": p["score"]}
                        for p in lexical
                    ],
                )
                sources = {c.id: c for c in chunks}
                return {
                    "retrieval": [
                        {
                            "chunk_id": p["id"],
                            "policy_version_id": sources[p["id"]].policy_version_id,
                            "score": p["score"],
                            "quote": sources[p["id"]].quote,
                            "rank": p["rank"],
                        }
                        for p in ranked
                    ]
                }

        def validate_requirements(state):
            with self.factory() as session:
                policy = evaluate_policies(
                    session,
                    run_id=run.id,
                    documents=[DocumentResult.model_validate(d) for d in state["documents"]],
                    observations=[
                        FieldObservation.model_validate(o) for o in state["observations"]
                    ],
                    fields=[ReconciledField.model_validate(f) for f in state["fields"]],
                    as_of=run.created_at.date(),
                )
            policy["retrieval"] = state["retrieval"]
            return {"policy": policy, "findings": state["findings"] + policy["findings"]}

        def checkpoint(name, version, function):
            return lambda state: self.node(
                name, version, {"run_id": run.id}, lambda: function(state)
            )

        graph = build_graph(
            {
                "ingest": checkpoint(
                    "ingest",
                    snapshot["ingest"],
                    lambda _: {"document_version_ids": [v.id for v in versions]},
                ),
                "parse": parse_all,
                "classify": checkpoint(
                    "classify",
                    snapshot["classifier"],
                    lambda state: {
                        "pages": [
                            classify(PageArtifact.model_validate(p)).model_dump(mode="json")
                            for p in state["parsed"]
                        ]
                    },
                ),
                "extract": checkpoint("extract", snapshot["extractor"], extract_all),
                "validate_evidence": checkpoint(
                    "validate_evidence", snapshot["validate_evidence"], verify_all
                ),
                "reconcile": checkpoint("reconcile", snapshot["reconcile"], compare),
                "retrieve": checkpoint("retrieve", snapshot["retrieve"], retrieve),
                "validate_requirements": checkpoint(
                    "validate_requirements",
                    snapshot["validate_requirements"],
                    validate_requirements,
                ),
                "summarize": checkpoint(
                    "summarize",
                    snapshot["summarize"],
                    lambda state: {
                        "summary": f"{len(state['documents'])} documents reviewed with {len(state['observations'])} source-backed observations. {len(state['findings'])} findings need attention. Synthetic policy validation: {state['policy']['status']}. Human approval is required."
                        + (
                            " Retrieval scores are uncalibrated reranker logits, not probabilities."
                            if improved
                            else ""
                        )
                    },
                ),
                "await_review": checkpoint(
                    "await_review",
                    snapshot["await_review"],
                    lambda _: {"automatic_approval": False},
                ),
            }
        )
        state = graph.invoke({})
        return PacketResult(
            case_id=self.job.case_id,
            run_id=run.id,
            configuration=run.configuration,
            configuration_version=snapshot["version"],
            documents=state["documents"],
            observations=state["observations"],
            rejected_candidates=state["rejected_candidates"],
            fields=state["fields"],
            findings=state["findings"],
            summary=state["summary"],
            policy_validation=state["policy"]["status"],
            policy=state["policy"],
        )

    def publish(self, result: PacketResult):
        with self.factory() as session:
            session.execute(text("BEGIN IMMEDIATE"))
            job = require_lease(session, self.job.id, self.owner)
            case = session.get(ReferralCase, job.case_id)
            run = session.get(ExtractionRun, job.run_id)
            if case.current_run_id != job.run_id or case.revision != job.input_revision:
                job.status = "superseded"
                run.status = "superseded"
                session.commit()
                return
            for document in result.documents:
                session.add_all(
                    PageRecord(
                        id=f"{run.id}:{p.id}",
                        run_id=run.id,
                        document_version_id=document.version_id,
                        page_number=p.page_number,
                        payload=p.model_dump(mode="json"),
                    )
                    for p in document.pages
                )
            session.add_all(
                ObservationRecord(
                    id=o.id, run_id=run.id, field=o.field, payload=o.model_dump(mode="json")
                )
                for o in result.observations
            )
            session.add_all(
                FindingRecord(
                    id=f.id, run_id=run.id, category=f.category, payload=f.model_dump(mode="json")
                )
                for f in result.findings
            )
            run.result = result.model_dump(mode="json")
            run.status, run.completed_at = "completed", now()
            job.status, job.stage, job.completed_at = "completed", "await_review", now()
            job.lease_until, job.lease_owner = None, None
            for field_name, attribute in (
                ("patient_name", "patient_name"),
                ("requested_service", "service"),
            ):
                field = next((f for f in result.fields if f.field == field_name), None)
                value = next(
                    (
                        o.raw_value
                        for o in result.observations
                        if field
                        and field.value is not None
                        and o.field == field_name
                        and o.normalized_value == field.value
                    ),
                    None,
                )
                setattr(case, attribute, value)
            case.status, case.updated_at = "Needs review", now()
            session.add(
                AuditEvent(
                    case_id=case.id,
                    actor="Local worker",
                    action="processing.completed",
                    detail={
                        "run_id": run.id,
                        "revision": case.revision,
                        "observation_count": len(result.observations),
                        "finding_count": len(result.findings),
                        "policy_validation": result.policy_validation,
                        "configuration": result.configuration,
                        "configuration_version": result.configuration_version,
                        "config_hash": run.config_hash,
                    },
                )
            )
            session.commit()


def run_once(factory=None, owner: str | None = None) -> bool:
    factory = factory or session_factory()
    owner = owner or str(uuid4())
    job = claim(factory, owner)
    if not job:
        return False
    stop_heartbeat = threading.Event()

    def maintain_lease():
        while not stop_heartbeat.wait(15):
            try:
                heartbeat(factory, job.id, owner)
            except LeaseLost:
                return

    heartbeat_thread = threading.Thread(target=maintain_lease, daemon=True)
    heartbeat_thread.start()
    try:
        executor = Executor(factory, job, owner)
        result = executor.process()
        executor.publish(result)
    except LeaseLost:
        logger.warning("Job %s lost its lease; no result was published", job.id)
    except IngestionError as exc:
        fail(
            factory,
            job,
            owner,
            exc.code,
            str(exc),
            retryable=exc.code in {"parse_timeout", "parser_failure"},
        )
    except Exception as exc:
        logger.exception("Job %s failed", job.id)
        fail(factory, job, owner, "workflow", f"{type(exc).__name__}: {exc}", retryable=True)
    finally:
        stop_heartbeat.set()
        heartbeat_thread.join(timeout=2)
    return True


def main():
    parser = argparse.ArgumentParser(description="Local durable referral worker")
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    migrate()
    stopped = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stopped.set())
    signal.signal(signal.SIGINT, lambda *_: stopped.set())
    from app.evaluation.runner import advance_evaluations

    factory = session_factory()
    while not stopped.is_set():
        advanced = advance_evaluations(factory)
        worked = run_once(factory)
        advanced += advance_evaluations(factory)
        if args.once:
            break
        if not worked and not advanced:
            stopped.wait(1)


if __name__ == "__main__":
    main()
