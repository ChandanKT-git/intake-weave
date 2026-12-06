import hashlib
import importlib.util
import json
from copy import deepcopy
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import write_pdf
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError

from app.api.evaluations import router
from app.core.config import settings
from app.database.models import (
    AuditEvent,
    DocumentVersion,
    EvaluationCase,
    EvaluationResult,
    EvaluationRun,
    ExtractionRun,
    Job,
    ReferralCase,
    RunPolicy,
    TraceEvent,
    now,
)
from app.database.service import migrate
from app.database.session import get_session, session_factory
from app.evaluation import runner
from app.evaluation.datasets import inventory_hash
from app.jobs.worker import run_once
from app.retrieval.service import import_policy


@pytest.fixture
def evaluation_env(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "data_dir", tmp_path / "storage")
    root = tmp_path / "tiny"
    (root / "evaluation").mkdir(parents=True)
    fields = {
        "Patient name": "Synthetic Runner",
        "Payer": "Synthetic Horizon Health",
        "Requested service": "Cardiology consultation",
    }
    source = write_pdf(root / "referral.pdf", "Referral form", fields)
    copy = root / "copy.pdf"
    copy.write_bytes(source.read_bytes())
    policy = root / "policy.txt"
    policy.write_text(
        "Synthetic demo only\nID: SYN-RUNNER-001\nVersion: 1.0\n"
        "Service: Cardiology consultation\nPayer: Synthetic Horizon Health\n"
        "Effective from: 2025-01-01\nRequired document: referral_form\n"
        "Required field: patient_name\n"
    )
    files = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (source, copy, policy)}
    labels = {
        key.lower().replace(" ", "_"): {
            "page": 1,
            "raw_value": value,
            "value": value,
            "evidence_quote": f"{key}: {value}",
        }
        for key, value in fields.items()
    }
    document = {
        "document_id": "authored-doc",
        "path": source.name,
        "sha256": files[source.name],
        "document_type": "referral_form",
        "expected_document_types": ["referral_form"],
        "pages": [{"page": 1, "document_type": "referral_form", "fields": labels}],
        "duplicate_of": None,
    }
    duplicate = {
        **deepcopy(document),
        "document_id": "authored-copy",
        "path": copy.name,
        "duplicate_of": document["document_id"],
    }
    manifest = {
        "schema_version": 1,
        "count": 1,
        "label_provenance": "Independent test authoring",
        "files": files,
        "dataset_hash": inventory_hash(files),
        "policies": [{"policy_id": "SYN-RUNNER-001", "path": policy.name}],
        "cases": [
            {
                "case_id": "authored-case",
                "case_key": "tiny-train",
                "split": "train",
                "patient_id": "tiny-patient",
                "template_family": "tiny-template",
                "documents": [document, duplicate],
                "expected_fields": {key: value["value"] for key, value in labels.items()},
                "expected_findings": [
                    {"type": "duplicate_document", "document_type": "referral_form"}
                ],
                "relevant_policy_ids": ["SYN-RUNNER-001"],
            }
        ],
    }
    path = root / "evaluation/manifest.json"
    path.write_text(json.dumps(manifest))
    monkeypatch.setitem(runner.DATASETS, "smoke-v1", path)
    migrate()
    factory = session_factory()
    with factory() as session, session.begin():
        import_policy(session, policy.read_bytes(), policy.name, True)
    app = FastAPI()
    app.include_router(router, prefix="/api")

    def sessions():
        with factory() as session:
            yield session

    app.dependency_overrides[get_session] = sessions
    with TestClient(app) as client:
        yield SimpleNamespace(
            factory=factory, client=client, path=path, manifest=manifest, policy=policy
        )


def enqueue(env, configurations=None):
    with env.factory() as session:
        return runner.enqueue_evaluation(
            session,
            dataset="smoke-v1",
            split="train",
            configurations=configurations or ["baseline"],
        ).id


def count(session, model):
    return session.scalar(select(func.count()).select_from(model))


def test_baseline_durable_reentry_real_worker_and_report(evaluation_env, monkeypatch):
    env = evaluation_env
    evaluation_id = enqueue(env)
    with env.factory() as session:
        evaluation = session.get(EvaluationRun, evaluation_id)
        assert evaluation.dataset_hash == hashlib.sha256(env.path.read_bytes()).hexdigest()
        assert evaluation.dataset_hash != env.manifest["dataset_hash"]
        assert count(session, Job) == 0
    assert runner.advance_evaluations(env.factory) == 1
    with monkeypatch.context() as context:
        context.setattr(
            runner, "load_dataset", lambda *a, **k: pytest.fail("Rehashed waiting dataset")
        )
        assert runner.advance_evaluations(env.factory) == 0
        assert runner.advance_evaluations(env.factory) == 0
    with env.factory() as session:
        mapping = session.scalar(select(EvaluationCase))
        frozen_run_id = mapping.run_id
        assert count(session, EvaluationCase) == count(session, Job) == 1
        assert count(session, DocumentVersion) == 1
        assert count(session, EvaluationResult) == 0
        upload = session.scalar(select(AuditEvent).where(AuditEvent.action == "packet.uploaded"))
        assert upload.detail["duplicate_names"] == ["copy.pdf"]
        run = session.get(ExtractionRun, mapping.run_id)
        assert "expected_fields" not in json.dumps(run.__dict__, default=str)
    assert run_once(env.factory)
    assert runner.advance_evaluations(env.factory) == 1
    response = env.client.get(f"/api/evaluations/{evaluation_id}")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "completed"
    assert body["progress"]["terminal"] == body["progress"]["mapped"] == 1
    report = body["report"]["configurations"]["baseline"]
    metrics = report["metrics"]
    for name in (
        "task_completion_rate",
        "correction_rate",
        "escalation_rate",
        "unsupported_claim_rate",
    ):
        assert metrics[name]["status"] == "N/A"
        assert metrics[name]["denominator"] == 0
        assert metrics[name]["value"] is None
    assert metrics["mismatches"]["recall"]["value"] == 1
    assert metrics["fields"]["accuracy"]["denominator"] >= 3
    assert metrics["retrieval"]["recall_at_k"]["value"] == 1
    assert metrics["latency"]["mean_ms"]["value"] >= 0
    row = report["cases"][0]
    assert row["case_id"] == "authored-case" and row["case_key"] == "tiny-train"
    assert row["run_id"] == frozen_run_id
    assert row["runtime_case_id"] != row["case_id"]
    assert row["duplicate_names"] == ["copy.pdf"]
    assert row["retrieval"]["ranked_policy_ids"] == ["SYN-RUNNER-001"]
    assert row["config_hash"] == runner.configuration_hash(row["configuration_snapshot"])
    assert all(attempt["trace_id"] for attempt in row["attempts"])
    assert "excludes initial queue" in row["latency_scope"]
    with env.factory() as session:
        assert session.get(ExtractionRun, frozen_run_id).result["case_id"] == row["runtime_case_id"]
        assert session.scalar(select(EvaluationResult)).report == row
    assert runner.advance_evaluations(env.factory) == 0
    assert not run_once(env.factory)
    assert env.client.get(f"/api/evaluations/{evaluation_id}").json() == body
    exported = env.client.get(f"/api/evaluations/{evaluation_id}/export")
    assert exported.json() == body
    assert "attachment" in exported.headers["content-disposition"]
    with env.factory() as session:
        assert count(session, EvaluationResult) == 1
        with pytest.raises(IntegrityError, match="frozen"):
            session.execute(
                text("UPDATE evaluation_runs SET status='queued' WHERE id=:id"),
                {"id": evaluation_id},
            )


@pytest.mark.parametrize("when", ["queued", "running"])
def test_manifest_tampering_refused_at_initialization_and_finalization(evaluation_env, when):
    env = evaluation_env
    evaluation_id = enqueue(env)
    if when == "running":
        runner.advance_evaluations(env.factory)
        assert run_once(env.factory)
    changed = deepcopy(env.manifest)
    changed["cases"][0]["expected_fields"]["patient_name"] = "Tampered label"
    env.path.write_text(json.dumps(changed))
    runner.advance_evaluations(env.factory)
    with env.factory() as session:
        evaluation = session.get(EvaluationRun, evaluation_id)
        assert evaluation.status == "failed"
        assert "Manifest hash mismatch" in evaluation.error
        assert "enqueue a new evaluation" in evaluation.error
        assert evaluation.report is None and count(session, EvaluationResult) == 0
        if when == "queued":
            assert count(session, EvaluationCase) == count(session, Job) == 0
    assert runner.advance_evaluations(env.factory) == 0


def test_unavailable_improved_and_api_validation(evaluation_env, monkeypatch):
    env = evaluation_env
    monkeypatch.setattr(runner.assets, "availability", lambda: {"verified": False})
    base = {"dataset": "smoke-v1", "split": "train", "configurations": ["baseline"]}
    for invalid in (
        {**base, "dataset": "/tmp/private.json"},
        {key: value for key, value in base.items() if key != "split"},
        {**base, "split": "automatic"},
        {**base, "configurations": []},
        {**base, "configurations": ["baseline", "baseline"]},
        {**base, "configurations": ["unknown"]},
        {**base, "manifest_path": "/tmp/private.json"},
    ):
        response = env.client.post("/api/evaluations", json=invalid)
        assert response.status_code == 422, response.text
    response = env.client.post("/api/evaluations", json={**base, "configurations": ["improved"]})
    assert response.status_code == 409 and "verify" in response.text
    with env.factory() as session:
        assert count(session, EvaluationRun) == count(session, Job) == 0
    response = env.client.post("/api/evaluations", json=base)
    assert response.status_code == 202, response.text
    assert response.json()["progress"]["mapped"] == 0
    assert env.client.post("/api/evaluations", json=base).status_code == 409
    listing = env.client.get("/api/evaluations").json()
    assert listing["total"] == 1 and len(listing["items"]) == 1
    assert "report" not in listing["items"][0]
    assert env.client.get("/api/evaluations/missing").status_code == 404
    assert env.client.get("/api/evaluations/missing/export").status_code == 404


def test_setup_requires_exact_active_policy_hashes(evaluation_env):
    env = evaluation_env
    with env.factory() as session, session.begin():
        import_policy(session, env.policy.read_bytes() + b"Changed policy.\n", "policy.txt", True)
    evaluation_id = enqueue(env)
    runner.advance_evaluations(env.factory)
    with env.factory() as session:
        evaluation = session.get(EvaluationRun, evaluation_id)
        assert evaluation.status == "failed"
        assert "Active synthetic policies" in evaluation.error
        assert "/api/policies" in evaluation.error
        assert (
            count(session, EvaluationCase)
            == count(session, ReferralCase)
            == count(session, Job)
            == 0
        )


def test_setup_rollback_removes_only_new_originals(evaluation_env, monkeypatch):
    env = evaluation_env
    preserved = settings.data_dir / "originals/existing.pdf"
    preserved.parent.mkdir()
    preserved.write_bytes(b"existing")
    monkeypatch.setattr(runner.assets, "availability", lambda: {"verified": True})
    evaluation_id = enqueue(env, ["baseline", "improved"])
    real_enqueue = runner.enqueue
    calls = []

    def fail_enqueue(*args):
        calls.append(True)
        if len(calls) == 2:
            raise RuntimeError("simulated setup failure after first job and second upload")
        return real_enqueue(*args)

    monkeypatch.setattr(runner, "enqueue", fail_enqueue)
    runner.advance_evaluations(env.factory)
    with env.factory() as session:
        assert session.get(EvaluationRun, evaluation_id).status == "failed"
        for model in (Job, ExtractionRun, ReferralCase, EvaluationCase, DocumentVersion):
            assert count(session, model) == 0
    assert list(preserved.parent.iterdir()) == [preserved]
    assert preserved.read_bytes() == b"existing"
    assert list((settings.data_dir / "policies").iterdir())


def test_both_configurations_freeze_same_policies_without_inference(evaluation_env, monkeypatch):
    env = evaluation_env
    monkeypatch.setattr(runner.assets, "availability", lambda: {"verified": True})
    evaluation_id = enqueue(env, ["baseline", "improved"])
    runner.advance_evaluations(env.factory)
    with env.factory() as session, session.begin():
        mappings = session.scalars(select(EvaluationCase)).all()
        assert len(mappings) == 2 and len({m.case_id for m in mappings}) == 2
        assert len({m.run_id for m in mappings}) == 2
        snapshots = [
            set(
                session.scalars(
                    select(RunPolicy.policy_version_id).where(RunPolicy.run_id == m.run_id)
                )
            )
            for m in mappings
        ]
        assert snapshots[0] == snapshots[1] and snapshots[0]
        for mapping in mappings:
            session.get(ExtractionRun, mapping.run_id).status = "failed"
            job = session.scalar(select(Job).where(Job.run_id == mapping.run_id))
            job.status = "failed"
            job.error, job.error_category = "Synthetic test failure, no inference", "workflow"
    runner.advance_evaluations(env.factory)
    with env.factory() as session:
        evaluation = session.get(EvaluationRun, evaluation_id)
        assert evaluation.status == "completed"
        assert count(session, EvaluationResult) == 2
        assert len(evaluation.report["comparisons"]) == 1
        for name, report in evaluation.report["configurations"].items():
            assert report["metrics"]["failure_rate"]["value"] == 1
            assert report["cases"][0]["configuration"] == name
            assert report["metrics"]["latency"]["mean_ms"]["status"] == "N/A"
            assert report["metrics"]["retrieval"]["recall_at_k"]["value"] == 0
    assert runner.advance_evaluations(env.factory) == 0


def test_retry_telemetry_keeps_attempt_trace_and_error_code(evaluation_env):
    env = evaluation_env
    evaluation_id = enqueue(env)
    runner.advance_evaluations(env.factory)
    with env.factory() as session, session.begin():
        mapping = session.scalar(select(EvaluationCase))
        job = session.scalar(select(Job))
        job.attempt = 1
        job.error, job.error_category = "Synthetic attempt failure", "workflow"
        trace = TraceEvent(
            run_id=mapping.run_id,
            node="extract",
            attempt=1,
            status="failed",
            version="test",
            inputs={"run_id": mapping.run_id},
            duration_ms=5,
            error="Synthetic attempt failure",
            created_at=now() - timedelta(seconds=2),
        )
        session.add(trace)
        session.add(
            AuditEvent(
                case_id=mapping.case_id,
                action="processing.retry_scheduled",
                detail={
                    "run_id": mapping.run_id,
                    "attempt": 1,
                    "category": "workflow",
                    "error": "Synthetic attempt failure",
                },
            )
        )
        session.flush()
        trace_id = trace.id
    assert run_once(env.factory)
    runner.advance_evaluations(env.factory)
    with env.factory() as session:
        report = session.get(EvaluationRun, evaluation_id).report["configurations"]["baseline"]
        assert report["metrics"]["retries_per_case"]["value"] == 1
        assert report["metrics"]["latency"]["mean_ms"]["value"] >= 2000
        failure = report["failures"]["attempts"][0]
        assert failure["trace_id"] == trace_id
        assert failure["code"] == "workflow" and failure["attempt"] == 1
        assert len(report["failures"]["attempts"]) == 1


def test_final_reports_roll_back_together(evaluation_env, monkeypatch):
    env = evaluation_env
    monkeypatch.setattr(runner.assets, "availability", lambda: {"verified": True})
    evaluation_id = enqueue(env, ["baseline", "improved"])
    runner.advance_evaluations(env.factory)
    with env.factory() as session, session.begin():
        for run in session.scalars(select(ExtractionRun)):
            run.status = "failed"
        for job in session.scalars(select(Job)):
            job.status = "failed"
    compute = runner.compute_metrics
    calls = []

    def fail_second_report(*args, **kwargs):
        calls.append(True)
        if len(calls) == 2:
            raise ValueError("simulated scoring failure")
        return compute(*args, **kwargs)

    monkeypatch.setattr(runner, "compute_metrics", fail_second_report)
    runner.advance_evaluations(env.factory)
    with env.factory() as session:
        evaluation = session.get(EvaluationRun, evaluation_id)
        assert evaluation.status == "failed" and evaluation.report is None
        assert count(session, EvaluationResult) == 0
        assert count(session, EvaluationCase) == 2
        assert count(session, DocumentVersion) == 2
    assert runner.advance_evaluations(env.factory) == 0


def test_superseded_job_cannot_strand_active_evaluation(evaluation_env):
    env = evaluation_env
    evaluation_id = enqueue(env)
    runner.advance_evaluations(env.factory)
    with env.factory() as session, session.begin():
        case = session.scalar(select(ReferralCase))
        case.revision += 1
    assert not run_once(env.factory)
    runner.advance_evaluations(env.factory)
    with env.factory() as session:
        evaluation = session.get(EvaluationRun, evaluation_id)
        assert evaluation.status == "failed"
        assert "superseded job" in evaluation.error
        assert count(session, EvaluationResult) == 0


def test_per_case_metric_differences_include_numeric_deltas():
    assert runner._differences(
        {"fields": {"tp": 1}, "failed": True}, {"fields": {"tp": 3}, "failed": False}
    ) == [
        {"metric": "failed", "baseline": True, "improved": False},
        {"metric": "fields.tp", "baseline": 1, "improved": 3, "delta": 2},
    ]


def test_cli_enqueue_show_run_use_same_durable_worker(evaluation_env, capsys):
    script = Path(__file__).resolve().parents[2] / "scripts/run_evaluation.py"
    spec = importlib.util.spec_from_file_location("evaluation_cli_test", script)
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    assert (
        cli.main(
            ["enqueue", "--dataset", "smoke-v1", "--split", "train", "--configurations", "baseline"]
        )
        == 0
    )
    queued = json.loads(capsys.readouterr().out)
    assert queued["status"] == "queued"
    assert cli.main(["show", queued["id"]]) == 0
    assert json.loads(capsys.readouterr().out)["progress"]["mapped"] == 0
    assert cli.main(["run", queued["id"]]) == 0
    completed = json.loads(capsys.readouterr().out)
    assert completed["status"] == "completed"
    assert completed["progress"]["terminal"] == 1
