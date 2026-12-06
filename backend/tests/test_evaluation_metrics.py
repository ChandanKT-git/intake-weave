"""Tiny authored examples only: no held-out evaluation or model invocation."""

import ast
import copy
import hashlib
import json
import math
from pathlib import Path

import pytest

from app.core.contracts import (
    DocumentKind,
    DocumentResult,
    Evidence,
    FieldObservation,
    Finding,
    PacketResult,
    PageArtifact,
    ReconciledField,
)
from app.evaluation.datasets import DatasetError, inventory_hash, load_dataset
from app.evaluation.failures import CaseEvents, FailureEvent, category_for
from app.evaluation.metrics import (
    CaseObservation,
    classification_metrics,
    compute_metrics,
    ranking_metrics,
)


def authored_case(case_id="a"):
    return {
        "case_id": case_id,
        "case_key": case_id,
        "split": "train",
        "patient_id": f"patient-{case_id}",
        "template_family": "family-1",
        "expected_fields": {"patient_name": "Synthetic Person", "member_id": "SYN-1234"},
        "expected_findings": [],
        "relevant_policy_ids": ["policy-a"],
        "documents": [
            {
                "document_id": f"{case_id}-doc",
                "path": f"synthetic_packets/{case_id}.pdf",
                "sha256": hashlib.sha256(case_id.encode()).hexdigest(),
                "document_type": "referral_form",
                "expected_document_types": ["referral_form"],
                "duplicate_of": None,
                "pages": [
                    {
                        "page": 1,
                        "document_type": "referral_form",
                        "fields": {
                            "patient_name": {
                                "value": "Synthetic Person",
                                "raw_value": "Synthetic Person",
                                "page": 1,
                                "evidence_quote": "Patient: Synthetic Person",
                            },
                            "member_id": {
                                "value": "SYN1234",
                                "raw_value": "SYN-1234",
                                "page": 1,
                                "evidence_quote": "Member ID: SYN-1234",
                            },
                        },
                    }
                ],
            }
        ],
    }


def packet(case=None):
    case = case or authored_case()
    doc = case["documents"][0]
    page = PageArtifact(
        id="page-1",
        document_version_id="version-1",
        page_number=1,
        width=612,
        height=792,
        text="Patient: Synthetic Person\nMember ID: SYN-1234",
        text_sha256="text-hash",
        lines=[],
        method="digital",
        quality="readable",
        kind=DocumentKind.REFERRAL,
    )
    observations = []
    for name, label in doc["pages"][0]["fields"].items():
        ev = Evidence(
            id=f"evidence-{name}",
            document_version_id="version-1",
            document_name="referral.pdf",
            page_id=page.id,
            page_number=1,
            quote=label["evidence_quote"],
            start=0,
            end=len(label["evidence_quote"]),
            source_text_sha256=page.text_sha256,
            verified=True,
        )
        observations.append(
            FieldObservation(
                id=f"observation-{name}",
                run_id="run",
                field=name,
                raw_value=label["raw_value"],
                normalized_value=label["value"],
                normalization_status="valid",
                method="rule",
                rule_version="v1",
                evidence=ev,
            )
        )
    return PacketResult(
        case_id="runtime-case",
        run_id="run",
        documents=[
            DocumentResult(
                id="doc",
                version_id="version-1",
                name="referral.pdf",
                sha256=doc["sha256"],
                media_type="application/pdf",
                byte_size=1,
                pages=[page],
            )
        ],
        observations=observations,
        rejected_candidates=[],
        fields=[
            ReconciledField(
                field="patient_name",
                value="synthetic person",
                state="matching",
                observation_ids=[],
                reason="",
            ),
            ReconciledField(
                field="member_id", value="SYN1234", state="matching", observation_ids=[], reason=""
            ),
        ],
        findings=[],
        summary="Measured processing is not human approval.",
    )


def score(case=None, result=None, **kwargs):
    case = case or authored_case()
    return compute_metrics(
        [case], [CaseObservation(case["case_id"], result or packet(case), **kwargs)]
    )


def test_known_ranking_and_duplicate_policy_ids():
    metrics = ranking_metrics(["a", "b"], ["x", "a", "a", "b"], k=3)
    assert metrics["recall_at_k"]["value"] == 1
    assert metrics["mrr"]["value"] == 0.5
    expected_dcg = 1 / math.log2(3) + 1 / math.log2(4)
    assert metrics["ndcg_at_k"]["value"] == pytest.approx(expected_dcg / (1 + 1 / math.log2(3)))
    assert metrics["duplicate_ids_removed"] == 1
    assert ranking_metrics(["a", "b"], ["x", "a", "b"], k=2)["recall_at_k"]["value"] == 0.5
    assert ranking_metrics(["a"], ["x", "a"], k=1)["mrr"]["value"] == 0.5


def test_ranking_na_and_empty_predictions():
    assert ranking_metrics([], ["x"])["ndcg_at_k"]["value"] is None
    assert ranking_metrics([], ["x"])["mrr"]["status"] == "N/A"
    assert ranking_metrics(["a"], [])["mrr"]["value"] == 0
    with pytest.raises(ValueError):
        ranking_metrics(["a"], ["a"], k=0)
    with pytest.raises(ValueError):
        ranking_metrics(["a"], [None])


def test_classification_unknown_and_explicit_macro_denominator():
    metrics = classification_metrics(
        ["referral_form", "clinical_note", "unknown"],
        ["referral_form", "unknown", "unknown"],
        classes=("referral_form", "clinical_note", "unknown", "lab_report"),
    )
    assert metrics["accuracy"]["value"] == pytest.approx(2 / 3)
    assert metrics["macro_f1"]["denominator"] == 4
    assert metrics["macro_f1"]["value"] == pytest.approx((1 + 0 + 2 / 3 + 0) / 4)
    assert metrics["abstentions"] == metrics["unknown_predictions"] == 2
    assert metrics["per_class"]["lab_report"]["support"] == 0
    assert classification_metrics([], [], classes=("unknown",))["macro_f1"]["value"] is None
    with pytest.raises(ValueError):
        classification_metrics(["typo"], [None], classes=("unknown",))


def test_normalized_consolidated_fields_and_no_inferred_human_outcomes():
    report = score()
    metrics = report["metrics"]
    assert metrics["fields"]["precision"]["value"] == 1
    assert metrics["fields"]["recall"]["value"] == 1
    assert metrics["fields"]["exact_match"]["value"] == 1
    assert metrics["fields"]["critical_error_rate"]["value"] == 0
    assert metrics["evidence"]["exact_correctness"]["value"] == 1
    assert metrics["document_classification"]["macro_f1"]["denominator"] == 7
    assert metrics["page_classification"]["macro_f1"]["denominator"] == 6
    assert report["methodology"]["normalization"]["version"] == "conservative-1"
    for name in (
        "task_completion_rate",
        "correction_rate",
        "escalation_rate",
        "unsupported_claim_rate",
        "requirement_accuracy",
        "monetary_cost",
    ):
        assert metrics[name]["status"] == "N/A"
    assert metrics["retrieval"]["mrr"]["status"] == "N/A"
    json.dumps(report, allow_nan=False)


def test_wrong_field_is_fp_and_fn_and_invalid_claim_not_abstention():
    result = packet()
    bad = result.fields[1].model_copy(update={"value": "!"})
    result = result.model_copy(update={"fields": [result.fields[0], bad]})
    fields = score(result=result)["metrics"]["fields"]
    assert (fields["tp"], fields["fp"], fields["fn"]) == (1, 1, 1)
    assert fields["critical_error_rate"]["value"] == 0.5
    assert fields["abstentions"] == 0


def test_ambiguous_expected_value_requires_abstention_and_dates_normalize():
    case = authored_case()
    case["expected_fields"].update(order_date=None, date_of_birth="1984-07-16")
    result = packet().model_copy(
        update={
            "fields": packet().fields
            + [
                ReconciledField(
                    field="order_date", value=None, state="ambiguous", observation_ids=[], reason=""
                ),
                ReconciledField(
                    field="date_of_birth",
                    value="July 16, 1984",
                    state="matching",
                    observation_ids=[],
                    reason="",
                ),
            ]
        }
    )
    fields = score(case, result)["metrics"]["fields"]
    assert fields["exact_match"]["value"] == 1
    assert fields["expected_abstentions"] == fields["abstentions"] == 1
    guessed = result.model_copy(
        update={
            "fields": [
                item.model_copy(update={"value": "2025-03-04"})
                if item.field == "order_date"
                else item
                for item in result.fields
            ]
        }
    )
    assert score(case, guessed)["metrics"]["fields"]["fp"] == 1


def test_missing_observation_is_failure_not_dropped():
    a, b = authored_case(), authored_case("b")
    report = compute_metrics([a, b], [CaseObservation("a", packet(), ("policy-a",))])
    metrics = report["metrics"]
    assert report["case_count"] == 2
    assert report["cases"][1]["missing_observation"]
    assert metrics["failure_rate"]["value"] == 0.5
    assert metrics["fields"]["recall"]["value"] == 0.5
    assert metrics["fields"]["exact_match"]["value"] == 0.5
    assert metrics["fields"]["critical_error_rate"]["value"] == 0.5
    assert metrics["evidence"]["exact_correctness"]["value"] == 0.5
    assert metrics["page_classification"]["accuracy"]["value"] == 0.5
    assert metrics["page_classification"]["abstentions"] == 1
    assert metrics["retrieval"]["mrr"]["value"] == 0.5
    assert metrics["retrieval"]["mrr"]["denominator"] == 2
    assert metrics["task_completion_rate"]["value"] is None


def test_failed_partial_outputs_are_scored_but_never_exact_case_success():
    result = packet().model_copy(update={"status": "Failed"})
    metrics = score(result=result)["metrics"]
    assert metrics["fields"]["recall"]["value"] == 1
    assert metrics["fields"]["exact_match"]["value"] == 0
    assert metrics["failure_rate"]["value"] == 1
    assert metrics["retrieval"]["mrr"]["value"] == 0


def test_measured_retrieval_success_cannot_hide_unmeasured_success():
    report = compute_metrics(
        [authored_case(), authored_case("b")],
        [
            CaseObservation("a", packet(), ("policy-a",)),
            CaseObservation("b", packet(authored_case("b"))),
        ],
    )
    retrieval = report["metrics"]["retrieval"]
    assert retrieval["mrr"]["value"] is None
    assert retrieval["mrr"]["eligible_cases"] == 2
    assert retrieval["unmeasured_eligible_cases"] == 1


def test_evidence_exact_quote_page_and_duplicate_predictions():
    result = packet()
    first = result.observations[0]
    wrong_quote = first.model_copy(
        update={
            "evidence": first.evidence.model_copy(update={"quote": "Patient: synthetic person"})
        }
    )
    changed = result.model_copy(update={"observations": [wrong_quote, result.observations[1]]})
    metrics = score(result=changed)["metrics"]["evidence"]
    assert metrics["exact_correctness"]["value"] == 0.5
    assert metrics["page_correctness"]["value"] == 1
    wrong_page = first.model_copy(
        update={"evidence": first.evidence.model_copy(update={"page_id": "not-this-page"})}
    )
    changed = result.model_copy(update={"observations": [wrong_page, result.observations[1]]})
    assert score(result=changed)["metrics"]["evidence"]["page_correctness"]["value"] == 0.5
    duplicate = result.model_copy(update={"observations": [*result.observations, first]})
    metrics = score(result=duplicate)["metrics"]["evidence"]
    assert metrics["exact_correctness"]["value"] == pytest.approx(2 / 3)
    assert metrics["exact_precision"]["value"] == pytest.approx(2 / 3)
    assert metrics["exact_recall"]["value"] == 1


def test_unverified_evidence_gets_no_exact_credit():
    result = packet()
    changed = result.model_copy(
        update={
            "observations": [
                item.model_copy(
                    update={"evidence": item.evidence.model_copy(update={"verified": False})}
                )
                for item in result.observations
            ]
        }
    )
    evidence = score(result=changed)["metrics"]["evidence"]
    assert evidence["exact_precision"]["value"] == 0
    assert evidence["page_correctness"]["value"] == 1
    assert evidence["unverified_predictions"] == 2


def test_mixed_document_classification_and_declared_copies():
    case = authored_case()
    doc = case["documents"][0]
    doc["pages"].append({"page": 2, "document_type": "lab_report", "fields": {}})
    doc["document_type"] = "mixed"
    doc["expected_document_types"].append("lab_report")
    case["documents"].append(
        {**copy.deepcopy(doc), "duplicate_of": doc["document_id"], "document_id": "copy"}
    )
    result = packet(case)
    actual_doc = result.documents[0]
    second = actual_doc.pages[0].model_copy(
        update={"id": "page-2", "page_number": 2, "kind": DocumentKind.LAB}
    )
    result = result.model_copy(
        update={"documents": [actual_doc.model_copy(update={"pages": [*actual_doc.pages, second]})]}
    )
    metrics = score(case, result)["metrics"]
    assert metrics["document_classification"]["accuracy"]["denominator"] == 1
    assert metrics["document_classification"]["accuracy"]["value"] == 1
    assert metrics["page_classification"]["accuracy"]["denominator"] == 2
    assert metrics["evidence"]["expected"] == 2


def test_expected_findings_mapping_and_unmapped_predictions():
    case = authored_case()
    case["expected_findings"] = [
        {"type": "field_conflict", "field": "member_id", "document_type": "insurance_card"},
        {"type": "ambiguous_date", "field": "order_date"},
        {"type": "missing_document", "document_type": "service_order"},
        {"type": "low_quality_document", "document_type": "referral_form"},
        {"type": "duplicate_document", "document_type": "referral_form"},
    ]
    findings = [
        Finding(
            id="conflict",
            category="conflict",
            field="member_id",
            title="Conflict",
            explanation="",
            severity="blocker",
        ),
        Finding(
            id="ambiguous",
            category="ambiguous",
            field="order_date",
            title="Date",
            explanation="",
            severity="blocker",
        ),
        Finding(
            id="missing",
            category="missing",
            title="Missing service order",
            explanation="",
            severity="blocker",
        ),
        Finding(
            id="quality",
            category="quality",
            title="Quality",
            explanation="",
            severity="blocker",
            document_version_ids=["version-1"],
        ),
        Finding(id="policy", category="policy", title="Policy", explanation="", severity="blocker"),
        Finding(
            id="unmapped",
            category="unverified",
            title="Unknown",
            explanation="",
            severity="blocker",
        ),
    ]
    result = packet().model_copy(
        update={
            "findings": findings,
            "documents": [
                packet().documents[0].model_copy(update={"duplicate_names": ["copy.pdf"]}),
            ],
        }
    )
    metrics = score(case, result)["metrics"]["mismatches"]
    assert (metrics["tp"], metrics["fp"], metrics["fn"]) == (5, 1, 0)
    assert metrics["excluded_policy_findings"] == 1
    assert metrics["precision"]["value"] == pytest.approx(5 / 6)
    assert metrics["f1"]["value"] == pytest.approx(10 / 11)
    case["expected_findings"][3]["type"] = "unreadable_document"
    assert score(case, result)["metrics"]["mismatches"]["tp"] == 5


def test_requirement_labels_and_failed_abstentions():
    a, b = authored_case(), authored_case("b")
    a["expected_requirements"] = {"r1": "satisfied", "r2": "missing"}
    b["expected_requirements"] = {"r1": "satisfied"}
    report = compute_metrics(
        [a, b],
        [
            CaseObservation(
                "a",
                packet(),
                requirement_results={"r1": "satisfied", "r2": "unverified"},
            )
        ],
    )
    metric = report["metrics"]["requirement_accuracy"]
    assert metric["value"] == pytest.approx(1 / 3)
    assert metric["denominator"] == 3
    assert metric["abstentions"] == 1


def test_measured_events_failure_categories_latency_and_retries():
    a, b, c = authored_case(), authored_case("b"), authored_case("c")
    report = compute_metrics(
        [a, b, c],
        [
            CaseObservation(
                "a",
                packet(),
                events=CaseEvents(
                    latency_ms=10,
                    retry_count=0,
                    task_completed=False,
                    corrected=False,
                    escalated=True,
                    unsupported_claims=1,
                    total_claims=4,
                    failures=(),
                ),
            ),
            CaseObservation(
                "b",
                events=CaseEvents(
                    latency_ms=30,
                    retry_count=2,
                    task_completed=False,
                    corrected=True,
                    unsupported_claims=0,
                    total_claims=1,
                    failures=(
                        FailureEvent("retrieve", "Unavailable", attempt=2, trace_id="trace"),
                    ),
                ),
            ),
        ],
    )
    metrics = report["metrics"]
    assert metrics["latency"]["mean_ms"]["value"] == 20
    assert metrics["latency"]["p95_ms"]["value"] == 30
    assert metrics["latency"]["mean_ms"]["unmeasured_cases"] == 1
    assert metrics["retries_per_case"]["total_retries"] == 2
    assert metrics["retries_per_case"]["value"] == 1
    assert metrics["task_completion_rate"]["value"] == 0
    assert metrics["correction_rate"]["value"] == 0.5
    assert metrics["escalation_rate"]["denominator"] == 1
    assert metrics["unsupported_claim_rate"]["value"] == 0.2
    assert report["failures"]["by_category"] == {"retrieval": 1}
    assert report["failures"]["attempts"][0]["case_id"] == "b"
    assert report["failures"]["unmeasured_cases"] == 1
    assert category_for("parse", "ocr_unavailable") == "ocr"
    assert category_for("extract", "model_unavailable") == "agent"
    assert category_for("some-new-node") == "workflow"


def test_latency_p95_uses_nearest_rank_not_max_or_interpolation():
    cases = [authored_case(str(index)) for index in range(1, 21)]
    observations = [
        CaseObservation(case["case_id"], events=CaseEvents(latency_ms=index))
        for index, case in enumerate(cases, 1)
    ]
    metrics = compute_metrics(cases, observations)["metrics"]
    assert metrics["latency"]["p95_ms"]["value"] == 19
    assert metrics["latency"]["mean_ms"]["value"] == 10.5
    assert metrics["failure_rate"]["value"] == 1


def test_extra_document_and_field_predictions_are_not_ignored():
    result = packet()
    extra = result.documents[0].model_copy(update={"sha256": "extra", "version_id": "extra"})
    result = result.model_copy(
        update={
            "documents": [*result.documents, extra],
            "fields": [
                *result.fields,
                ReconciledField(
                    field="invented",
                    value="unsupported",
                    state="matching",
                    observation_ids=[],
                    reason="",
                ),
            ],
        }
    )
    metrics = score(result=result)["metrics"]
    assert metrics["document_classification"]["accuracy"]["value"] == 0.5
    assert metrics["page_classification"]["accuracy"]["value"] == 0.5
    assert metrics["fields"]["precision"]["value"] == pytest.approx(2 / 3)
    assert metrics["fields"]["exact_match"]["value"] == 0


@pytest.mark.parametrize(
    "kwargs",
    [
        {"latency_ms": float("nan")},
        {"latency_ms": -1},
        {"retry_count": True},
        {"task_completed": 1},
        {"total_claims": 2},
        {"unsupported_claims": 3, "total_claims": 2},
    ],
)
def test_invalid_event_measurements_rejected(kwargs):
    with pytest.raises(ValueError):
        CaseEvents(**kwargs)


def test_duplicate_and_foreign_observations_rejected():
    obs = CaseObservation("a", packet())
    with pytest.raises(ValueError):
        compute_metrics([authored_case()], [obs, obs])
    with pytest.raises(ValueError):
        compute_metrics([authored_case()], [CaseObservation("other")])
    report = compute_metrics([], [])
    assert report["metrics"]["failure_rate"]["value"] is None
    assert report["metrics"]["latency"]["p95_ms"]["value"] is None


@pytest.fixture
def frozen_dataset(tmp_path):
    root = tmp_path / "tiny"
    (root / "evaluation").mkdir(parents=True)
    (root / "synthetic_packets").mkdir()
    (root / "synthetic_policies").mkdir()
    cases = [authored_case(), authored_case("b"), authored_case("c")]
    for case, split, family in zip(cases, ("train", "dev", "test"), ("1", "2", "3"), strict=True):
        case["split"], case["template_family"] = split, family
        (root / case["documents"][0]["path"]).write_bytes(case["case_id"].encode())
    policy_path = "synthetic_policies/a.txt"
    (root / policy_path).write_bytes(b"independent policy")
    files = {doc["path"]: doc["sha256"] for case in cases for doc in case["documents"]}
    files[policy_path] = hashlib.sha256((root / policy_path).read_bytes()).hexdigest()
    manifest = {
        "schema_version": 1,
        "count": 3,
        "cases": cases,
        "policies": [{"policy_id": "policy-a", "path": policy_path}],
        "files": files,
        "dataset_hash": inventory_hash(files),
        "label_provenance": "Independent tiny authoring labels",
    }
    path = root / "evaluation/manifest.json"
    path.write_text(json.dumps(manifest))
    return root, path, manifest


def save_manifest(path, manifest):
    path.write_text(json.dumps(manifest))


def test_dataset_reader_hashes_split_and_path_only_boundary(frozen_dataset):
    root, path, manifest = frozen_dataset
    manifest_hash = hashlib.sha256(path.read_bytes()).hexdigest()
    dataset = load_dataset(
        path, expected_dataset_hash=manifest["dataset_hash"], expected_manifest_hash=manifest_hash
    )
    assert dataset.dataset_hash == manifest["dataset_hash"]
    assert dataset.manifest_sha256 == manifest_hash
    assert dataset.cases("test")[0]["case_id"] == "c"
    assert dataset.document_paths(dataset.cases("train")[0]) == [root / "synthetic_packets/a.pdf"]
    copy_of_cases = dataset.cases("train")
    copy_of_cases[0]["expected_fields"]["patient_name"] = "mutated"
    assert dataset.cases("train")[0]["expected_fields"]["patient_name"] == "Synthetic Person"
    with pytest.raises(DatasetError):
        dataset.cases("validation")
    with pytest.raises(DatasetError):
        dataset.document_paths(copy_of_cases[0])


@pytest.mark.parametrize(
    "mutation",
    [
        "patient",
        "family",
        "case_id",
        "case_key",
        "count",
        "split",
        "doc_id",
        "inventory",
        "doc_hash",
        "page",
        "quote",
        "policy",
        "unknown_finding",
    ],
)
def test_reader_rejects_leakage_duplicates_and_bad_labels(frozen_dataset, mutation):
    _, path, manifest = frozen_dataset
    a, b = manifest["cases"][:2]
    if mutation == "patient":
        b["patient_id"] = a["patient_id"]
    elif mutation == "family":
        b["template_family"] = a["template_family"]
    elif mutation == "case_id":
        b["case_id"] = a["case_id"]
    elif mutation == "case_key":
        b["case_key"] = a["case_key"]
    elif mutation == "count":
        manifest["count"] = 100
    elif mutation == "split":
        b["split"] = "heldout"
    elif mutation == "doc_id":
        b["documents"][0]["document_id"] = a["documents"][0]["document_id"]
    elif mutation == "inventory":
        manifest["dataset_hash"] = "0" * 64
    elif mutation == "doc_hash":
        a["documents"][0]["sha256"] = "0" * 64
    elif mutation == "page":
        a["documents"][0]["pages"][0]["page"] = 0
    elif mutation == "quote":
        a["documents"][0]["pages"][0]["fields"]["member_id"]["evidence_quote"] = "wrong"
    elif mutation == "policy":
        a["relevant_policy_ids"] = ["not-in-dataset"]
    else:
        a["expected_findings"] = [{"type": "invented"}]
    save_manifest(path, manifest)
    with pytest.raises(DatasetError):
        load_dataset(path)


def test_reader_hashes_original_files_and_pinned_label_manifest(frozen_dataset):
    root, path, manifest = frozen_dataset
    pinned = hashlib.sha256(path.read_bytes()).hexdigest()
    manifest["cases"][0]["expected_fields"]["patient_name"] = "Changed label"
    save_manifest(path, manifest)
    with pytest.raises(DatasetError, match="Manifest hash"):
        load_dataset(path, expected_manifest_hash=pinned)
    with pytest.raises(DatasetError, match="Pinned dataset"):
        load_dataset(path, expected_dataset_hash="0" * 64)
    (root / "synthetic_packets/a.pdf").write_bytes(b"changed")
    with pytest.raises(DatasetError, match="File hash"):
        load_dataset(path)


@pytest.mark.parametrize(
    "escape",
    [
        "../outside.pdf",
        "/tmp/outside.pdf",
        "synthetic_packets/../../outside.pdf",
        "synthetic_packets\\a.pdf",
    ],
)
def test_reader_rejects_path_traversal(frozen_dataset, escape):
    _, path, manifest = frozen_dataset
    manifest["files"][escape] = hashlib.sha256(b"a").hexdigest()
    manifest["dataset_hash"] = inventory_hash(manifest["files"])
    save_manifest(path, manifest)
    with pytest.raises(DatasetError, match="Unsafe dataset path"):
        load_dataset(path)


def test_reader_rejects_symlink_escape(frozen_dataset):
    root, path, _ = frozen_dataset
    outside = root.parent / "outside.pdf"
    outside.write_bytes(b"a")
    document = root / "synthetic_packets/a.pdf"
    document.unlink()
    document.symlink_to(outside)
    with pytest.raises(DatasetError, match="escapes root"):
        load_dataset(path)


def test_reader_allows_declared_same_case_duplicate_only(frozen_dataset):
    root, path, manifest = frozen_dataset
    original = manifest["cases"][0]["documents"][0]
    duplicate = {
        **copy.deepcopy(original),
        "document_id": "copy",
        "path": "synthetic_packets/copy.pdf",
        "duplicate_of": original["document_id"],
    }
    (root / duplicate["path"]).write_bytes(b"a")
    manifest["cases"][0]["documents"].insert(0, duplicate)
    manifest["files"][duplicate["path"]] = duplicate["sha256"]
    manifest["dataset_hash"] = inventory_hash(manifest["files"])
    save_manifest(path, manifest)
    assert len(load_dataset(path).cases("train")[0]["documents"]) == 2
    duplicate["duplicate_of"] = None
    save_manifest(path, manifest)
    with pytest.raises(DatasetError, match="Undeclared duplicate"):
        load_dataset(path)
    duplicate["duplicate_of"] = original["document_id"]
    manifest["cases"][0]["documents"].remove(duplicate)
    manifest["cases"][1]["documents"].append(duplicate)
    save_manifest(path, manifest)
    with pytest.raises(DatasetError, match="reused across cases"):
        load_dataset(path)


def test_reader_rejects_duplicate_json_keys(frozen_dataset):
    _, path, _ = frozen_dataset
    path.write_text('{"schema_version":1,"schema_version":1}')
    with pytest.raises(DatasetError, match="Duplicate JSON key"):
        load_dataset(path)


def test_runtime_extraction_does_not_import_evaluation_labels():
    # Boundary guard only; no fixture labels or held-out outputs enter processing.
    root = Path(__file__).resolve().parents[1] / "app"
    drivers = {("jobs/worker.py", "app.evaluation.runner")}
    for directory in ("intelligence", "ingestion", "reconciliation", "agent", "jobs", "retrieval"):
        for path in (root / directory).rglob("*.py"):
            relative = path.relative_to(root).as_posix()
            for node in ast.walk(ast.parse(path.read_text())):
                modules = []
                if isinstance(node, ast.Import):
                    modules = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    modules = [node.module or ""]
                for module in modules:
                    imports_evaluation = "evaluation" in module.split(".")
                    assert not imports_evaluation or (relative, module) in drivers, (
                        relative,
                        module,
                    )
