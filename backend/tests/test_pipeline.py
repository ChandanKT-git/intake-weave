import json
import subprocess
import sys

import pytest
from PIL import Image
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError

from app.core.contracts import DocumentKind
from app.database.models import (
    AuditEvent,
    DocumentVersion,
    ExtractionRun,
    ObservationRecord,
    ReferralCase,
)
from app.database.service import migrate, save_result
from app.database.session import session_factory
from app.ingestion.parser import IngestionError
from app.pipeline import process_packet


def test_clean_packet_is_evidence_backed_not_automatically_ready(packet_builder):
    paths = packet_builder()
    result = process_packet(paths, synthetic_acknowledged=True)
    assert result.status == "Needs review" and not result.ready
    assert result.policy_validation == "not_run"
    assert len(result.documents) == 4
    assert {p.kind for doc in result.documents for p in doc.pages} == set(DocumentKind) - {
        DocumentKind.UNKNOWN,
        DocumentKind.LAB,
    }
    assert not result.findings
    assert all(o.evidence.verified and o.raw_value in o.evidence.quote for o in result.observations)
    assert any(f.state == "matching" for f in result.fields)
    assert any(f.state == "not_comparable" for f in result.fields)
    assert result == process_packet(list(reversed(paths)), synthetic_acknowledged=True)


def test_conflict_preserves_both_sources(packet_builder):
    result = process_packet(
        packet_builder(overrides={"Insurance card": {"Member ID": "SYN-99999"}}),
        synthetic_acknowledged=True,
    )
    field = next(f for f in result.fields if f.field == "member_id")
    assert field.state == "mismatch" and field.value is None
    observations = [o for o in result.observations if o.id in field.observation_ids]
    assert {o.raw_value for o in observations} == {"SYN-81042", "SYN-99999"}
    assert len({o.evidence.document_version_id for o in observations}) == 2
    assert any(f.category == "conflict" for f in result.findings)


def test_missing_only_with_complete_coverage(packet_builder):
    result = process_packet(packet_builder(omit=["Service order"]), synthetic_acknowledged=True)
    assert any(
        f.category == "missing" and f.title == "Missing service order" for f in result.findings
    )
    assert next(f for f in result.fields if f.field == "signature").state == "missing"


def test_unreadable_input_is_not_a_missing_document_conclusion(packet_builder, tmp_path):
    paths = packet_builder(omit=["Service order"])
    scan = tmp_path / "scan.png"
    Image.new("RGB", (300, 400)).save(scan)
    result = process_packet(paths + [scan], synthetic_acknowledged=True)
    assert any(f.category == "unverified" and "service order" in f.title for f in result.findings)
    assert not any(f.title == "Missing service order" for f in result.findings)
    assert next(f for f in result.fields if f.field == "signature").state == "unverified"
    assert not result.ready


def test_missing_value_in_one_document_is_not_filled_from_another(packet_builder):
    result = process_packet(
        packet_builder(overrides={"Insurance card": {"Member ID": None}}),
        synthetic_acknowledged=True,
    )
    assert any(
        f.field == "member_id" and f.category == "missing" and "insurance card" in f.title
        for f in result.findings
    )


def test_ambiguous_date_does_not_become_a_fact(packet_builder):
    result = process_packet(
        packet_builder(overrides={"Service order": {"Order date": "03/04/2025"}}),
        synthetic_acknowledged=True,
    )
    field = next(f for f in result.fields if f.field == "order_date")
    assert field.state == "ambiguous" and field.value is None
    assert any(f.field == "order_date" and f.category == "ambiguous" for f in result.findings)


def test_duplicate_deduplication_is_packet_local(packet_builder, tmp_path):
    paths = packet_builder()
    duplicate = tmp_path / "copy.pdf"
    duplicate.write_bytes(paths[0].read_bytes())
    result = process_packet(paths + [duplicate], synthetic_acknowledged=True)
    other = process_packet(paths, synthetic_acknowledged=True, case_id="a-different-case")
    assert len(result.documents) == 4
    assert sum(len(d.duplicate_names) for d in result.documents) == 1
    assert not ({d.id for d in result.documents} & {d.id for d in other.documents})


def test_acknowledgement_and_packet_limits(packet_builder):
    paths = packet_builder()
    with pytest.raises(IngestionError, match="Acknowledge"):
        process_packet(paths, synthetic_acknowledged=False)
    with pytest.raises(IngestionError, match="Choose between"):
        process_packet([], synthetic_acknowledged=True)


def test_persistence_is_idempotent_append_only_and_survives_new_session(packet_builder, tmp_path):
    paths = packet_builder()
    result = process_packet(paths, synthetic_acknowledged=True)
    url = f"sqlite:///{tmp_path / 'test.db'}"
    migrate(url)
    factory = session_factory(url)
    with factory() as session, session.begin():
        assert save_result(session, result, paths, root=tmp_path / "store")
    with factory() as session, session.begin():
        assert not save_result(session, result, paths, root=tmp_path / "store")
        assert session.scalar(select(func.count()).select_from(ReferralCase)) == 1
        assert session.scalar(select(func.count()).select_from(AuditEvent)) == 1
        assert session.scalar(select(func.count()).select_from(DocumentVersion)) == 4
        assert session.get(ExtractionRun, result.run_id).result == result.model_dump(mode="json")
    with factory() as session:
        observed = session.scalar(select(ObservationRecord))
        observed.field = "overwritten"
        with pytest.raises(ValueError, match="append-only"):
            session.commit()
    with factory() as session:
        with pytest.raises(IntegrityError, match="immutable"):
            session.execute(text("UPDATE observations SET field='changed'"))
        session.rollback()
        with pytest.raises(IntegrityError, match="immutable"):
            session.execute(text("DELETE FROM audit_events"))
        session.rollback()
        with pytest.raises(IntegrityError, match="immutable"):
            session.execute(text("UPDATE extraction_runs SET result='{}'"))


def test_cli_outputs_real_json(packet_builder):
    paths = packet_builder()
    run = subprocess.run(
        [sys.executable, "-m", "app.cli", "process", str(paths[0].parent), "--synthetic-only"],
        capture_output=True,
        text=True,
    )
    assert run.returncode == 0, run.stderr
    data = json.loads(run.stdout)
    assert data["synthetic"] and data["observations"] and not data["ready"]
