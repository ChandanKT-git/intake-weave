"""Dataset authoring tests deliberately do not import the runtime pipeline."""

import hashlib
import importlib.util
import json
import subprocess
import sys
from collections import Counter
from pathlib import Path

import fitz
import pytest
from PIL import Image

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "generate_dataset.py"
SPEC = importlib.util.spec_from_file_location("dataset_generator", SCRIPT)
generator = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(generator)


@pytest.fixture(scope="module")
def small_dataset(tmp_path_factory):
    root = tmp_path_factory.mktemp("synthetic-small")
    return root, generator.generate_dataset(root)


@pytest.fixture(scope="module")
def large_dataset(tmp_path_factory):
    root = tmp_path_factory.mktemp("synthetic-large")
    return root, generator.generate_dataset(root, count=100)


def disk_hashes(root):
    return {
        str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in root.rglob("*")
        if path.is_file()
    }


def test_deterministic_across_directories_and_frozen_noop(small_dataset, tmp_path):
    root, manifest = small_dataset
    before = {path: path.stat().st_mtime_ns for path in root.rglob("*") if path.is_file()}
    assert generator.generate_dataset(tmp_path) == manifest
    assert disk_hashes(root) == disk_hashes(tmp_path)
    assert generator.generate_dataset(root) == manifest
    assert before == {path: path.stat().st_mtime_ns for path in before}
    hashes = disk_hashes(root)
    hashes.pop("evaluation/manifest.json")
    assert hashes == manifest["files"]
    assert generator.sha256(generator.json_bytes(hashes)) == manifest["dataset_hash"]
    loaded = json.loads((root / "evaluation" / "manifest.json").read_text())
    assert loaded == manifest


def test_frozen_dataset_refuses_different_count_seed_and_tampering(tmp_path):
    generator.generate_dataset(tmp_path, count=1)
    original = disk_hashes(tmp_path)
    for kwargs in ({"count": 2}, {"count": 1, "seed": 42}):
        with pytest.raises(FileExistsError, match="--output elsewhere"):
            generator.generate_dataset(tmp_path, **kwargs)
        assert disk_hashes(tmp_path) == original
    packet = next((tmp_path / "synthetic_packets").rglob("*.pdf"))
    packet.write_bytes(b"do not silently replace")
    with pytest.raises(FileExistsError, match="refusing overwrite"):
        generator.generate_dataset(tmp_path, count=1)
    assert packet.read_bytes() == b"do not silently replace"


def test_split_groups_and_bucket_proportions(large_dataset):
    _, manifest = large_dataset
    cases = manifest["cases"]
    assert Counter(case["split"] for case in cases) == {"train": 60, "dev": 20, "test": 20}
    groups = {}
    for split in ("train", "dev", "test"):
        rows = [case for case in cases if case["split"] == split]
        expected = {
            "clean": len(rows) * 4 // 10,
            "missing": len(rows) * 2 // 10,
            "conflict": len(rows) * 2 // 10,
            "low_quality": len(rows) * 2 // 10,
        }
        assert Counter(case["bucket"] for case in rows) == expected
        groups[split] = {
            "families": {row["template_family"] for row in rows},
            "patients": {row["patient_id"] for row in rows},
            "names": {row["expected_fields"]["patient_name"] for row in rows},
        }
    for left, right in (("train", "dev"), ("train", "test"), ("dev", "test")):
        for key in ("families", "patients", "names"):
            assert groups[left][key].isdisjoint(groups[right][key])
    assert len(set.union(*(group["families"] for group in groups.values()))) == 5


def test_default_mix_missing_conflicts_duplicates_and_mixed_pages(small_dataset):
    root, manifest = small_dataset
    assert Counter(case["bucket"] for case in manifest["cases"]) == {
        "clean": 4,
        "missing": 2,
        "conflict": 2,
        "low_quality": 2,
    }
    duplicates, mixed = [], []
    for case in manifest["cases"]:
        docs = case["documents"]
        types = {page["document_type"] for doc in docs for page in doc["pages"]}
        if case["bucket"] == "missing":
            assert "service_order" not in types
            assert {
                "type": "missing_document",
                "field": None,
                "document_type": "service_order",
            } in case["expected_findings"]
        else:
            assert set(generator.DOCUMENT_FIELDS) - {"lab_report"} <= types
        for doc in docs:
            for page in doc["pages"]:
                for name, field in page["fields"].items():
                    if (
                        case["bucket"] == "conflict"
                        and page["document_type"] == "insurance_card"
                        and name == "member_id"
                    ):
                        assert field["value"] == case["expected_fields"][name] + "X"
                    else:
                        assert field["value"] == case["expected_fields"][name]
            if doc["duplicate_of"]:
                original = next(item for item in docs if item["document_id"] == doc["duplicate_of"])
                assert (root / original["path"]).read_bytes() == (root / doc["path"]).read_bytes()
                assert original["sha256"] == doc["sha256"]
                assert any(f["type"] == "duplicate_document" for f in case["expected_findings"])
                duplicates.append(doc)
            if doc["document_type"] == "mixed":
                assert doc["expected_document_types"] == ["clinical_note", "lab_report"]
                mixed.append(doc)
    assert len(duplicates) == len(mixed) == 1


def test_independent_page_field_evidence_matches_readable_pdf_text(large_dataset):
    root, manifest = large_dataset
    seen_aliases = {field: set() for field in generator.ALIASES}
    for case in manifest["cases"]:
        for doc in case["documents"]:
            path = root / doc["path"]
            assert doc["sha256"] == generator.sha256(path.read_bytes())
            assert doc["expected_document_types"] == [
                page["document_type"] for page in doc["pages"]
            ]
            if path.suffix != ".pdf":
                continue
            with fitz.open(path) as pdf:
                assert len(pdf) == len(doc["pages"])
                for page_label, page in zip(doc["pages"], pdf, strict=True):
                    text = page.get_text()
                    if not page_label["text_extractable"]:
                        assert not text.strip()
                        assert page.get_images()
                        continue
                    assert generator.NOTICE in text
                    assert page_label["title"] in text
                    for field_name, field in page_label["fields"].items():
                        assert field["page"] == page.number + 1 == page_label["page"]
                        assert field["evidence_quote"] in text.splitlines()
                        alias, value = field["evidence_quote"].split(": ", 1)
                        assert value == field["raw_value"]
                        seen_aliases[field_name].add(alias)
    for field, aliases in generator.ALIASES.items():
        assert seen_aliases[field] == set(aliases)


def test_labels_are_authored_without_pdf_extraction(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("The generator must never derive labels from extracted text")

    monkeypatch.setattr(fitz.Page, "get_text", forbidden)
    manifest, files = generator.build_dataset(count=10)
    assert manifest["cases"][0]["expected_fields"]["patient_name"] == "Synthetic Patient 0001"
    assert [name for name in files if name.endswith(".json")] == ["evaluation/manifest.json"]
    assert not any(name.endswith(".md") for name in files)
    assert "no pipeline outputs" in manifest["label_provenance"]


def test_actual_rasters_unreadable_and_ambiguous_examples(small_dataset):
    root, manifest = small_dataset
    scan_count = unreadable_count = ambiguous_count = 0
    for case in manifest["cases"]:
        ambiguous_count += any(f["type"] == "ambiguous_date" for f in case["expected_findings"])
        for doc in case["documents"]:
            for page in doc["pages"]:
                if page["text_extractable"]:
                    continue
                scan_count += 1
                path = root / doc["path"]
                if path.suffix == ".png":
                    with Image.open(path) as image:
                        assert image.width >= 900 and image.height >= 1100
                        # The rasterized title/safety banner contains real rendered glyphs.
                        assert image.crop((50, 25, 500, 80)).convert("L").getextrema()[0] < 100
                        assert image.crop((50, 25, 500, 80)).convert("L").getextrema()[1] > 240
                else:
                    with fitz.open(path) as pdf:
                        assert not pdf[0].get_text().strip()
                        assert len(pdf[0].get_images()) == 1
                        pixmap = pdf[0].get_pixmap()
                        assert len(set(pixmap.samples)) > 2
                if page["quality"] == "unreadable":
                    unreadable_count += 1
        if case["expected_fields"]["order_date"] is None:
            field = next(
                page["fields"]["order_date"]
                for doc in case["documents"]
                for page in doc["pages"]
                if "order_date" in page["fields"]
            )
            assert field["raw_value"] == "03/04/2025"
            assert field["possible_values"] == ["2025-03-04", "2025-04-03"]
    assert (scan_count, unreadable_count, ambiguous_count) == (2, 1, 1)


def test_policies_match_retrieval_labels_and_are_synthetic(small_dataset):
    root, manifest = small_dataset
    policies = {policy["policy_id"]: policy for policy in manifest["policies"]}
    assert len(policies) == 3
    for policy in policies.values():
        text = (root / policy["path"]).read_text()
        assert generator.NOTICE in text
        for line in (
            f"ID: {policy['policy_id']}",
            "Version: 1.0",
            f"Service: {policy['service']}",
            f"Payer: {policy['payer']}",
            "Effective from: 2025-01-01",
            "Required document: service_order",
            "Required field: member_id",
        ):
            assert line in text.splitlines()
    for case in manifest["cases"]:
        relevant = case["relevant_policy_ids"]
        assert len(relevant) == 1
        assert policies[relevant[0]]["service"] == case["expected_fields"]["requested_service"]
        assert policies[relevant[0]]["payer"] == case["expected_fields"]["payer"]


def test_cli_defaults_and_invalid_counts(tmp_path):
    command = [sys.executable, str(SCRIPT), "--output", str(tmp_path)]
    result = subprocess.run(command, check=True, capture_output=True, text=True)
    assert generator.NOTICE in result.stdout
    manifest = json.loads((tmp_path / "evaluation" / "manifest.json").read_text())
    assert (manifest["count"], manifest["seed"]) == (10, 731)
    refused = subprocess.run(command + ["--count", "9"], capture_output=True, text=True)
    assert refused.returncode != 0
    assert "--output elsewhere" in refused.stderr
    for count in (0, -1, True, 1.5):
        with pytest.raises(ValueError, match="positive integer"):
            generator.build_dataset(count=count)
