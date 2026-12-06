import hashlib
import inspect
import json
import os
from pathlib import Path
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update

from app.core.config import settings
from app.database.models import (
    AuditEvent,
    DocumentVersion,
    ExtractionRun,
    Job,
    NodeArtifact,
    PolicyChunk,
    ReferralCase,
    RunPolicy,
    TraceEvent,
    now,
)
from app.database.session import session_factory
from app.ingestion.parser import IngestionError, parse_file
from app.intelligence.providers import assets
from app.intelligence.providers.local import CandidateResponse, validate_candidates
from app.jobs import repository, worker
from app.main import app, health
from app.retrieval.bm25 import rank_chunks


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "data_dir", tmp_path / "storage")
    monkeypatch.setattr(assets, "availability", Mock(return_value={"verified": True}))
    monkeypatch.setattr(worker, "parse_bounded", Mock(side_effect=parse_file))
    with TestClient(app, base_url="http://localhost") as client:
        yield client


def upload(client, paths, configuration="improved"):
    response = client.post(
        "/api/cases",
        files=[("files", (p.name, p.read_bytes(), "application/pdf")) for p in paths],
        data={"synthetic_only": "true", "configuration": configuration},
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def add_policy(
    client,
    key,
    service="Cardiology consultation",
    payer="Synthetic Horizon Health",
    effective="2025-01-01",
):
    source = (
        f"Synthetic demo only\nID: {key}\nVersion: 1.0\nService: {service}\n"
        f"Payer: {payer}\nEffective from: {effective}\nRequired field: payer\n"
    )
    response = client.post(
        "/api/policies",
        files={"files": (f"{key}.txt", source.encode(), "text/plain")},
        data={"synthetic_only": "true"},
    )
    assert response.status_code == 201, response.text


@pytest.fixture
def adapters(monkeypatch):
    def ocr(path, version_id, pages, expected_hash):
        assert isinstance(path, Path)
        assert hashlib.sha256(path.read_bytes()).hexdigest() == expected_hash
        assert all(p.document_version_id == version_id for p in pages)
        return [p.model_copy(update={"method": "ocr"}) for p in pages]

    def local(page, name, run_id):
        assert page.method == "ocr"
        fields = {
            "Patient name": "patient_name",
            "Payer": "payer",
            "Requested service": "requested_service",
        }
        candidates = []
        for line in page.text.splitlines():
            label, separator, value = line.partition(": ")
            if separator and label in fields:
                candidates.append({"field": fields[label], "raw_value": value, "exact_quote": line})
            # The title carries no rule label, so it stands for a model-only candidate.
            elif line == "Referral form":
                candidates.append({"field": "clinical_indication", "raw_value": line, "exact_quote": line})
        return validate_candidates(CandidateResponse(candidates=candidates), page, name, run_id)

    def hybrid(query, chunks):
        assert query
        return [
            {
                **chunk,
                "text": "Adapter text must not replace the original quote",
                "score": -2.5,
                "rank": rank,
            }
            for rank, chunk in enumerate(reversed(chunks), 1)
        ]

    mocks = {
        "ocr_bounded": Mock(side_effect=ocr),
        "extract_local": Mock(side_effect=local),
        "hybrid_rank": Mock(side_effect=hybrid),
    }
    for name, mock in mocks.items():
        monkeypatch.setattr(worker, name, mock)
    return mocks


def test_improved_wiring_source_linkage_filters_and_durable_checkpoints(
    client, packet_builder, adapters
):
    add_policy(client, "SYN-APPLICABLE")
    add_policy(client, "SYN-WRONG-SERVICE", service="Neurology consultation")
    add_policy(client, "SYN-WRONG-PAYER", payer="Other synthetic payer")
    add_policy(client, "SYN-FUTURE", effective="2099-01-01")
    case_id = upload(client, packet_builder())
    add_policy(client, "SYN-LATE-UPLOAD")
    factory = session_factory()
    job = repository.claim(factory, "test-owner")
    executor = worker.Executor(factory, job, "test-owner")
    result = executor.process()
    assert result.configuration == "improved"
    assert result.configuration_version == "improved-1"
    assert "uncalibrated reranker logits, not probabilities" in result.summary
    assert result.observations
    assert all(o.evidence.verified and o.evidence.document_name for o in result.observations)
    assert all(o.method.endswith(":label-rule") or ":local-llm:" in o.method for o in result.observations)
    # Values the label rule also found keep their rule provenance and appear once.
    spans = [(o.field, o.raw_value, o.evidence.page_id, o.evidence.start) for o in result.observations]
    assert len(spans) == len(set(spans))
    model_only = [o for o in result.observations if ":local-llm:" in o.method]
    assert [(o.field, o.raw_value) for o in model_only] == [("clinical_indication", "Referral form")]
    with factory() as session:
        extract_trace = session.scalar(
            select(TraceEvent).where(
                TraceEvent.run_id == job.run_id, TraceEvent.node == "extract"
            )
        )
    # The trace shows what the real model adapter contributed, including duplicates.
    assert extract_trace.outputs["model_candidates_validated"] > 1
    assert extract_trace.outputs["model_candidates_new"] == 1
    assert adapters["ocr_bounded"].call_count == 4
    assert adapters["extract_local"].call_count == 4
    assert adapters["hybrid_rank"].call_count == 1
    query, candidates = adapters["hybrid_rank"].call_args.args
    with factory() as session:
        chunks = list(session.scalars(select(PolicyChunk)))
        applicable_version = next(
            c.policy_version_id for c in chunks if c.quote == "ID: SYN-APPLICABLE"
        )
        applicable = [c for c in chunks if c.policy_version_id == applicable_version]
        expected = rank_chunks(applicable, query)
        assert candidates == [
            {"id": p["chunk_id"], "text": p["quote"], "bm25_score": p["score"]} for p in expected
        ]
        assert candidates
        assert result.policy.retrieval[0].chunk_id == candidates[-1]["id"]
        for passage in result.policy.retrieval:
            chunk = session.get(PolicyChunk, passage.chunk_id)
            assert passage.quote == chunk.quote
            assert passage.policy_version_id == chunk.policy_version_id
            assert passage.score == -2.5
            assert session.scalar(
                select(RunPolicy).where(
                    RunPolicy.run_id == job.run_id,
                    RunPolicy.policy_version_id == passage.policy_version_id,
                )
            )
        artifacts = list(
            session.scalars(select(NodeArtifact).where(NodeArtifact.run_id == job.run_id))
        )
        for version in session.scalars(select(DocumentVersion)):
            assert {f"parse:{version.id}", f"ocr:{version.id}"} <= {a.node for a in artifacts}
        assert all(
            a.config_hash == session.get(ExtractionRun, job.run_id).config_hash for a in artifacts
        )
    # A fresh executor resumes the durable parse and OCR artifacts without inference.
    resumed = worker.Executor(factory, job, "test-owner").process()
    assert resumed == result
    worker.parse_bounded.assert_called()
    assert worker.parse_bounded.call_count == 4
    assert adapters["ocr_bounded"].call_count == 4
    assert adapters["extract_local"].call_count == 4
    assert adapters["hybrid_rank"].call_count == 1
    executor.publish(result)
    detail = client.get(f"/api/cases/{case_id}").json()
    assert detail["job"]["status"] == "completed"
    assert detail["result"]["configuration"] == "improved"


@pytest.mark.parametrize("configuration", ["baseline", "improved"])
def test_snapshots_hashes_and_audit_pin_versions(client, packet_builder, configuration):
    case_id = upload(client, packet_builder()[:1], configuration)
    with session_factory()() as session:
        case = session.get(ReferralCase, case_id)
        run = session.get(ExtractionRun, case.current_run_id)
        event = session.scalar(select(AuditEvent).where(AuditEvent.action == "processing.queued"))
        snapshot = event.detail["configuration"]
        assert snapshot == json.loads(json.dumps(repository.CONFIGURATIONS[configuration]))
        assert (
            run.config_hash
            == repository.configuration_hash(snapshot)
            == event.detail["config_hash"]
        )
        assert event.detail["configuration_name"] == configuration
        assert snapshot["graph"] and snapshot["graph_stages"] and snapshot["parser"]
        assert snapshot["normalizer"] and snapshot["validate_requirements"]
        if configuration == "improved":
            assert snapshot["adapter_version"] == assets.ADAPTER_VERSION
            assert snapshot["expected_versions"] == assets.EXPECTED_VERSIONS
            assert snapshot["snapshots"] == json.loads(json.dumps(assets.SNAPSHOTS))
            assert snapshot["llm_name"] == assets.LLM_NAME
            assert snapshot["llm_digest"] == assets.LLM_DIGEST
            assert snapshot["ollama_version"] == assets.OLLAMA_VERSION
            for key in (
                "adapter_version",
                "expected_versions",
                "snapshots",
                "llm_name",
                "llm_digest",
                "graph",
                "parser",
                "normalizer",
            ):
                assert (
                    repository.configuration_hash({**snapshot, key: "changed"}) != run.config_hash
                )


def test_baseline_never_invokes_improved_adapters(client, packet_builder, monkeypatch):
    forbidden = Mock(side_effect=AssertionError("Baseline invoked a local model adapter"))
    for name in ("ocr_bounded", "extract_local", "hybrid_rank"):
        monkeypatch.setattr(worker, name, forbidden)
    monkeypatch.setattr(assets, "availability", forbidden)
    case_id = upload(client, packet_builder(), "baseline")
    assert worker.run_once()
    detail = client.get(f"/api/cases/{case_id}").json()
    assert detail["job"]["status"] == "completed", detail["job"]
    assert detail["result"]["configuration"] == "baseline"
    assert detail["result"]["configuration_version"] == "baseline-2"
    assert detail["result"]["observations"]
    forbidden.assert_not_called()


def test_unverified_configuration_is_rejected_by_api_and_enqueue(
    client, packet_builder, monkeypatch
):
    monkeypatch.setattr(
        assets, "availability", Mock(return_value={"verified": False, "provisioned": True})
    )
    path = packet_builder()[0]
    response = client.post(
        "/api/cases",
        files={"files": (path.name, path.read_bytes(), "application/pdf")},
        data={"synthetic_only": "true", "configuration": "improved"},
    )
    assert response.status_code == 409
    assert "unavailable" in response.json()["detail"]
    case_id = upload(client, [path], "baseline")
    response = client.post(
        f"/api/cases/{case_id}/reprocess",
        json={"expected_revision": 1, "configuration": "improved"},
    )
    assert response.status_code == 409
    with session_factory()() as session:
        case = session.get(ReferralCase, case_id)
        assert case.revision == 1
        with pytest.raises(ValueError, match="provisioned and verified"):
            repository.enqueue(session, case, "improved")
        assert session.scalar(select(func.count()).select_from(ExtractionRun)) == 1
        assert session.scalar(select(func.count()).select_from(Job)) == 1


def test_worker_rechecks_availability_without_fallback(
    client, packet_builder, monkeypatch, adapters
):
    case_id = upload(client, packet_builder()[:1])
    monkeypatch.setattr(assets, "availability", Mock(return_value={"verified": False}))
    assert worker.run_once()
    detail = client.get(f"/api/cases/{case_id}").json()
    assert detail["job"]["status"] == "failed"
    assert detail["job"]["error_category"] == "configuration_unavailable"
    assert detail["result"] is None
    worker.parse_bounded.assert_not_called()
    assert not any(mock.called for mock in adapters.values())


@pytest.mark.parametrize("configuration", ["baseline", "improved"])
def test_changed_config_cannot_resume_or_mutate_checkpoints(
    client, packet_builder, monkeypatch, adapters, configuration
):
    # Queue with the old snapshot, as an in-progress run from a previous deployment.
    current = repository.CONFIGURATIONS[configuration]
    legacy = {
        "version": "baseline-1",
        "parser": "digital-1",
        "extractor": "label-fields-1",
        "normalizer": "conservative-1",
    }
    with monkeypatch.context() as patch:
        patch.setitem(repository.CONFIGURATIONS, configuration, legacy)
        case_id = upload(client, packet_builder()[:1], configuration)
    assert repository.CONFIGURATIONS[configuration] == current
    factory = session_factory()
    with factory() as session, session.begin():
        run = session.scalar(select(ExtractionRun))
        old_hash = run.config_hash
        session.add(
            NodeArtifact(
                run_id=run.id,
                node="ingest",
                config_hash=old_hash,
                input_revision=1,
                payload={"old": "checkpoint"},
            )
        )
    assert worker.run_once(factory)
    detail = client.get(f"/api/cases/{case_id}").json()
    assert detail["job"]["status"] == "failed"
    assert detail["job"]["error_category"] == "configuration_changed"
    assert "Reprocess" in detail["job"]["error"]
    worker.parse_bounded.assert_not_called()
    with factory() as session:
        assert session.scalar(select(ExtractionRun)).config_hash == old_hash
        assert session.scalar(select(NodeArtifact)).payload == {"old": "checkpoint"}
        assert session.scalar(select(func.count()).select_from(NodeArtifact)) == 1
        assert session.scalar(select(func.count()).select_from(TraceEvent)) == 0


@pytest.mark.parametrize(
    "adapter, code",
    [
        ("ocr_bounded", "ocr_failure"),
        ("extract_local", "model_response"),
        ("hybrid_rank", "model_unavailable"),
    ],
)
def test_adapter_errors_fail_the_job_without_publishing(
    client, packet_builder, adapters, adapter, code
):
    case_id = upload(client, packet_builder()[:1])
    adapters[adapter].side_effect = IngestionError(code, "Genuine adapter failure")
    assert worker.run_once()
    detail = client.get(f"/api/cases/{case_id}").json()
    assert detail["job"]["status"] == "failed"
    assert detail["job"]["error_category"] == code
    assert detail["job"]["error"] == "Genuine adapter failure"
    assert detail["result"] is None


def test_model_results_are_additive_to_label_rules(client, packet_builder, adapters):
    case_id = upload(client, packet_builder()[:1])
    adapters["extract_local"].side_effect = None
    adapters["extract_local"].return_value = ([], [])
    assert worker.run_once()
    detail = client.get(f"/api/cases/{case_id}").json()
    assert detail["job"]["status"] == "completed"
    observations = detail["result"]["observations"]
    assert observations and all(o["method"] == "ocr:label-rule" for o in observations)
    assert detail["result"]["rejected_candidates"] == []


def test_rejected_model_candidates_remain_rejected(client, packet_builder, adapters):
    def local(page, name, run_id):
        response = CandidateResponse(
            candidates=[
                {
                    "field": "patient_name",
                    "raw_value": "Invented patient",
                    "exact_quote": "This quote is not in the document",
                }
            ]
        )
        return validate_candidates(response, page, name, run_id)

    adapters["extract_local"].side_effect = local
    case_id = upload(client, packet_builder()[:1])
    assert worker.run_once()
    detail = client.get(f"/api/cases/{case_id}").json()
    assert detail["job"]["status"] == "completed"
    result = detail["result"]
    assert not any(o["raw_value"] == "Invented patient" for o in result["observations"])
    rejected = result["rejected_candidates"]
    assert len(rejected) == 1
    assert rejected[0]["reason"] == "The exact quote is absent from the source page."
    assert rejected[0]["document_version_id"] == result["documents"][0]["version_id"]


def test_retry_reuses_separate_ocr_checkpoint_after_extraction_failure(
    client, packet_builder, adapters
):
    case_id = upload(client, packet_builder()[:1])
    local = adapters["extract_local"].side_effect
    adapters["extract_local"].side_effect = RuntimeError("Transient workflow interruption")
    assert worker.run_once()
    assert client.get(f"/api/cases/{case_id}").json()["job"]["status"] == "queued"
    with session_factory()() as session, session.begin():
        session.execute(update(Job).values(available_at=now()))
    adapters["extract_local"].side_effect = local
    assert worker.run_once()
    detail = client.get(f"/api/cases/{case_id}").json()
    assert detail["job"]["status"] == "completed"
    assert worker.parse_bounded.call_count == 1
    assert adapters["ocr_bounded"].call_count == 1
    assert adapters["extract_local"].call_count == 2


@pytest.mark.parametrize("verified", [False, True])
def test_health_uses_verification_without_inference(client, monkeypatch, verified):
    from app.intelligence.providers import local

    marker_check = Mock(return_value={"verified": verified})
    forbidden = Mock(side_effect=AssertionError("Health attempted model inference"))
    monkeypatch.setattr(assets, "availability", marker_check)
    monkeypatch.setattr(local, "_generate", forbidden)
    monkeypatch.setattr(local, "verify_runtime", forbidden)
    assert not inspect.iscoroutinefunction(health)
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json()["configurations"]["baseline"] == "available"
    assert response.json()["configurations"]["improved"].startswith(
        "available" if verified else "unavailable"
    )
    marker_check.assert_called_once_with()
    forbidden.assert_not_called()


@pytest.mark.skipif(
    os.environ.get("INTAKE_REAL_MODEL_TESTS") != "1",
    reason="Explicit real-model workflow acceptance; provision, serve and verify models first",
)
@pytest.mark.parametrize("mixed_scan", [False, True], ids=["digital", "mixed-scan"])
def test_real_improved_packet_evidence(tmp_path, monkeypatch, packet_builder, mixed_scan):
    import pymupdf

    from app.core.contracts import PacketResult
    from app.intelligence.evidence import validate_evidence

    state = assets.availability()
    assert state["verified"], "Run make models-verify before real workflow acceptance."
    monkeypatch.setattr(settings, "data_dir", tmp_path / "storage")
    paths = packet_builder()
    if mixed_scan:
        mixed_path = tmp_path / "mixed_referral.pdf"
        with pymupdf.open(paths[0]) as referral, pymupdf.open(paths[2]) as card:
            pixels = card[0].get_pixmap(matrix=pymupdf.Matrix(2, 2), alpha=False)
            page = referral.new_page(width=card[0].rect.width, height=card[0].rect.height)
            page.insert_image(page.rect, stream=pixels.tobytes("png"))
            referral.save(mixed_path)
        paths = [mixed_path, paths[1], paths[3]]
    with TestClient(app, base_url="http://localhost") as real_client:
        add_policy(real_client, "SYN-REAL-INFERENCE")
        case_id = upload(real_client, paths)
        assert worker.run_once()
        detail = real_client.get(f"/api/cases/{case_id}").json()
        (tmp_path / "real-workflow-result.json").write_text(json.dumps(detail, indent=2))
        assert detail["job"]["status"] == "completed", detail["job"]
        assert detail["case"]["status"] == "Needs review"
        result = PacketResult.model_validate(detail["result"])
        assert result.configuration == "improved" and not result.ready
        pages = {page.id: page for document in result.documents for page in document.pages}
        expected_methods = {"digital", "ocr"} if mixed_scan else {"digital"}
        assert {page.method for page in pages.values()} == expected_methods
        assert result.observations
        for observation in result.observations:
            assert observation.evidence.verified
            validate_evidence(
                observation.evidence, observation.raw_value, pages[observation.evidence.page_id]
            )
        members = [
            o for o in result.observations if o.field == "member_id" and o.raw_value == "SYN-81042"
        ]
        assert {pages[o.evidence.page_id].method for o in members} == expected_methods
        if mixed_scan:
            scanned = next(o for o in members if pages[o.evidence.page_id].method == "ocr")
            assert scanned.evidence.page_number == 2 and scanned.evidence.boxes
        assert result.policy and result.policy.status == "completed"
        assert result.policy.retrieval
        run_id = detail["case"]["current_run_id"]
        trace = real_client.get(f"/api/runs/{run_id}").json()
        assert trace["nodes"] and all(node["status"] == "completed" for node in trace["nodes"])
        assert {node["node"].split(":")[0] for node in trace["nodes"]} >= {
            "parse",
            "ocr",
            "extract",
            "retrieve",
        }
        # Real inference: the model returned candidates that passed source validation. Where the
        # label rule found the same text first, the observation keeps its rule provenance.
        extract_trace = next(node for node in trace["nodes"] if node["node"] == "extract")
        assert extract_trace["outputs"]["model_candidates_validated"] > 0, extract_trace["outputs"]
        assert real_client.get(f"/api/cases/{case_id}").json()["result"] == detail["result"]
