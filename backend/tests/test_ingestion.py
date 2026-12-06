import hashlib
import subprocess

import pymupdf
import pytest
from conftest import write_pdf
from PIL import Image

from app.core.config import Settings
from app.ingestion.parser import IngestionError, inspect_file, parse_bounded, parse_file
from app.ingestion.storage import resolve_storage, store_bytes


def test_file_signature_and_size_limits(tmp_path):
    disguised = tmp_path / "malicious.pdf"
    disguised.write_text("<script>not a PDF</script>")
    with pytest.raises(IngestionError, match="signature"):
        inspect_file(disguised)
    disguised.write_bytes(b"%PDF-broken")
    with pytest.raises(IngestionError, match="could not be parsed"):
        parse_file(disguised, "doc")
    with pytest.raises(IngestionError, match="size limit"):
        inspect_file(disguised, Settings(max_file_bytes=4))
    disguised.write_bytes(b"")
    with pytest.raises(IngestionError, match="empty"):
        inspect_file(disguised)


def test_encrypted_and_excessive_page_pdf(tmp_path):
    path = write_pdf(tmp_path / "plain.pdf", "Clinical note", {"Patient name": "Synthetic Morgan"})
    with pymupdf.open(path) as document:
        document.save(
            tmp_path / "encrypted.pdf",
            encryption=pymupdf.PDF_ENCRYPT_AES_256,
            owner_pw="owner",
            user_pw="password",
        )
        document.new_page()
        document.save(tmp_path / "two.pdf")
    with pytest.raises(IngestionError, match="Password-protected"):
        parse_file(tmp_path / "encrypted.pdf", "doc")
    with pytest.raises(IngestionError, match="page limit"):
        parse_file(tmp_path / "two.pdf", "doc", Settings(max_pages=1))


def test_images_are_unreadable_without_ocr(tmp_path):
    path = tmp_path / "scan.png"
    Image.new("RGB", (200, 200)).save(path)
    page = parse_file(path, "scan")[0]
    assert page.method == "unavailable" and page.quality == "unreadable"
    assert page.text == "" and not page.lines
    with pytest.raises(IngestionError, match="pixel limit"):
        parse_file(path, "scan", Settings(max_image_pixels=10))


def test_rotated_page_coordinates_and_parser_isolation(tmp_path):
    path = write_pdf(
        tmp_path / "rotated.pdf", "Referral form", {"Patient name": "Synthetic Morgan"}, rotation=90
    )
    direct = parse_file(path, "doc")
    isolated = parse_bounded(path, "doc")
    assert direct == isolated
    assert direct[0].rotation == 90
    assert direct[0].coordinate_system == "normalized_unrotated_cropbox"
    assert all(0 <= line.box.x0 < line.box.x1 <= 1 for line in direct[0].lines if line.box)
    with pytest.raises(IngestionError, match="source changed"):
        parse_bounded(path, "doc", expected_hash="incorrect")


def test_parser_timeout_is_reported(tmp_path, monkeypatch):
    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired("parser", 1)

    monkeypatch.setattr(subprocess, "run", timeout)
    with pytest.raises(IngestionError, match="time limit"):
        parse_bounded(tmp_path / "unused.pdf", "doc")


def test_safe_storage_and_original_integrity(tmp_path):
    data = b"synthetic original"
    digest = hashlib.sha256(data).hexdigest()
    path = store_bytes(data, "originals/opaque.bin", digest, tmp_path)
    assert path.read_bytes() == data
    assert store_bytes(data, "originals/opaque.bin", digest, tmp_path) == path
    with pytest.raises(IngestionError, match="reference is invalid"):
        resolve_storage("../escape", tmp_path)
    with pytest.raises(IngestionError, match="source changed"):
        store_bytes(b"changed", "originals/opaque.bin", digest, tmp_path)
    path.write_bytes(b"tampered")
    with pytest.raises(IngestionError, match="integrity"):
        store_bytes(data, "originals/opaque.bin", digest, tmp_path)
