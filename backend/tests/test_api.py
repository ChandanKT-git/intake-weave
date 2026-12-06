import os
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

import pytest
from conftest import write_pdf
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update

from app.core.config import settings
from app.database.models import (
    AuditEvent,
    Correction,
    ExtractionRun,
    Job,
    NodeArtifact,
    ObservationRecord,
    ReferralCase,
    TraceEvent,
    now,
)
from app.database.session import session_factory
from app.intelligence.providers import assets
from app.jobs.repository import LeaseLost, claim, heartbeat
from app.jobs.worker import Executor, run_once
from app.main import app


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "data_dir", tmp_path / "storage")
    with TestClient(app, base_url="http://localhost") as client:
        yield client


def upload(client, paths):
    response = client.post(
        "/api/cases",
        files=[("files", (p.name, p.read_bytes(), "application/pdf")) for p in paths],
        data={"synthetic_only": "true", "configuration": "baseline"},
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def detail(client, case_id):
    response = client.get(f"/api/cases/{case_id}")
    assert response.status_code == 200, response.text
    return response.json()


def complete(client, case_id):
    assert run_once()
    result = detail(client, case_id)
    assert result["job"]["status"] == "completed", result["job"]
    return result


def seed_policy(client):
    from pathlib import Path

    policy = Path(__file__).resolve().parents[2] / "data/synthetic_policies/SYN-ADMIN-001.txt"
    response = client.post(
        "/api/policies",
        files={"files": (policy.name, policy.read_bytes(), "text/plain")},
        data={"synthetic_only": "true"},
    )
    assert response.status_code == 201, response.text


def test_upload_worker_original_evidence_and_filters(client, packet_builder):
    paths = packet_builder()
    case_id = upload(client, paths)
    queued = detail(client, case_id)
    assert queued["case"]["status"] == "Processing"
    assert queued["result"] is None
    blocked = client.post(
        f"/api/cases/{case_id}/approve",
        json={"expected_revision": 1, "rationale": "I reviewed the case."},
    )
    assert blocked.status_code == 409
    result = complete(client, case_id)
    assert result["case"]["patient_name"] == "Synthetic Morgan Reed"
    assert result["case"]["status"] == "Needs review"
    assert result["readiness"]["policy_validation"] == "unverified"
    observation = result["result"]["observations"][0]
    evidence = observation["evidence"]
    original = client.get(f"/api/documents/{evidence['document_version_id']}/original")
    assert original.status_code == 200 and original.content.startswith(b"%PDF-")
    artifact = client.get(
        f"/api/documents/{evidence['document_version_id']}/pages/{evidence['page_number']}",
        params={"run_id": result["result"]["run_id"]},
    )
    assert artifact.status_code == 200
    assert artifact.json()["text"][evidence["start"] : evidence["end"]] == evidence["quote"]
    assert (
        client.get(
            f"/api/documents/{evidence['document_version_id']}/pages/1?run_id=wrong"
        ).status_code
        == 404
    )
    listed = client.get(
        "/api/cases?q=Morgan&status=Needs+review&sort=patient_name&order=asc"
    ).json()
    assert listed["total"] == 1 and listed["stats"]["needs_review"] == 1
    assert listed["stats"]["mean_processing_ms"] is not None
    assert client.get("/api/cases?q=nomatch").json()["total"] == 0
    assert client.get("/api/cases?status=Ready").json()["total"] == 0
    assert client.get("/api/cases?page_size=1000").status_code == 422
    assert client.get("/api/cases?sort=sql_injection").status_code == 422


def test_worker_duplicate_names_pin_original_version(client, packet_builder, tmp_path):
    paths = packet_builder()
    copy = tmp_path / "copy.pdf"
    copy.write_bytes(paths[0].read_bytes())
    case_id = upload(client, paths + [copy])
    original = complete(client, case_id)
    duplicated = next(d for d in original["result"]["documents"] if d["duplicate_names"])
    assert duplicated["duplicate_names"] == ["copy.pdf"]
    assert len(original["result"]["documents"]) == len(paths)
    replacement = tmp_path / "replacement.pdf"
    write_pdf(replacement, "Referral form", {"Patient name": "Synthetic Replacement"})
    response = client.post(
        f"/api/cases/{case_id}/documents",
        files=[("files", (replacement.name, replacement.read_bytes(), "application/pdf"))],
        data={
            "synthetic_only": "true",
            "expected_revision": 1,
            "replace_document_id": duplicated["id"],
        },
    )
    assert response.status_code == 200, response.text
    current = complete(client, case_id)
    assert all(not d["duplicate_names"] for d in current["result"]["documents"])
    historical = client.get(
        f"/api/cases/{case_id}", params={"run_id": original["result"]["run_id"]}
    ).json()
    assert historical["result"] == original["result"]


def test_imported_case_has_no_invented_processing_duration(client, packet_builder):
    from app.database.service import save_result
    from app.pipeline import process_packet

    paths = packet_builder()
    result = process_packet(paths, synthetic_acknowledged=True)
    with session_factory()() as session:
        save_result(session, result, paths)
        session.commit()
    assert client.get("/api/cases").json()["stats"]["mean_processing_ms"] is None


def test_corrections_preserve_original_and_stale_edits_fail(client, packet_builder):
    case_id = upload(
        client, packet_builder(overrides={"Insurance card": {"Member ID": "SYN-99999"}})
    )
    result = complete(client, case_id)
    observed = next(
        o
        for o in result["result"]["observations"]
        if o["field"] == "member_id" and o["raw_value"] == "SYN-81042"
    )
    payload = {
        "expected_revision": 1,
        "field": "member_id",
        "value": observed["raw_value"],
        "observation_id": observed["id"],
        "rationale": "The referral source was confirmed for this synthetic case.",
    }
    response = client.post(f"/api/cases/{case_id}/corrections", json=payload)
    assert response.status_code == 200, response.text
    updated = response.json()
    assert updated["case"]["revision"] == 2
    assert updated["corrections"][0]["verified"]
    assert updated["result"] == result["result"]
    assert updated["readiness"]["resolved_finding_ids"]
    assert client.post(f"/api/cases/{case_id}/corrections", json=payload).status_code == 409
    payload.update(expected_revision=2, value="SYN-UNSUPPORTED")
    unsupported = client.post(f"/api/cases/{case_id}/corrections", json=payload).json()
    assert not unsupported["corrections"][-1]["verified"]
    assert not unsupported["readiness"]["can_approve"]
    with session_factory()() as session:
        assert session.scalar(select(func.count()).select_from(Correction)) == 2
        assert session.get(ObservationRecord, observed["id"]).payload["raw_value"] == "SYN-81042"


def test_valid_finding_is_not_resolved_and_missing_cannot_be_dismissed(client, packet_builder):
    case_id = upload(client, packet_builder(omit=["Service order"]))
    result = complete(client, case_id)
    finding = next(f for f in result["result"]["findings"] if f["title"] == "Missing service order")
    payload = {
        "expected_revision": 1,
        "finding_id": finding["id"],
        "disposition": "valid",
        "rationale": "Confirmed the required order is not in the packet.",
    }
    response = client.post(f"/api/cases/{case_id}/reviews", json=payload)
    assert response.status_code == 200
    assert "Missing service order" in response.json()["readiness"]["blockers"]
    assert not response.json()["readiness"]["resolved_finding_ids"]
    payload.update(expected_revision=2, disposition="escalated")
    assert client.post(f"/api/cases/{case_id}/reviews", json=payload).status_code == 200
    with session_factory()() as session:
        reviews = session.scalars(
            select(AuditEvent)
            .where(AuditEvent.case_id == case_id, AuditEvent.action == "finding.reviewed")
        ).all()
    assert [
        (e.detail["previous_disposition"], e.detail["disposition"])
        for e in sorted(reviews, key=lambda e: e.detail["revision"])
    ] == [
        (None, "valid"),
        ("valid", "escalated"),
    ]
    payload.update(expected_revision=3, disposition="invalid")
    assert client.post(f"/api/cases/{case_id}/reviews", json=payload).status_code == 422


def test_explicit_approval_and_document_replacement_invalidates_it(
    client, packet_builder, tmp_path, monkeypatch
):
    seed_policy(client)
    case_id = upload(client, packet_builder())
    result = complete(client, case_id)
    assert result["readiness"]["can_approve"]
    assert result["case"]["status"] == "Needs review"
    approved = client.post(
        f"/api/cases/{case_id}/approve",
        json={
            "expected_revision": 1,
            "rationale": "Reviewed the synthetic sources and policy checks.",
        },
    )
    assert approved.status_code == 200
    assert approved.json()["case"]["status"] == "Ready"
    assert approved.json()["approvals"][0]["revision"] == 1
    original_run = result["result"]["run_id"]
    doc = next(d for d in result["documents"] if d["name"] == "insurance_card.pdf")
    replacement = write_pdf(
        tmp_path / "new_card.pdf",
        "Insurance card",
        {
            "Patient name": "Synthetic Morgan Reed",
            "Date of birth": "1984-07-16",
            "Member ID": "SYN-44444",
            "Payer": "Synthetic Horizon Health",
        },
    )
    replaced = client.post(
        f"/api/cases/{case_id}/documents",
        files={"files": (replacement.name, replacement.read_bytes(), "application/pdf")},
        data={"expected_revision": 1, "synthetic_only": "true", "replace_document_id": doc["id"]},
    )
    assert replaced.status_code == 200, replaced.text
    assert replaced.json()["case"]["revision"] == 2
    assert replaced.json()["case"]["status"] == "Processing"
    assert not replaced.json()["readiness"]["can_approve"]
    assert client.get(f"/api/documents/{doc['version_id']}/original").status_code == 200
    historical = client.get(f"/api/cases/{case_id}", params={"run_id": original_run}).json()
    assert historical["historical"]
    assert historical["result"] == result["result"]
    updated = complete(client, case_id)
    assert updated["case"]["status"] == "Needs review"
    assert any(f["category"] == "conflict" for f in updated["result"]["findings"])
    assert updated["approvals"][0]["revision"] != updated["case"]["revision"]
    denied = client.post(
        f"/api/cases/{case_id}/approve",
        json={"expected_revision": 2, "rationale": "Trying to skip a known conflict."},
    )
    assert denied.status_code == 409


def test_append_notes_and_retry_revision_safety(client, packet_builder):
    case_id = upload(client, packet_builder())
    result = complete(client, case_id)
    note = client.post(
        f"/api/cases/{case_id}/notes",
        json={"expected_revision": 1, "text": "Waiting for synthetic supporting evidence."},
    )
    assert note.status_code == 200
    assert note.json()["notes"][0]["text"].startswith("Waiting")
    retry = client.post(
        f"/api/cases/{case_id}/reprocess",
        json={"expected_revision": 1, "configuration": "baseline"},
    )
    assert retry.status_code == 200
    assert retry.json()["case"]["revision"] == 2
    assert retry.json()["case"]["current_run_id"] != result["case"]["current_run_id"]
    assert (
        client.post(f"/api/cases/{case_id}/reprocess", json={"expected_revision": 1}).status_code
        == 409
    )
    assert complete(client, case_id)["case"]["revision"] == 2


def test_input_origin_and_missing_models_fail_explicitly(
    client, packet_builder, monkeypatch, tmp_path
):
    # Isolated from this machine's provisioned models: an empty model root is "missing".
    monkeypatch.setattr(assets, "MODEL_ROOT", tmp_path)
    monkeypatch.setattr(assets, "OLLAMA_ROOT", tmp_path / "ollama")
    paths = packet_builder()
    files = [("files", (paths[0].name, paths[0].read_bytes(), "application/pdf"))]
    assert (
        client.post("/api/cases", files=files, data={"synthetic_only": "false"}).status_code == 422
    )
    assert (
        client.post(
            "/api/cases", files=files, data={"synthetic_only": "true", "configuration": "improved"}
        ).status_code
        == 409
    )
    assert (
        client.post(
            "/api/cases",
            files=files,
            data={"synthetic_only": "true"},
            headers={"Origin": "https://hostile.example"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/cases",
            files=files,
            data={"synthetic_only": "true"},
            headers={"Sec-Fetch-Site": "cross-site"},
        ).status_code
        == 403
    )
    assert client.get("/api/health", headers={"Host": "hostile.example"}).status_code == 400
    assert (
        client.post(
            "/api/cases",
            files={"files": ("fake.pdf", b"not a pdf", "application/pdf")},
            data={"synthetic_only": "true"},
        ).status_code
        == 422
    )
    assert client.get("/api/cases").json()["total"] == 0


def test_corrupt_file_records_failure_not_ready(client, tmp_path):
    corrupt = tmp_path / "broken.pdf"
    corrupt.write_bytes(b"%PDF-this is corrupt")
    case_id = upload(client, [corrupt])
    assert run_once()
    result = detail(client, case_id)
    assert result["case"]["status"] == "Failed"
    assert result["job"]["error_category"] == "invalid_pdf"
    assert not result["readiness"]["can_approve"]
    run_id = result["case"]["current_run_id"]
    trace = client.get(f"/api/runs/{run_id}").json()
    assert trace["nodes"][-1]["status"] == "failed"
    assert trace["measured_node_ms"] is not None
    assert trace["cached_nodes"] == ["ingest"]
    assert client.get(f"/api/runs?case_id={case_id}").json()["total"] == 1
    assert (
        client.post(f"/api/runs/{run_id}/retry", json={"expected_revision": 2}).status_code == 409
    )
    retried = client.post(f"/api/runs/{run_id}/retry", json={"expected_revision": 1})
    assert retried.status_code == 200, retried.text
    assert retried.json()["job"]["status"] == "queued"
    assert (
        client.post(f"/api/runs/{run_id}/retry", json={"expected_revision": 1}).status_code == 409
    )
    assert run_once()
    repeated = client.get(f"/api/runs/{run_id}").json()
    assert repeated["job"]["attempt"] == 2
    assert len([t for t in repeated["nodes"] if t["node"] == "ingest"]) == 1
    failures = client.get("/api/failures?category=ingestion").json()
    assert failures["total"] == 2
    assert all(f["run_id"] == run_id for f in failures["items"])
    assert client.get("/api/failures?category=extraction").json()["total"] == 0
    assert client.get("/api/failures?category=unknown").status_code == 422


def test_lease_recovery_reuses_checkpoint_without_duplicate_output(client, packet_builder):
    case_id = upload(client, packet_builder())
    factory = session_factory()
    job = claim(factory, "first-worker")
    executor = Executor(factory, job, "first-worker")
    executor.node("ingest", "immutable-originals-2", {}, lambda: {"document_version_ids": []})
    with factory() as session, session.begin():
        session.execute(
            update(Job).where(Job.id == job.id).values(lease_until=now() - timedelta(seconds=1))
        )
    with pytest.raises(LeaseLost):
        heartbeat(factory, job.id, "first-worker")
    assert run_once(factory, "recovery-worker")
    result = detail(client, case_id)
    assert result["job"]["status"] == "completed"
    assert result["job"]["attempt"] == 2
    with factory() as session:
        assert (
            session.scalar(
                select(func.count())
                .select_from(NodeArtifact)
                .where(NodeArtifact.run_id == job.run_id, NodeArtifact.node == "ingest")
            )
            == 1
        )
        assert (
            session.scalar(
                select(func.count())
                .select_from(TraceEvent)
                .where(TraceEvent.run_id == job.run_id, TraceEvent.node == "ingest")
            )
            == 1
        )
        assert session.scalar(select(func.count()).select_from(ObservationRecord)) == len(
            result["result"]["observations"]
        )


def test_process_crash_recovers_committed_artifact(client, packet_builder):
    case_id = upload(client, packet_builder())
    env = {**os.environ, "INTAKE_DATA_DIR": str(settings.data_dir)}
    backend = Path(__file__).resolve().parents[1]
    interrupted = subprocess.run(
        [
            sys.executable,
            "-c",
            "import os; from app.database.session import session_factory; "
            "from app.jobs.repository import claim; from app.jobs.worker import Executor; "
            "factory = session_factory(); job = claim(factory, 'crashing-worker'); "
            "Executor(factory, job, 'crashing-worker').node('ingest', 'immutable-originals-2', {}, "
            "lambda: {'document_version_ids': []}); os._exit(23)",
        ],
        cwd=backend,
        env=env,
        timeout=30,
        capture_output=True,
        text=True,
    )
    assert interrupted.returncode == 23, interrupted.stderr
    factory = session_factory()
    with factory() as session, session.begin():
        job = session.scalar(select(Job).where(Job.case_id == case_id))
        run_id = job.run_id
        artifact_id = session.scalar(select(NodeArtifact.id).where(NodeArtifact.run_id == run_id))
        assert artifact_id and job.status == "running"
        job.lease_until = now() - timedelta(seconds=1)
    recovered = subprocess.run(
        [sys.executable, "-c", "from app.jobs.worker import run_once; assert run_once()"],
        cwd=backend,
        env=env,
        timeout=60,
        capture_output=True,
        text=True,
    )
    assert recovered.returncode == 0, recovered.stderr
    result = detail(client, case_id)
    assert result["job"]["status"] == "completed"
    assert result["job"]["attempt"] == 2
    with factory() as session:
        artifacts = session.scalars(
            select(NodeArtifact.id).where(
                NodeArtifact.run_id == run_id, NodeArtifact.node == "ingest"
            )
        ).all()
        assert artifacts == [artifact_id]
        assert session.scalar(select(func.count()).select_from(ObservationRecord)) == len(
            result["result"]["observations"]
        )
    with TestClient(app, base_url="http://localhost") as restarted_api:
        assert detail(restarted_api, case_id)["result"] == result["result"]


def test_claim_marks_stale_run_terminal(client, packet_builder):
    case_id = upload(client, packet_builder())
    old_run = detail(client, case_id)["case"]["current_run_id"]
    newer = client.post(f"/api/cases/{case_id}/reprocess", json={"expected_revision": 1})
    assert newer.status_code == 200
    assert claim(session_factory(), "stale-claim") is None
    with session_factory()() as session:
        assert session.get(ExtractionRun, old_run).status == "superseded"
        assert session.scalar(select(Job).where(Job.run_id == old_run)).status == "superseded"
    assert complete(client, case_id)["case"]["current_run_id"] != old_run


def test_superseded_worker_cannot_publish_into_current_revision(client, packet_builder):
    case_id = upload(client, packet_builder())
    factory = session_factory()
    job = claim(factory, "older-worker")
    executor = Executor(factory, job, "older-worker")
    result = executor.process()
    newer = client.post(f"/api/cases/{case_id}/reprocess", json={"expected_revision": 1}).json()
    executor.publish(result)
    with factory() as session:
        assert session.get(Job, job.id).status == "superseded"
        assert session.get(ReferralCase, case_id).current_run_id == newer["case"]["current_run_id"]
        assert session.scalar(select(func.count()).select_from(ObservationRecord)) == 0
        assert (
            session.scalar(
                select(func.count())
                .select_from(AuditEvent)
                .where(AuditEvent.action == "processing.completed")
            )
            == 0
        )
    complete(client, case_id)


def test_evaluation_cases_are_read_only_and_excluded_from_queue(client, packet_builder):
    from app.database.models import EvaluationCase, EvaluationRun

    case_id = upload(client, packet_builder())
    result = complete(client, case_id)
    with session_factory()() as session, session.begin():
        evaluation = EvaluationRun(
            dataset="smoke-v1",
            dataset_hash="0" * 64,
            split="dev",
            configurations=["baseline"],
            total=1,
        )
        session.add(evaluation)
        session.flush()
        session.add(
            EvaluationCase(
                evaluation_id=evaluation.id,
                case_key="case-0001",
                configuration="baseline",
                case_id=case_id,
                run_id=result["case"]["current_run_id"],
            )
        )
        evaluation_id = evaluation.id
    queue = client.get("/api/cases").json()
    assert queue["total"] == queue["stats"]["total"] == 0
    assert queue["stats"]["mean_processing_ms"] is None
    assert queue["stats"]["common_findings"] == []
    assert queue["services"] == []
    frozen = detail(client, case_id)
    assert frozen["evaluation_id"] == evaluation_id
    assert not frozen["readiness"]["can_approve"]
    for endpoint, body in (
        ("notes", {"text": "Do not alter benchmark evidence"}),
        ("reprocess", {"configuration": "baseline"}),
        ("approve", {"rationale": "No evaluation approval allowed"}),
    ):
        response = client.post(
            f"/api/cases/{case_id}/{endpoint}", json={"expected_revision": 1, **body}
        )
        assert response.status_code == 409
        assert "read-only" in response.json()["detail"]
