"""Pure evaluation event contracts; no database, workflow or label imports."""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import asdict, dataclass
from typing import Literal

FailureCategory = Literal[
    "ingestion",
    "ocr",
    "classification",
    "extraction",
    "normalization",
    "retrieval",
    "validation",
    "agent",
    "workflow",
]


def category_for(node: str, code: str | None = None) -> str:
    if code and code.startswith("ocr"):
        return "ocr"
    if code and (code.startswith("model") or code == "configuration_unavailable"):
        return "agent"
    return {
        "ingest": "ingestion",
        "parse": "ingestion",
        "ocr": "ocr",
        "classify": "classification",
        "extract": "extraction",
        "normalize": "normalization",
        "reconcile": "normalization",
        "validate_evidence": "validation",
        "retrieve": "retrieval",
        "validate_requirements": "validation",
        "summarize": "agent",
    }.get(node.split(":")[0], "workflow")


@dataclass(frozen=True)
class FailureEvent:
    """One observed failed/interrupted attempt, not a guessed failure cause."""

    node: str
    message: str
    attempt: int = 1
    code: str | None = None
    trace_id: str | None = None
    document_version_id: str | None = None
    page_number: int | None = None

    def __post_init__(self):
        if type(self.attempt) is not int or self.attempt < 1:
            raise ValueError("attempt must be a positive integer")
        if self.page_number is not None and (
            type(self.page_number) is not int or self.page_number < 1
        ):
            raise ValueError("page_number must be a positive integer")


@dataclass(frozen=True)
class CaseEvents:
    """None means unmeasured, including retries (zero requires actual observation).

    Booleans describe a measured per-case outcome, never derived from readiness or
    findings. task_completed must use the runner's declared task/human-event scope.
    Claim counts require an actual assessment of ALL total_claims in that scope.
    latency_ms is measured end-to-end wall time, including failed cases/retries.
    failures is None when attempt telemetry was unavailable, () when checked empty.
    """

    latency_ms: float | None = None
    retry_count: int | None = None
    task_completed: bool | None = None
    corrected: bool | None = None
    escalated: bool | None = None
    unsupported_claims: int | None = None
    total_claims: int | None = None
    failures: tuple[FailureEvent, ...] | None = None

    def __post_init__(self):
        if self.latency_ms is not None and (
            isinstance(self.latency_ms, bool)
            or not math.isfinite(self.latency_ms)
            or self.latency_ms < 0
        ):
            raise ValueError("latency_ms must be finite and nonnegative")
        for key in ("retry_count", "unsupported_claims", "total_claims"):
            value = getattr(self, key)
            if value is not None and (type(value) is not int or value < 0):
                raise ValueError(f"{key} must be a nonnegative integer")
        for key in ("task_completed", "corrected", "escalated"):
            if getattr(self, key) is not None and type(getattr(self, key)) is not bool:
                raise ValueError(f"{key} must be boolean or None")
        if (self.unsupported_claims is None) != (self.total_claims is None):
            raise ValueError("Provide both unsupported_claims and total_claims")
        if self.total_claims is not None and self.unsupported_claims > self.total_claims:
            raise ValueError("Unsupported claims cannot exceed assessed claims")


def summarize_failures(events_by_case: dict[str, CaseEvents]) -> dict:
    records = [
        {"case_id": case_id, "category": category_for(event.node, event.code), **asdict(event)}
        for case_id, events in events_by_case.items()
        for event in (events.failures or ())
    ]
    return {
        "attempts": records,
        "by_category": dict(sorted(Counter(record["category"] for record in records).items())),
        "measured_cases": sum(events.failures is not None for events in events_by_case.values()),
        "unmeasured_cases": sum(events.failures is None for events in events_by_case.values()),
    }
