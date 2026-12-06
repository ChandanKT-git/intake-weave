"""Pure, independently callable scoring of PacketResult against authoring labels.

No pipeline/model calls. Supply one CaseObservation per attempted authoring case;
missing observations become failed cases rather than disappearing. The runner maps
retrieved chunks to actual policy IDs and supplies measured operational events.
All report values are JSON-compatible; undefined values are None with status N/A.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from app.core.contracts import DocumentKind, PacketResult
from app.evaluation.failures import CaseEvents, summarize_failures
from app.intelligence.normalizer import NORMALIZER_VERSION, normalize

PAGE_CLASSES = tuple(kind.value for kind in DocumentKind)
DOCUMENT_CLASSES = (*PAGE_CLASSES, "mixed")
CRITICAL_FIELDS = (
    "patient_name",
    "date_of_birth",
    "member_id",
    "payer",
    "requested_service",
    "referring_provider",
)
ABSTAIN = "__abstain__"


@dataclass(frozen=True)
class CaseObservation:
    """case_id is the AUTHORING case ID (runtime result IDs may differ).

    None retrieval means no retrieval measurement; () means measured empty ranking.
    Requirement labels, when available, are case['expected_requirements']: {id: status};
    requirement_results uses the same IDs/statuses. Do not infer labels from policies.
    A failed result may contain genuine partial outputs, which are still scored.
    """

    case_id: str
    result: PacketResult | None = None
    retrieved_policy_ids: Sequence[str] | None = None
    requirement_results: Mapping[str, str] | None = None
    events: CaseEvents = field(default_factory=CaseEvents)

    @property
    def failed(self) -> bool:
        return self.result is None or self.result.status == "Failed"


def ratio(
    numerator: float, denominator: int, *, reason: str = "No eligible observations", **details
) -> dict:
    return {
        "value": numerator / denominator if denominator else None,
        "numerator": numerator,
        "denominator": denominator,
        "status": "measured" if denominator else "N/A",
        "reason": None if denominator else reason,
        **details,
    }


def _prf(tp: int, fp: int, fn: int) -> dict:
    return {
        "precision": ratio(tp, tp + fp, reason="No positive predictions"),
        "recall": ratio(tp, tp + fn, reason="No positive labels"),
        "f1": ratio(2 * tp, 2 * tp + fp + fn, reason="No positive labels or predictions"),
        "tp": tp,
        "fp": fp,
        "fn": fn,
    }


def classification_metrics(
    expected: Sequence[str],
    predicted: Sequence[str | None],
    *,
    classes: Sequence[str],
) -> dict:
    """Fixed explicit macro denominator: every supplied class, absent classes F1=0.

    None is an abstention. 'unknown' is a real class AND a reported abstention;
    correct gold unknown predictions remain correct. Extra units have gold ABSTAIN.
    """
    if len(expected) != len(predicted) or not classes or len(set(classes)) != len(classes):
        raise ValueError("Aligned labels and distinct, explicit classes are required")
    if any(label not in {*classes, ABSTAIN} for label in expected):
        raise ValueError("Unexpected gold classification")
    if any(label is not None and label not in {*classes, ABSTAIN} for label in predicted):
        raise ValueError("Unexpected predicted classification")
    per_class = {}
    for label in classes:
        tp = sum(g == label and p == label for g, p in zip(expected, predicted, strict=True))
        fp = sum(g != label and p == label for g, p in zip(expected, predicted, strict=True))
        fn = sum(g == label and p != label for g, p in zip(expected, predicted, strict=True))
        per_class[label] = {**_prf(tp, fp, fn), "support": tp + fn}
    macro = sum(row["f1"]["value"] or 0.0 for row in per_class.values())
    return {
        "accuracy": ratio(
            sum(g == p and g != ABSTAIN for g, p in zip(expected, predicted, strict=True)),
            len(expected),
        ),
        "macro_f1": ratio(
            macro, len(classes) if expected else 0, classes=list(classes), absent_class_f1=0
        ),
        "per_class": per_class,
        "abstentions": sum(p in (None, ABSTAIN, "unknown") for p in predicted),
        "missing_predictions": sum(p in (None, ABSTAIN) for p in predicted),
        "unknown_predictions": sum(p == "unknown" for p in predicted),
    }


def ranking_metrics(
    relevant_policy_ids: Sequence[str], ranked_policy_ids: Sequence[str], *, k: int = 5
) -> dict:
    """Binary relevance; deduplicate actual policy IDs preserving their first rank.

    Recall and nDCG are at K; MRR uses the entire supplied ranking (no invented tail).
    A query with no relevant labels is N/A, not a perfect or zero-valued query.
    """
    if type(k) is not int or k < 1:
        raise ValueError("k must be a positive integer")
    if any(not isinstance(v, str) or not v for v in [*relevant_policy_ids, *ranked_policy_ids]):
        raise ValueError("Rankings must contain actual nonempty policy IDs")
    relevant = set(relevant_policy_ids)
    ranked = list(dict.fromkeys(ranked_policy_ids))
    hits = [index for index, policy_id in enumerate(ranked, 1) if policy_id in relevant]
    dcg = sum(1 / math.log2(index + 1) for index in hits if index <= k)
    ideal = sum(1 / math.log2(index + 1) for index in range(1, min(k, len(relevant)) + 1))
    return {
        "recall_at_k": ratio(
            sum(index <= k for index in hits), len(relevant), reason="No relevant policy labels"
        ),
        "mrr": ratio(
            1 / hits[0] if hits else 0, int(bool(relevant)), reason="No relevant policy labels"
        ),
        "ndcg_at_k": {
            "value": dcg / ideal if ideal else None,
            "numerator": dcg,
            "denominator": ideal,
            "status": "measured" if ideal else "N/A",
            "reason": None if ideal else "No relevant policy labels",
        },
        "k": k,
        "ranked_policy_ids": ranked,
        "duplicate_ids_removed": len(ranked_policy_ids) - len(ranked),
    }


def _normalized(name: str, value: str | None) -> str | None:
    return normalize(name, value).value if value is not None else None


def _fields(case: dict, observation: CaseObservation) -> dict:
    gold = {name: _normalized(name, value) for name, value in case["expected_fields"].items()}
    items = observation.result.fields if observation.result else []
    # Duplicate consolidated fields are a contract error, not a last-write-wins score.
    if len({item.field for item in items}) != len(items):
        raise ValueError("Duplicate consolidated field predictions")
    predicted = {item.field: _normalized(item.field, item.value) for item in items}
    # Invalid non-null output is still a positive claim; it cannot disappear during normalization.
    claimed = {item.field for item in items if item.value is not None}
    tp = sum(
        name in claimed and value is not None and predicted.get(name) == value
        for name, value in gold.items()
    )
    positive_gold = sum(value is not None for value in gold.values())
    correct = sum(
        (value is not None and name in claimed and predicted.get(name) == value)
        or (value is None and name not in claimed and not observation.failed)
        for name, value in gold.items()
    )
    critical = [name for name in CRITICAL_FIELDS if name in gold]
    critical_errors = sum(
        observation.failed
        and gold[name] is None
        or (gold[name] is not None and (name not in claimed or predicted.get(name) != gold[name]))
        or (gold[name] is None and name in claimed)
        for name in critical
    )
    extras = len(claimed - gold.keys())
    return {
        "tp": tp,
        "fp": len(claimed) - tp,
        "fn": positive_gold - tp,
        "correct": correct,
        "slots": len(gold) + extras,
        "exact": int(not observation.failed and correct == len(gold) and not extras),
        "abstentions": sum(name not in claimed for name in gold),
        "expected_abstentions": sum(value is None for value in gold.values()),
        "critical_errors": critical_errors,
        "critical_slots": len(critical),
    }


def _classification(case: dict, result: PacketResult | None) -> tuple[list, list, list, list]:
    gold_docs = {doc["sha256"]: doc for doc in case["documents"] if not doc.get("duplicate_of")}
    actual_docs = {}
    for doc in result.documents if result else []:
        if doc.sha256 in actual_docs:
            raise ValueError("Duplicate runtime document content; use duplicate_names")
        actual_docs[doc.sha256] = doc
    doc_gold, doc_pred, page_gold, page_pred = [], [], [], []
    for digest in sorted(gold_docs.keys() | actual_docs.keys()):
        gold, actual = gold_docs.get(digest), actual_docs.get(digest)
        kinds = {page.kind.value for page in actual.pages} if actual else set()
        kind = next(iter(kinds)) if len(kinds) == 1 else ("mixed" if kinds else None)
        doc_gold.append(gold["document_type"] if gold else ABSTAIN)
        doc_pred.append(kind)
        gpages = {page["page"]: page["document_type"] for page in gold["pages"]} if gold else {}
        ppages = {page.page_number: page.kind.value for page in actual.pages} if actual else {}
        if actual and len(ppages) != len(actual.pages):
            raise ValueError("Duplicate runtime page number")
        for number in sorted(gpages.keys() | ppages.keys()):
            page_gold.append(gpages.get(number, ABSTAIN))
            page_pred.append(ppages.get(number))
    return doc_gold, doc_pred, page_gold, page_pred


def _evidence(case: dict, result: PacketResult | None) -> dict:
    gold_slots, gold_page, gold_exact = Counter(), Counter(), Counter()
    for doc in case["documents"]:
        if doc.get("duplicate_of"):
            continue
        for page in doc["pages"]:
            for name, label in page["fields"].items():
                slot = (doc["sha256"], page["page"], name)
                gold_slots[slot] += 1
                gold_page[(*slot, label["raw_value"])] += 1
                gold_exact[(*slot, label["raw_value"], label["evidence_quote"])] += 1
    docs = {doc.version_id: doc for doc in result.documents} if result else {}
    pred_slots, pred_page, pred_exact = Counter(), Counter(), Counter()
    observations = result.observations if result else []
    for item in observations:
        ev = item.evidence
        doc = docs.get(ev.document_version_id)
        slot = (doc.sha256 if doc else "__unknown_document__", ev.page_number, item.field)
        pred_slots[slot] += 1
        page_exists = doc and any(
            page.page_number == ev.page_number and page.id == ev.page_id for page in doc.pages
        )
        if page_exists:
            pred_page[(*slot, item.raw_value)] += 1
            if ev.verified:
                pred_exact[(*slot, item.raw_value, ev.quote)] += 1
    return {
        "exact": sum((gold_exact & pred_exact).values()),
        "page": sum((gold_page & pred_page).values()),
        "expected": sum(gold_slots.values()),
        "predicted": len(observations),
        "slots": sum(gold_slots.values()) + sum((pred_slots - gold_slots).values()),
        "unverified": sum(not item.evidence.verified for item in observations),
    }


def _expected_findings(case: dict) -> set[tuple]:
    keys = set()
    for finding in case["expected_findings"]:
        kind, name, doc = finding["type"], finding.get("field"), finding.get("document_type")
        if kind in {"field_conflict", "ambiguous_date"}:
            keys.add(("conflict" if kind == "field_conflict" else "ambiguous", name, None))
        elif kind in {"unreadable_document", "low_quality_document"}:
            keys.add(("quality", None, doc))
        elif kind in {"missing_document", "duplicate_document"}:
            keys.add((kind, None, doc))
        else:
            raise ValueError(f"Unmapped expected finding type: {kind}")
    return keys


def _actual_findings(result: PacketResult | None) -> tuple[set[tuple], int]:
    keys, excluded_policy = set(), 0
    if result is None:
        return keys, excluded_policy
    docs = {doc.version_id: doc for doc in result.documents}
    for finding in result.findings:
        if finding.category == "policy":
            excluded_policy += 1  # Requirements have a separate label space/metric.
        elif finding.field is not None:
            keys.add((finding.category, finding.field, None))
        elif finding.category == "quality":
            kinds = {
                page.kind.value
                for version in finding.document_version_ids
                if version in docs
                for page in docs[version].pages
            }
            for kind in kinds or {"unknown"}:
                keys.add(("quality", None, kind))
        elif finding.category == "missing":
            # PacketResult has no structured missing-document kind; only these exact
            # reconciliation titles are supported. Unmapped output remains a false positive.
            kind = next(
                (
                    kind
                    for kind in PAGE_CLASSES
                    if finding.title == f"Missing {kind.replace('_', ' ')}"
                ),
                None,
            )
            keys.add(("missing_document", None, kind or f"unmapped:{finding.title}"))
        else:
            keys.add((finding.category, None, finding.title))
    for doc in result.documents:
        if doc.duplicate_names:
            for kind in {page.kind.value for page in doc.pages}:
                keys.add(("duplicate_document", None, kind))
    return keys, excluded_policy


def compute_metrics(
    cases: Sequence[dict[str, Any]],
    observations: Sequence[CaseObservation],
    *,
    k: int = 5,
) -> dict:
    """Score exactly the supplied frozen split; does NOT select or execute cases.

    Rates are micro unless marked query/case means. Per-case rows keep failures and
    sufficient counts for inspection. Missing retrieval on a successful case makes
    aggregate ranking N/A (not a silently excluded query); failed unmeasured ranking
    is an empty ranking, so failed cases with relevant labels count as zero.
    """
    if type(k) is not int or k < 1:
        raise ValueError("k must be a positive integer")
    by_id = {item.case_id: item for item in observations}
    ids = [case["case_id"] for case in cases]
    if len(set(ids)) != len(ids) or len(by_id) != len(observations):
        raise ValueError("Duplicate case/observation IDs")
    if by_id.keys() - set(ids):
        raise ValueError("Observation is not in the selected cases")
    fields, evidence = Counter(), Counter()
    doc_gold, doc_pred, page_gold, page_pred = [], [], [], []
    match_counts = Counter()
    rows, ranked_rows, events = [], [], {}
    missing_rankings = failed = req_correct = req_count = req_abstentions = 0
    for case in cases:
        observation = by_id.get(case["case_id"], CaseObservation(case["case_id"]))
        failed += observation.failed
        events[case["case_id"]] = observation.events
        fcounts, ecounts = _fields(case, observation), _evidence(case, observation.result)
        fields.update(fcounts)
        evidence.update(ecounts)
        dg, dp, pg, pp = _classification(case, observation.result)
        doc_gold.extend(dg)
        doc_pred.extend(dp)
        page_gold.extend(pg)
        page_pred.extend(pp)
        expected_findings = _expected_findings(case)
        actual_findings, excluded = _actual_findings(observation.result)
        matches = {
            "tp": len(expected_findings & actual_findings),
            "fp": len(actual_findings - expected_findings),
            "fn": len(expected_findings - actual_findings),
            "excluded_policy_findings": excluded,
        }
        match_counts.update(matches)
        ranking = None
        if observation.retrieved_policy_ids is not None or observation.failed:
            ranking = ranking_metrics(
                case["relevant_policy_ids"], observation.retrieved_policy_ids or (), k=k
            )
            ranked_rows.append(ranking)
        elif case["relevant_policy_ids"]:
            missing_rankings += 1
        requirements = case.get("expected_requirements")
        if requirements is not None:
            if not isinstance(requirements, dict) or any(
                not isinstance(v, str) for v in requirements.values()
            ):
                raise ValueError("expected_requirements must map requirement IDs to status strings")
            predicted = observation.requirement_results or {}
            req_count += len(requirements)
            req_correct += sum(predicted.get(key) == value for key, value in requirements.items())
            req_abstentions += sum(key not in predicted for key in requirements)
        rows.append(
            {
                "case_id": case["case_id"],
                "failed": observation.failed,
                "missing_observation": case["case_id"] not in by_id,
                "fields": fcounts,
                "evidence": ecounts,
                "mismatches": matches,
                "missing_findings": sorted(expected_findings - actual_findings, key=str),
                "unexpected_findings": sorted(actual_findings - expected_findings, key=str),
                "retrieval": ranking,
            }
        )
    retrieval = {"k": k, "unmeasured_eligible_cases": missing_rankings}
    for key in ("recall_at_k", "mrr", "ndcg_at_k"):
        values = [row[key]["value"] for row in ranked_rows if row[key]["value"] is not None]
        retrieval[key] = ratio(sum(values), len(values), reason="No relevant policy labels")
        retrieval[key]["eligible_cases"] = len(values) + missing_rankings
        if missing_rankings:
            retrieval[key].update(
                value=None,
                status="N/A",
                reason="Retrieval unmeasured for eligible successful cases",
            )
    event_list = list(events.values())
    operational = {}
    for name, attr in (
        ("task_completion_rate", "task_completed"),
        ("correction_rate", "corrected"),
        ("escalation_rate", "escalated"),
    ):
        values = [getattr(event, attr) for event in event_list if getattr(event, attr) is not None]
        operational[name] = ratio(
            sum(values),
            len(values),
            reason="No measured outcome signals",
            unmeasured_cases=len(cases) - len(values),
        )
    claims = [event for event in event_list if event.total_claims is not None]
    operational["unsupported_claim_rate"] = ratio(
        sum(event.unsupported_claims for event in claims),
        sum(event.total_claims for event in claims),
        reason="No assessed claims",
        measured_cases=len(claims),
        unmeasured_cases=len(cases) - len(claims),
    )
    latencies = sorted(event.latency_ms for event in event_list if event.latency_ms is not None)
    latency = {
        "mean_ms": ratio(
            sum(latencies),
            len(latencies),
            reason="No measured latency",
            unmeasured_cases=len(cases) - len(latencies),
        ),
        "p95_ms": {
            "value": latencies[math.ceil(0.95 * len(latencies)) - 1] if latencies else None,
            "denominator": len(latencies),
            "status": "measured" if latencies else "N/A",
            "reason": None if latencies else "No measured latency",
            "method": "nearest_rank",
            "unmeasured_cases": len(cases) - len(latencies),
        },
    }
    retries = [event.retry_count for event in event_list if event.retry_count is not None]
    return {
        "methodology": {
            "normalization": {
                "version": NORMALIZER_VERSION,
                "rules": "Shared pure conservative normalization on authoring expected_fields and predicted values: NFKC/whitespace; casefold text; uppercase codes; remove spaces/hyphens from member IDs; ISO/calendar dates, ambiguous dates abstain. No extractor-derived labels.",
            },
            "fields": "Consolidated expected_fields; non-null wrong values are FP+FN; omitted non-null values FN. Invalid non-null claims remain FP. Null labels require abstention. Exact match is per case, failed cases never exact. Critical errors include missing values.",
            "classification": "Unique source SHA-256 documents/pages; declared copies excluded. Mixed document kind derived from page kinds. Extra units are incorrect. Fixed macro classes include absent classes with F1=0.",
            "evidence": "Exact quote/raw + verified flag and matching source hash/page/page_id. Page correctness matches field/raw/source/page/page_id without requiring quote/verified. One-to-one counts; correctness denominator expected source-field slots plus extra/duplicate predicted slots; recall includes missing/failed cases.",
            "findings": "Logical unique keys. field_conflict -> conflict/field; ambiguous_date -> ambiguous/field; low_quality_document and unreadable_document -> quality/document kind; missing_document -> exact 'Missing <kind>' runtime title; duplicate_document -> duplicate_names. Policy findings excluded; other output keys remain false positives.",
            "retrieval": "Actual policy IDs supplied by runner; first-occurrence deduplication. Binary Recall@K/nDCG@K, MRR over supplied ranking; macro mean over queries with relevant labels. Unmeasured success makes aggregate N/A; unmeasured failed case is empty ranking.",
            "events": "Measured signals only, denominator = observed cases or assessed claims; unknown human outcomes never inferred. Failure = absent result or Failed status. Partial failed outputs scored. P95 nearest rank; latency includes measured failures.",
            "critical_fields": list(CRITICAL_FIELDS),
        },
        "case_count": len(cases),
        "metrics": {
            "document_classification": classification_metrics(
                doc_gold, doc_pred, classes=DOCUMENT_CLASSES
            ),
            "page_classification": classification_metrics(
                page_gold, page_pred, classes=PAGE_CLASSES
            ),
            "fields": {
                **_prf(fields["tp"], fields["fp"], fields["fn"]),
                "accuracy": ratio(fields["correct"], fields["slots"]),
                "exact_match": ratio(fields["exact"], len(cases)),
                "critical_error_rate": ratio(fields["critical_errors"], fields["critical_slots"]),
                "abstentions": fields["abstentions"],
                "expected_abstentions": fields["expected_abstentions"],
            },
            "evidence": {
                "exact_correctness": ratio(evidence["exact"], evidence["slots"]),
                "page_correctness": ratio(evidence["page"], evidence["slots"]),
                "exact_precision": ratio(evidence["exact"], evidence["predicted"]),
                "exact_recall": ratio(evidence["exact"], evidence["expected"]),
                "unverified_predictions": evidence["unverified"],
                "expected": evidence["expected"],
                "predicted": evidence["predicted"],
            },
            "mismatches": {
                **_prf(match_counts["tp"], match_counts["fp"], match_counts["fn"]),
                "excluded_policy_findings": match_counts["excluded_policy_findings"],
            },
            "retrieval": retrieval,
            "requirement_accuracy": ratio(
                req_correct,
                req_count,
                reason="No independent requirement labels",
                abstentions=req_abstentions,
            ),
            **operational,
            "failure_rate": ratio(failed, len(cases)),
            "retries_per_case": ratio(
                sum(retries),
                len(retries),
                reason="Retry counts unmeasured",
                total_retries=sum(retries) if retries else None,
                unmeasured_cases=len(cases) - len(retries),
            ),
            "latency": latency,
            "monetary_cost": {
                "value": None,
                "status": "N/A",
                "denominator": 0,
                "reason": "No monetary cost measurement supplied; local execution is not claimed to be free",
            },
        },
        "failures": summarize_failures(events),
        "cases": rows,
    }
