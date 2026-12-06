import hashlib
import io
import math
from datetime import date
from pathlib import Path

import pytest
from alembic.config import Config
from fastapi import FastAPI
from fastapi.testclient import TestClient
from reportlab.pdfgen.canvas import Canvas
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError

from alembic import command
from app.api.policies import router
from app.core.config import settings
from app.core.contracts import DocumentKind, DocumentResult, PageArtifact, TextLine
from app.database.models import (
    Approval,
    AuditEvent,
    CaseRevision,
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
from app.database.session import get_session, session_factory
from app.intelligence.extractor import extract
from app.reconciliation.engine import reconcile
from app.retrieval.bm25 import rank_chunks
from app.retrieval.service import evaluate_policies, import_policy, seed_policies, snapshot_policies

ROOT = Path(__file__).resolve().parents[1]


def policy(
    *requirements,
    key="SYN-TEST",
    service="Cardiology consultation",
    payer="Synthetic Horizon Health",
    effective="2025-01-01",
    version="1.0",
):
    return (
        "\n".join(
            [
                "Synthetic demo only",
                f"ID: {key}",
                f"Version: {version}",
                f"Service: {service}",
                f"Payer: {payer}",
                f"Effective from: {effective}",
                *(requirements or ["Required field: signature"]),
            ]
        )
        + "\n"
    ).encode()


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "alembic"))
    config.attributes["database_url"] = f"sqlite:///{tmp_path / 'policies-test.db'}"
    command.upgrade(config, "head")
    factory = session_factory(config.attributes["database_url"])
    with factory() as session:
        yield session
        session.rollback()
    factory.kw["bind"].dispose()


def new_run(db, freeze=True):
    case = ReferralCase(id=uid(), reference=uid(), revision=1, status="Processing")
    db.add(case)
    db.flush()
    run = ExtractionRun(
        id=uid(),
        case_id=case.id,
        input_revision=1,
        configuration="baseline",
        config_hash="test",
        status="queued",
    )
    db.add(run)
    db.flush()
    case.current_run_id = run.id
    if freeze:
        snapshot_policies(db, run.id)
    return case, run


def evidence(
    run_id, *, signature=True, service="Cardiology consultation", payer="Synthetic Horizon Health"
):
    values = [f"Requested service: {service}", f"Payer: {payer}"]
    if signature:
        values.append("Signature: Synthetic Provider")
    lines, content = [], ""
    for value in values:
        lines.append(TextLine(text=value, start=len(content), end=len(content) + len(value)))
        content += value + "\n"
    page = PageArtifact(
        id="source:1",
        document_version_id="source",
        page_number=1,
        width=600,
        height=800,
        text=content,
        text_sha256=hashlib.sha256(content.encode()).hexdigest(),
        lines=lines,
        method="digital",
        quality="readable",
        kind=DocumentKind.REFERRAL,
    )
    document = DocumentResult(
        id="document",
        version_id="source",
        name="synthetic.pdf",
        sha256="source-hash",
        media_type="application/pdf",
        byte_size=100,
        pages=[page],
    )
    observations, _ = extract(page, document.name, run_id)
    fields, _ = reconcile([document], observations, run_id)
    return [document], observations, fields


def evaluate(db, run, inputs=None, as_of=date(2025, 2, 1)):
    documents, observations, fields = inputs or evidence(run.id)
    return evaluate_policies(
        db,
        run_id=run.id,
        documents=documents,
        observations=observations,
        fields=fields,
        as_of=as_of,
    )


def test_exact_provenance_and_normalized_applicability(db):
    data = policy("Required field: signature", service="  CARDIOLOGY   consultation  ")
    version = import_policy(db, data, "../../test.txt", True)
    _, run = new_run(db)
    result = evaluate(db, run)
    assert result["status"] == "completed"
    assert result["requirements"][0]["state"] == "satisfied"
    assert result["findings"] == []
    assert version.sha256 == hashlib.sha256(data).hexdigest()
    assert version.original_name == "test.txt"
    assert version.source_text.encode() == data
    assert version.storage_key.startswith("policies/")
    for requirement in result["requirements"]:
        assert (
            version.source_text[requirement["source_start"] : requirement["source_end"]]
            == requirement["quote"]
        )
    for chunk in db.scalars(select(PolicyChunk)):
        assert version.source_text[chunk.source_start : chunk.source_end] == chunk.quote
        assert chunk.source_text_sha256 == version.text_sha256
    assert result == evaluate(db, run)
    assert all(math.isfinite(r["score"]) for r in result["retrieval"])


@pytest.mark.parametrize(
    "changes",
    [
        {"payer": "Another synthetic payer"},
        {"service": "Radiology"},
        {"effective": "2026-01-01"},
    ],
)
def test_filters_abstain_when_no_applicable_policy(db, changes):
    import_policy(db, policy(**changes), "test.txt", True)
    _, run = new_run(db)
    result = evaluate(db, run)
    assert result["status"] == "unverified"
    assert result["requirements"] == result["retrieval"] == []
    assert result["findings"][0]["severity"] == "blocker"


def test_effective_date_boundary_and_ambiguity(db):
    import_policy(db, policy(), "one.txt", True)
    _, original = new_run(db)
    assert evaluate(db, original, as_of=date(2024, 12, 31))["status"] == "unverified"
    assert evaluate(db, original, as_of=date(2025, 1, 1))["status"] == "completed"
    import_policy(db, policy(key="SYN-OTHER"), "two.txt", True)
    _, ambiguous = new_run(db)
    assert evaluate(db, ambiguous)["status"] == "unverified"
    assert evaluate(db, ambiguous)["requirements"] == []
    assert evaluate(db, original)["status"] == "completed"


@pytest.mark.parametrize(
    "line",
    [
        "Required field: invented_value",
        "Required document: signature_page",
        "Required field: signature if requested",
        "Patient must have a recent diagnosis.",
        "Effective until: 2025-12-31",
    ],
)
def test_unsupported_language_is_explicit_and_blocks(db, line):
    version = import_policy(db, policy(line), "test.txt", True)
    _, run = new_run(db)
    result = evaluate(db, run)
    assert result["status"] == "unverified"
    requirement = result["requirements"][0]
    assert requirement["state"] == requirement["kind"] == "unsupported"
    assert requirement["quote"] == line
    assert requirement["policy_version_id"] == version.id
    assert result["findings"][0]["requirement_id"] == requirement["id"]


def test_old_snapshots_and_approvals_remain_immutable(db):
    old = import_policy(db, policy("Required field: signature"), "one.txt", True)
    case, run = new_run(db)
    old_result = evaluate(db, run)
    run.status, run.result = "completed", {"sentinel": "immutable extraction"}
    case.status = "Ready"
    approval = Approval(case_id=case.id, run_id=run.id, revision=1, rationale="Synthetic test")
    db.add(approval)
    db.commit()
    new = import_policy(
        db, policy("Required document: clinical_note", version="2.0"), "two.txt", True
    )
    db.commit()
    assert new.version == 2 and old.version == 1
    assert old.source_text.endswith("Required field: signature\n")
    assert case.revision == 2 and case.status == "Needs review"
    assert approval.revision == 1
    assert run.result == {"sentinel": "immutable extraction"}
    assert db.scalar(select(CaseRevision).where(CaseRevision.case_id == case.id)).revision == 2
    assert (
        db.scalar(select(AuditEvent).where(AuditEvent.case_id == case.id)).action
        == "policy.changed"
    )
    assert evaluate(db, run) == old_result
    assert [p.policy_version_id for p in snapshot_policies(db, run.id)] == [old.id]
    _, later = new_run(db)
    assert evaluate(db, later)["policy_versions"] == [new.id]
    assert evaluate(db, later)["requirements"][0]["state"] == "missing"


def test_empty_snapshot_is_frozen_and_missing_snapshot_abstains(db):
    _, empty = new_run(db)
    _, unsealed = new_run(db, freeze=False)
    import_policy(db, policy(), "one.txt", True)
    assert snapshot_policies(db, empty.id) == []
    assert evaluate(db, empty)["status"] == "unverified"
    assert evaluate(db, unsealed)["status"] == "unverified"
    unsealed.status = "running"
    db.flush()
    with pytest.raises(ValueError, match="queued"):
        snapshot_policies(db, unsealed.id)


def test_missing_vs_unreadable_coverage(db):
    import_policy(
        db, policy("Required document: clinical_note", "Required field: signature"), "one.txt", True
    )
    _, run = new_run(db)
    inputs = evidence(run.id, signature=False)
    result = evaluate(db, run, inputs)
    assert result["status"] == "completed"
    assert {r["state"] for r in result["requirements"]} == {"missing"}
    assert len(result["findings"]) == 2
    docs, observations, fields = inputs
    unreadable = docs[0].model_copy(
        update={"pages": [docs[0].pages[0].model_copy(update={"quality": "unreadable"})]}
    )
    result = evaluate(db, run, ([unreadable], observations, fields))
    assert result["status"] == "unverified"
    assert not any(r["state"] == "missing" for r in result["requirements"])
    assert evaluate(db, run, ([], [], []))["status"] == "unverified"


@pytest.mark.parametrize(
    "failure", ["quote", "hash", "run", "normalized", "conflict", "uncertainty"]
)
def test_field_requires_grounded_valid_unambiguous_evidence(db, failure):
    import_policy(db, policy(), "one.txt", True)
    _, run = new_run(db)
    docs, observations, fields = evidence(run.id)
    signature = next(o for o in observations if o.field == "signature")
    if failure in {"conflict", "uncertainty"}:
        fields = [
            f.model_copy(update={"state": "mismatch" if failure == "conflict" else "ambiguous"})
            if f.field == "signature"
            else f
            for f in fields
        ]
    else:
        updates = (
            {"run_id": "another-run"} if failure == "run" else {"normalized_value": "invented"}
        )
        if failure in {"quote", "hash"}:
            updates = {
                "evidence": signature.evidence.model_copy(
                    update={"quote" if failure == "quote" else "source_text_sha256": "invented"}
                )
            }
        observations = [
            o.model_copy(update=updates) if o.id == signature.id else o for o in observations
        ]
    result = evaluate(db, run, (docs, observations, fields))
    assert result["status"] == "unverified"
    assert result["requirements"][0]["state"] == "unverified"


@pytest.mark.parametrize(
    "table",
    [
        "policy_versions",
        "policy_chunks",
        "policy_requirements",
        "run_policies",
        "run_policy_snapshots",
        "policy_documents",
    ],
)
@pytest.mark.parametrize("action", ["UPDATE", "DELETE"])
def test_sql_cannot_mutate_immutable_records(db, table, action):
    import_policy(db, policy(), "one.txt", True)
    new_run(db)
    db.commit()
    column = (
        "policy_key"
        if table == "policy_documents"
        else "run_id"
        if table == "run_policy_snapshots"
        else "id"
    )
    sql = (
        f"UPDATE {table} SET {column} = 'changed'" if action == "UPDATE" else f"DELETE FROM {table}"
    )
    with pytest.raises(IntegrityError, match="immutable"):
        db.execute(text(sql))
    db.rollback()


def test_sql_cannot_extend_a_published_policy_or_snapshot(db):
    version = import_policy(db, policy(), "one.txt", True)
    _, run = new_run(db)
    db.commit()
    with pytest.raises(IntegrityError, match="sealed"):
        db.execute(
            text("""INSERT INTO policy_chunks
            (id, policy_version_id, quote, source_start, source_end, source_text_sha256, page_number)
            SELECT 'late', policy_version_id, quote, source_start, source_end, source_text_sha256, page_number
            FROM policy_chunks LIMIT 1""")
        )
    db.rollback()
    with pytest.raises(IntegrityError, match="sealed"):
        db.add(
            RunPolicy(
                run_id=run.id, policy_document_id=version.document_id, policy_version_id=version.id
            )
        )
        db.flush()
    db.rollback()
    with pytest.raises(IntegrityError, match="advance"):
        db.execute(text("UPDATE policy_documents SET active_version_id = NULL"))
    db.rollback()


def test_strong_foreign_keys_reject_cross_policy_active_pointer(db):
    first = import_policy(db, policy(), "one.txt", True)
    second = import_policy(db, policy(key="SYN-TWO"), "two.txt", True)
    db.commit()
    with pytest.raises(IntegrityError):
        db.execute(
            text("UPDATE policy_documents SET active_version_id = :v WHERE id = :d"),
            {"v": second.id, "d": first.document_id},
        )
    db.rollback()


@pytest.mark.parametrize(
    "data,name,ack",
    [
        (policy(effective="2025-02-30"), "one.txt", True),
        (policy(effective="20250101"), "one.txt", True),
        (policy().replace(b"Synthetic demo only\n", b""), "one.txt", True),
        (policy(), "one.txt", False),
        (policy(), "one.png", True),
        (b"not a PDF", "one.pdf", True),
        (b"\xff", "one.txt", True),
    ],
)
def test_invalid_imports_leave_no_records_or_files(db, data, name, ack):
    with pytest.raises(ValueError):
        import_policy(db, data, name, ack)
    db.rollback()
    assert not list(settings.data_dir.glob("policies/*"))
    assert db.scalar(select(func.count()).select_from(PolicyVersion)) == 0


def test_storage_is_removed_on_rollback_and_seed_is_idempotent(db, tmp_path):
    version = import_policy(db, policy(), "one.txt", True)
    path = settings.data_dir / version.storage_key
    assert path.exists()
    db.rollback()
    assert not path.exists()
    folder = tmp_path / "seeds"
    folder.mkdir()
    (folder / "one.txt").write_bytes(policy())
    one = seed_policies(db, folder)
    db.commit()
    two = seed_policies(db, folder)
    assert one[0].id == two[0].id
    assert db.scalar(select(func.count()).select_from(PolicyVersion)) == 1


def test_pdf_import_has_page_offsets_and_uses_bounded_parser(db):
    buffer = io.BytesIO()
    canvas = Canvas(buffer, invariant=1)
    for index, line in enumerate(policy().decode().splitlines()):
        canvas.drawString(40, 800 - index * 24, line)
    canvas.showPage()
    canvas.drawString(40, 800, "Required document: clinical_note")
    canvas.save()
    version = import_policy(db, buffer.getvalue(), "digital.pdf", True)
    assert version.media_type == "application/pdf"
    assert len(version.provenance) == 2
    section = db.scalar(
        select(PolicyChunk).where(
            PolicyChunk.policy_version_id == version.id, PolicyChunk.page_number == 2
        )
    )
    assert section.quote == "Required document: clinical_note"
    assert version.source_text[section.source_start : section.source_end] == section.quote


def test_pdf_without_digital_text_is_rejected(db):
    buffer = io.BytesIO()
    canvas = Canvas(buffer)
    canvas.showPage()
    canvas.save()
    with pytest.raises(ValueError, match="digitally readable"):
        import_policy(db, buffer.getvalue(), "empty.pdf", True)
    db.rollback()
    assert not list(settings.data_dir.glob("policies/*"))


def test_bm25_empty_single_and_stable_ties():
    assert rank_chunks([], "policy") == []

    def chunk(identifier, quote, start):
        return PolicyChunk(
            id=identifier,
            policy_version_id="v",
            quote=quote,
            source_start=start,
            source_end=start + len(quote),
            page_number=1,
            source_text_sha256="hash",
        )

    assert rank_chunks([chunk("p", "!!!", 0)], "word")[0]["score"] == 0
    assert rank_chunks([chunk("one", "signature", 0)], "signature")[0]["score"] > 0
    result = rank_chunks([chunk("b", "signature", 30), chunk("a", "signature", 0)], "signature")
    assert [r["chunk_id"] for r in result] == ["a", "b"]
    assert all(math.isfinite(r["score"]) for r in result)
    ranked = rank_chunks([chunk("b", "payer", 30), chunk("a", "signature", 0)], "payer")
    assert ranked[0]["chunk_id"] == "b"


def test_api_boundary_and_committed_exact_versions(db):
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_session] = lambda: db
    with TestClient(app) as client:
        response = client.post(
            "/policies", files={"files": ("../safe.txt", policy())}, data={"synthetic_only": "true"}
        )
        assert response.status_code == 201, response.text
        version = response.json()
        assert not db.in_transaction()
        assert version["index_status"] == "ready" and version["source"]["name"] == "safe.txt"
        assert "storage_key" not in version["source"]
        assert client.get(f"/policies/{version['id']}").json() == version
        assert client.get("/policies").json()["items"] == [version]
        db.rollback()
        assert (
            client.post(
                "/policies",
                files={"files": ("safe.txt", policy())},
                data={"synthetic_only": "false"},
            ).status_code
            == 422
        )
        assert client.get("/policies/not-a-version").status_code == 404


def test_api_commit_failure_does_not_report_success(db, monkeypatch):
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_session] = lambda: db

    def fail():
        raise RuntimeError("commit failed")

    monkeypatch.setattr(db, "commit", fail)
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post(
            "/policies", files={"files": ("safe.txt", policy())}, data={"synthetic_only": "true"}
        )
        assert response.status_code == 500
    assert not list(settings.data_dir.glob("policies/*"))
    assert db.scalar(select(func.count()).select_from(PolicyVersion)) == 0


def test_supplied_synthetic_policy_grammar(db):
    path = ROOT.parent / "data" / "synthetic_policies" / "SYN-ADMIN-001.txt"
    version = import_policy(db, path.read_bytes(), path.name, True)
    requirements = list(
        db.scalars(select(Requirement).where(Requirement.policy_version_id == version.id))
    )
    assert len(requirements) == 15
    assert {r.kind for r in requirements} == {"field", "document"}
    assert db.get(PolicyDocument, version.document_id).policy_key == "SYN-ADMIN-001"
    assert db.scalar(select(func.count()).select_from(RunPolicySnapshot)) == 0
