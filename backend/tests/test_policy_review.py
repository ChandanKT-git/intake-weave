from copy import deepcopy
from datetime import date

import pytest
from fastapi.testclient import TestClient
from test_policies import db as db
from test_policies import evidence, new_run, policy

from app.core.config import settings
from app.core.contracts import PacketResult
from app.database.models import Correction
from app.database.session import session_factory
from app.jobs.worker import run_once
from app.main import app
from app.retrieval.service import evaluate_policies, import_policy
from app.review.service import readiness


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "data_dir", tmp_path / "storage")
    with TestClient(app, base_url="http://localhost") as client:
        with session_factory()() as session:
            import_policy(
                session,
                policy("Required field: member_id", "Required field: signature"),
                "review.txt",
                True,
            )
            session.commit()
        yield client


def complete(client, paths):
    response = client.post(
        "/api/cases",
        files=[("files", (p.name, p.read_bytes(), "application/pdf")) for p in paths],
        data={"synthetic_only": "true", "configuration": "baseline"},
    )
    assert response.status_code == 201, response.text
    case_id = response.json()["id"]
    assert run_once()
    result = client.get(f"/api/cases/{case_id}").json()
    assert result["job"]["status"] == "completed", result["job"]
    return result


def approve(client, detail):
    return client.post(
        f"/api/cases/{detail['case']['id']}/approve",
        json={
            "expected_revision": detail["case"]["revision"],
            "rationale": "Reviewed the source-backed synthetic policy requirements.",
        },
    )


def correct(client, detail, value=None, *, field="member_id", source_value="SYN-81042"):
    observed = next(
        o
        for o in detail["result"]["observations"]
        if o["field"] == field and o["raw_value"] == source_value
    )
    response = client.post(
        f"/api/cases/{detail['case']['id']}/corrections",
        json={
            "expected_revision": detail["case"]["revision"],
            "field": field,
            "value": value or observed["raw_value"],
            "observation_id": observed["id"],
            "rationale": "Explicitly selected the referral source for this synthetic case.",
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_clean_policy_allows_actual_approval(client, packet_builder):
    detail = complete(client, packet_builder())
    state = detail["readiness"]
    assert state["can_approve"], state["blockers"]
    assert state["policy_validation"] == "completed"
    assert state["policy"]["retrieval"]
    assert all(r["state"] == "satisfied" for r in state["policy"]["requirements"])
    response = approve(client, detail)
    assert response.status_code == 200, response.text
    assert response.json()["case"]["status"] == "Ready"


def test_conflict_selection_revalidates_policy_without_mutating_original(client, packet_builder):
    original = complete(
        client, packet_builder(overrides={"Insurance card": {"Member ID": "SYN-99999"}})
    )
    finding = next(
        f
        for f in original["result"]["findings"]
        if f["category"] == "policy" and f["field"] == "member_id"
    )
    assert not original["readiness"]["can_approve"]
    updated = correct(client, original)
    assert updated["result"] == original["result"]
    assert updated["readiness"]["can_approve"], updated["readiness"]["blockers"]
    assert finding["id"] in updated["readiness"]["resolved_finding_ids"]
    check = next(
        r for r in updated["readiness"]["policy"]["requirements"] if r["target"] == "member_id"
    )
    assert check["state"] == "satisfied"
    assert check["observation_ids"] == [updated["corrections"][-1]["observation_id"]]
    again = client.get(f"/api/cases/{updated['case']['id']}").json()
    assert again["readiness"] == updated["readiness"]
    assert approve(client, updated).status_code == 200


@pytest.mark.parametrize(
    "field,source_value,overrides",
    [
        (
            "payer",
            "Synthetic Horizon Health",
            {"Insurance card": {"Payer": "Synthetic Other Health"}},
        ),
        (
            "requested_service",
            "Cardiology consultation",
            {"Service order": {"Requested service": "Other consultation"}},
        ),
    ],
)
def test_source_selection_revalidates_policy_applicability(
    client, packet_builder, field, source_value, overrides
):
    original = complete(client, packet_builder(overrides=overrides))
    assert original["readiness"]["policy_validation"] == "unverified"
    old_findings = {f["id"] for f in original["readiness"]["policy"]["findings"]}
    updated = correct(client, original, field=field, source_value=source_value)
    assert updated["readiness"]["can_approve"], updated["readiness"]["blockers"]
    assert old_findings <= set(updated["readiness"]["resolved_finding_ids"])
    assert updated["result"] == original["result"]
    assert approve(client, updated).status_code == 200


def test_selection_does_not_hide_conflicts_in_other_fields(client, packet_builder):
    original = complete(
        client,
        packet_builder(
            overrides={
                "Insurance card": {"Member ID": "SYN-99999", "Payer": "Synthetic Other Health"}
            }
        ),
    )
    updated = correct(client, original)
    assert not updated["readiness"]["can_approve"]
    assert updated["readiness"]["policy_validation"] == "unverified"
    assert any(
        "applicability" in f["explanation"] for f in updated["readiness"]["policy"]["findings"]
    )
    assert approve(client, updated).status_code == 409


def test_ungrounded_correction_adds_current_policy_blocker(client, packet_builder):
    original = complete(client, packet_builder())
    assert original["readiness"]["can_approve"]
    updated = correct(client, original, "SYN-ASSERTED")
    assert not updated["corrections"][-1]["verified"]
    assert not updated["readiness"]["can_approve"]
    assert updated["readiness"]["policy_validation"] == "unverified"
    assert any(f["field"] == "member_id" for f in updated["readiness"]["policy"]["findings"])
    assert updated["result"] == original["result"]
    assert approve(client, updated).status_code == 409


@pytest.mark.parametrize("replacement", [True, False])
def test_policy_set_change_invalidates_previously_approved_run(client, packet_builder, replacement):
    original = complete(client, packet_builder())
    assert approve(client, original).status_code == 200
    with session_factory()() as session:
        import_policy(
            session,
            policy(key="SYN-TEST" if replacement else "SYN-NEW", version="2.0"),
            "changed.txt",
            True,
        )
        session.commit()
    updated = client.get(f"/api/cases/{original['case']['id']}").json()
    assert updated["case"]["revision"] > original["case"]["revision"]
    assert updated["case"]["status"] != "Ready"
    assert not updated["readiness"]["can_approve"]
    assert updated["readiness"]["policy_validation"] == "unverified"
    assert any("sealed run snapshot" in b for b in updated["readiness"]["blockers"])
    assert (
        updated["readiness"]["policy"]["policy_versions"]
        == original["readiness"]["policy"]["policy_versions"]
    )
    assert updated["result"] == original["result"]
    assert approve(client, updated).status_code == 409


@pytest.mark.parametrize(
    "failure",
    [
        "flag",
        "run",
        "case",
        "raw",
        "normalization",
        "quote",
        "observation_run",
        "observation_normalization",
        "mapping",
    ],
)
def test_correction_flag_cannot_bypass_source_validation(db, failure):
    import_policy(db, policy(), "test.txt", True)
    case, run = new_run(db)
    documents, observations, fields = evidence(run.id)
    item = next(o for o in observations if o.field == "signature")
    correction = Correction(
        case_id=case.id,
        run_id=run.id,
        revision=2,
        field=item.field,
        value=item.raw_value,
        normalized_value=item.normalized_value,
        observation_id=item.id,
        verified=True,
        rationale="Reviewer selected the source.",
    )
    if failure == "flag":
        correction.verified = False
    elif failure == "run":
        correction.run_id = "another-run"
    elif failure == "case":
        correction.case_id = "another-case"
    elif failure == "raw":
        correction.value = "Unsupported assertion"
    elif failure == "normalization":
        correction.normalized_value = "invented"
    elif failure == "quote":
        item = item.model_copy(
            update={"evidence": item.evidence.model_copy(update={"quote": "invented"})}
        )
    elif failure == "observation_run":
        item = item.model_copy(update={"run_id": "another-run"})
    elif failure == "observation_normalization":
        item = item.model_copy(update={"normalized_value": "invented"})
        correction.normalized_value = "invented"
    elif failure == "mapping":
        correction = {"verified": True, "value": item.raw_value}
    observations = [item if o.id == item.id else o for o in observations]
    before = deepcopy((documents, observations, fields))
    result = evaluate_policies(
        db,
        run_id=run.id,
        documents=documents,
        observations=observations,
        fields=fields,
        as_of=date(2025, 2, 1),
        corrections={"signature": correction},
    )
    assert result["status"] == "unverified"
    assert result["requirements"][0]["state"] == "unverified"
    assert (documents, observations, fields) == before


def test_completed_policy_flag_without_sealed_snapshot_stays_blocked(db):
    case, run = new_run(db, freeze=False)
    documents, observations, fields = evidence(run.id)
    run.result = PacketResult(
        case_id=case.id,
        run_id=run.id,
        documents=documents,
        observations=observations,
        fields=fields,
        findings=[],
        rejected_candidates=[],
        summary="Legacy fixture",
        policy_validation="completed",
    ).model_dump(mode="json")
    run.status = "completed"
    db.flush()
    state = readiness(db, case)
    assert not state.can_approve
    assert state.policy_validation == "unverified"
    assert state.policy.status == "unverified"
    assert any("snapshot" in finding.explanation for finding in state.policy.findings)
