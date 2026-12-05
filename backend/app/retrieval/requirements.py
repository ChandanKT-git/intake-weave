"""Strict synthetic BASELINE grammar. Unrecognized prose is never silently dropped."""

import re
from dataclasses import dataclass
from datetime import date

from app.core.contracts import DocumentKind
from app.intelligence.extractor import LABELS
from app.intelligence.normalizer import normalize
from app.retrieval.chunker import Passage

PARSER_VERSION = "synthetic-lines-1"
DISCLAIMER = "Synthetic demo only"
NON_REQUIREMENTS = {
    DISCLAIMER,
    "Administrative completeness checklist for fictional demo packets only.",
    "Not a clinical guideline, benefit promise or coverage determination.",
}
METADATA = {"ID", "Version", "Service", "Payer", "Effective from"}


@dataclass(frozen=True)
class ParsedRequirement:
    passage: Passage
    kind: str
    target: str
    explanation: str


@dataclass(frozen=True)
class ParsedPolicy:
    policy_key: str
    declared_version: str
    service: str
    payer: str
    effective_from: date
    requirements: list[ParsedRequirement]


def parse_requirements(passages: list[Passage]) -> ParsedPolicy:
    metadata = {}
    requirements = []
    if not any(p.quote.strip() == DISCLAIMER for p in passages):
        raise ValueError(
            "The policy must include the exact synthetic disclaimer: Synthetic demo only"
        )
    for passage in passages:
        line = passage.quote.strip()
        if line in NON_REQUIREMENTS:
            continue
        key, separator, value = line.partition(":")
        value = value.strip()
        if separator and key in METADATA:
            if key in metadata or not value:
                raise ValueError(f"Policy metadata {key} must occur exactly once and be nonempty.")
            metadata[key] = value
            continue
        kind, target = "unsupported", value or line
        if key == "Required document" and value in {
            k.value for k in DocumentKind if k != DocumentKind.UNKNOWN
        }:
            kind = "document"
        elif key == "Required field" and value in LABELS:
            kind = "field"
        requirements.append(
            ParsedRequirement(
                passage,
                kind,
                target,
                "Exact BASELINE presence requirement."
                if kind != "unsupported"
                else "Unsupported policy language; independent interpretation is required. No rule was inferred.",
            )
        )
    if metadata.keys() != METADATA:
        raise ValueError("Policy requires ID, Version, Service, Payer and Effective from metadata.")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}", metadata["ID"]):
        raise ValueError("Policy ID must be a simple 1–100 character identifier.")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", metadata["Effective from"]):
        raise ValueError("Effective from must be an ISO calendar date (YYYY-MM-DD).")
    effective = date.fromisoformat(metadata["Effective from"])
    service = normalize("requested_service", metadata["Service"])
    payer = normalize("payer", metadata["Payer"])
    if not service.value or not payer.value or max(map(len, metadata.values())) > 200:
        raise ValueError("Policy metadata must contain bounded, usable service and payer values.")
    if not requirements:
        raise ValueError("A policy must contain at least one requirement.")
    return ParsedPolicy(
        metadata["ID"], metadata["Version"], service.value, payer.value, effective, requirements
    )
