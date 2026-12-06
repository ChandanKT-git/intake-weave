"""Evaluation-only authoring labels. Never import this module from runtime extraction.

The generator's dataset_hash covers the file-hash inventory, NOT labels. We also
return manifest_sha256; pin expected_manifest_hash when label integrity is required.
No generation, extraction, model invocation, or split selection occurs on import.
"""

from __future__ import annotations

import hashlib
import json
import re
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Literal

Split = Literal["train", "dev", "test"]
SPLITS = ("train", "dev", "test")
KINDS = {
    "referral_form",
    "clinical_note",
    "insurance_card",
    "service_order",
    "lab_report",
    "unknown",
}
FINDING_TYPES = {
    "missing_document",
    "field_conflict",
    "ambiguous_date",
    "unreadable_document",
    "low_quality_document",
    "duplicate_document",
}


class DatasetError(ValueError):
    """The frozen dataset is malformed, unsafe, changed, or leaks across splits."""


def inventory_hash(files: dict[str, str]) -> str:
    """Exactly the generator-v1 canonical JSON inventory digest."""
    data = (json.dumps(files, sort_keys=True, indent=2, ensure_ascii=True) + "\n").encode()
    return hashlib.sha256(data).hexdigest()


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise DatasetError(f"Duplicate JSON key: {key}")
        result[key] = value
    return result


def _require(condition: bool, message: str):
    if not condition:
        raise DatasetError(message)


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _safe_path(root: Path, relative: str) -> Path:
    _require(_text(relative), "File path must be a nonempty string")
    pure = PurePosixPath(relative)
    _require(
        not pure.is_absolute()
        and ".." not in pure.parts
        and "\\" not in relative
        and str(pure) == relative
        and relative != ".",
        f"Unsafe dataset path: {relative}",
    )
    path = (root / relative).resolve()
    _require(path.is_relative_to(root), f"Dataset path escapes root: {relative}")
    _require(path.is_file(), f"Missing dataset file: {relative}")
    return path


@dataclass(frozen=True)
class EvaluationDataset:
    root: Path
    manifest: dict[str, Any]
    manifest_sha256: str

    @property
    def dataset_hash(self) -> str:
        return self.manifest["dataset_hash"]

    def cases(self, split: Split) -> list[dict[str, Any]]:
        if split not in SPLITS:
            raise DatasetError("Select train, dev, or test explicitly")
        return deepcopy([case for case in self.manifest["cases"] if case["split"] == split])

    def document_paths(self, case: dict[str, Any]) -> list[Path]:
        """Only paths, including authored duplicates, should be passed to processing."""
        known = next((c for c in self.manifest["cases"] if c["case_id"] == case["case_id"]), None)
        if known is None or known != case:
            raise DatasetError("Case is not an unchanged member of this dataset")
        return [_safe_path(self.root, doc["path"]) for doc in known["documents"]]


def load_dataset(
    manifest_path: str | Path,
    *,
    expected_dataset_hash: str | None = None,
    expected_manifest_hash: str | None = None,
) -> EvaluationDataset:
    """Validate every split/file before returning any labels (small or 100-case sets).

    Declared same-case duplicate documents are allowed, but never duplicate cases,
    reused document content across cases, or patient/template groups across splits.
    Root is the parent of evaluation/; paths may not escape it, including symlinks.
    """
    path = Path(manifest_path).absolute()
    _require(path.parent.name == "evaluation", "Manifest must be in an evaluation directory")
    root = path.parent.parent.resolve()
    _require(path.resolve().is_relative_to(root), "Manifest escapes dataset root")
    try:
        data = path.read_bytes()
        manifest_hash = hashlib.sha256(data).hexdigest()
        if expected_manifest_hash is not None:
            _require(manifest_hash == expected_manifest_hash, "Manifest hash mismatch")
        manifest = json.loads(data, object_pairs_hook=_unique_object)
        _validate(root, manifest, expected_dataset_hash)
    except DatasetError:
        raise
    except (OSError, KeyError, TypeError, ValueError) as exc:
        raise DatasetError(f"Invalid dataset: {exc}") from exc
    return EvaluationDataset(root, manifest, manifest_hash)


def _validate(root: Path, manifest: dict, expected_hash: str | None):
    _require(isinstance(manifest, dict), "Manifest must be an object")
    _require(
        type(manifest["schema_version"]) is int and manifest["schema_version"] == 1,
        "Unsupported manifest schema",
    )
    _require(_text(manifest["label_provenance"]), "Missing independent label provenance")
    files = manifest["files"]
    _require(isinstance(files, dict) and bool(files), "Empty file inventory")
    _require(inventory_hash(files) == manifest["dataset_hash"], "Dataset hash mismatch")
    if expected_hash is not None:
        _require(manifest["dataset_hash"] == expected_hash, "Pinned dataset hash mismatch")
    resolved_paths = set()
    for relative, digest in files.items():
        _require(
            isinstance(digest, str) and bool(re.fullmatch(r"[0-9a-f]{64}", digest)),
            "Invalid SHA-256",
        )
        path = _safe_path(root, relative)
        _require(path not in resolved_paths, f"Aliased file path: {relative}")
        resolved_paths.add(path)
        _require(
            hashlib.sha256(path.read_bytes()).hexdigest() == digest,
            f"File hash mismatch: {relative}",
        )

    cases = manifest["cases"]
    _require(isinstance(cases, list) and bool(cases), "Cases must be a nonempty list")
    _require(
        type(manifest["count"]) is int and manifest["count"] == len(cases), "Case count mismatch"
    )
    policy_ids, referenced_paths = set(), set()
    for policy in manifest["policies"]:
        _require(
            _text(policy["policy_id"]) and policy["policy_id"] not in policy_ids,
            "Duplicate/invalid policy ID",
        )
        _require(
            policy["path"] in files and policy["path"] not in referenced_paths,
            "Invalid policy path",
        )
        policy_ids.add(policy["policy_id"])
        referenced_paths.add(policy["path"])
    case_ids, case_keys, doc_ids = set(), set(), set()
    groups: dict[tuple[str, str], str] = {}
    content_owners: dict[str, str] = {}
    for case in cases:
        case_id, split = case["case_id"], case["split"]
        _require(_text(case_id) and case_id not in case_ids, "Duplicate/invalid case ID")
        _require(
            _text(case["case_key"]) and case["case_key"] not in case_keys,
            "Duplicate/invalid case key",
        )
        case_ids.add(case_id)
        case_keys.add(case["case_key"])
        _require(split in SPLITS, f"Invalid split: {split}")
        for group in ("patient_id", "template_family"):
            _require(_text(case[group]), f"Missing {group}")
            key = (group, case[group])
            _require(key not in groups or groups[key] == split, f"{group} leakage: {case[group]}")
            groups[key] = split
        relevant = case["relevant_policy_ids"]
        _require(
            isinstance(relevant, list)
            and len(set(relevant)) == len(relevant)
            and set(relevant) <= policy_ids,
            "Invalid relevant policy IDs",
        )
        _require(isinstance(case["expected_fields"], dict), "Invalid expected fields")
        for name, value in case["expected_fields"].items():
            _require(
                _text(name) and (value is None or isinstance(value, str)), "Invalid field label"
            )
        _require(isinstance(case["expected_findings"], list), "Invalid findings")
        for finding in case["expected_findings"]:
            _require(finding["type"] in FINDING_TYPES, "Unsupported expected finding type")
            if finding["type"] in {"field_conflict", "ambiguous_date"}:
                _require(_text(finding.get("field")), "Finding requires a field")
            else:
                _require(finding.get("document_type") in KINDS, "Finding requires a document type")
        documents = case["documents"]
        _require(isinstance(documents, list) and bool(documents), "Case has no documents")
        _require(all(isinstance(doc, dict) for doc in documents), "Invalid document labels")
        originals, hashes = {}, set()
        # Originals first: the manifest need not place a duplicate after its source.
        for doc in sorted(documents, key=lambda d: bool(d.get("duplicate_of"))):
            doc_id, digest, relative = doc["document_id"], doc["sha256"], doc["path"]
            _require(_text(doc_id) and doc_id not in doc_ids, "Duplicate/invalid document ID")
            doc_ids.add(doc_id)
            _require(
                relative in files and relative not in referenced_paths,
                "Reused/unlisted document path",
            )
            referenced_paths.add(relative)
            _require(files[relative] == digest, "Document hash differs from inventory")
            _require(
                digest not in content_owners or content_owners[digest] == case_id,
                "Document content reused across cases",
            )
            content_owners[digest] = case_id
            duplicate = doc.get("duplicate_of")
            if duplicate:
                source = originals.get(duplicate)
                _require(source is not None and source["sha256"] == digest, "Invalid duplicate_of")
                _require(
                    all(
                        doc[key] == source[key]
                        for key in ("pages", "document_type", "expected_document_types")
                    ),
                    "Duplicate labels differ",
                )
            else:
                _require(digest not in hashes, "Undeclared duplicate document")
                originals[doc_id] = doc
                hashes.add(digest)
            pages = doc["pages"]
            _require(isinstance(pages, list) and bool(pages), "Document has no page labels")
            _require(
                all(type(p["page"]) is int for p in pages)
                and [p["page"] for p in pages] == list(range(1, len(pages) + 1)),
                "Page labels must be contiguous and one-based",
            )
            kinds = [p["document_type"] for p in pages]
            _require(all(kind in KINDS for kind in kinds), "Invalid page kind")
            _require(doc["expected_document_types"] == kinds, "Page classification labels differ")
            expected_kind = kinds[0] if len(set(kinds)) == 1 else "mixed"
            _require(doc["document_type"] == expected_kind, "Invalid document classification label")
            for page in pages:
                _require(isinstance(page["fields"], dict), "Invalid page field labels")
                for name, field in page["fields"].items():
                    _require(_text(name) and field["page"] == page["page"], "Invalid field page")
                    _require(
                        _text(field["raw_value"]) and _text(field["evidence_quote"]),
                        "Missing exact evidence label",
                    )
                    _require(
                        field["raw_value"] in field["evidence_quote"],
                        "Raw value absent from authoring quote",
                    )
                    _require(
                        field["value"] is None or isinstance(field["value"], str),
                        "Invalid authoring value",
                    )
    _require(referenced_paths == set(files), "Unreferenced files in inventory")
