"""Isolated PaddleOCR 3 adapter; coordinates remain in the original cropbox."""

import contextlib
import hashlib
import io
import json
import math
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pymupdf

from app.core.contracts import PageArtifact, TextLine
from app.ingestion.parser import IngestionError, _box, inspect_file

MAX_PIXELS = 8_000_000
MAX_EDGE = 4000
MIN_SCORE = 0.50
READABLE_SCORE = 0.80


def _engine():
    from app.intelligence.providers.assets import model_path, offline_environment

    offline_environment()
    det, rec = model_path("ocr_det"), model_path("ocr_rec")
    try:
        from paddleocr import PaddleOCR

        return PaddleOCR(
            text_detection_model_name="PP-OCRv5_mobile_det",
            text_detection_model_dir=str(det),
            text_recognition_model_name="en_PP-OCRv5_mobile_rec",
            text_recognition_model_dir=str(rec),
            use_doc_orientation_classify=False,
            use_doc_unwarping=False,
            use_textline_orientation=False,
            device="cpu",
            cpu_threads=4,
            enable_mkldnn=False,
            text_rec_score_thresh=0.0,
        )
    except ImportError as exc:
        raise IngestionError(
            "model_unavailable", "Install the improved dependencies before using OCR."
        ) from exc


def _polygon_box(polygon, pixel_width, pixel_height, artifact, pdf_page=None):
    if len(polygon) < 3:
        raise ValueError("OCR polygon needs at least three points")
    points = []
    for x, y in polygon:
        if not math.isfinite(float(x)) or not math.isfinite(float(y)):
            raise ValueError("Nonfinite OCR geometry")
        if pdf_page is not None:
            point = pymupdf.Point(
                float(x) * pdf_page.rect.width / pixel_width,
                float(y) * pdf_page.rect.height / pixel_height,
            )
            point = point * pdf_page.derotation_matrix
            points.append((point.x, point.y))
        else:
            points.append(
                (float(x) * artifact.width / pixel_width, float(y) * artifact.height / pixel_height)
            )
    return _box(
        (
            min(x for x, y in points),
            min(y for x, y in points),
            max(x for x, y in points),
            max(y for x, y in points),
        ),
        artifact.width,
        artifact.height,
    )


def _artifact_from_result(artifact, result, pixel_width, pixel_height, pdf_page=None):
    """Paddle 3 rec_polys align with rec_texts; dt_polys do NOT after filtering."""
    data = result.json["res"]
    texts, scores, polygons = data["rec_texts"], data["rec_scores"], data["rec_polys"]
    if not len(texts) == len(scores) == len(polygons):
        raise IngestionError("ocr_response", "OCR returned misaligned recognition results.")
    text, lines, accepted_scores = "", [], []
    discarded = False
    for value, score, polygon in zip(texts, scores, polygons, strict=True):
        score = float(score)
        if not isinstance(value, str) or not math.isfinite(score) or not 0 <= score <= 1:
            raise IngestionError("ocr_response", "OCR returned invalid recognition output.")
        if score < MIN_SCORE or not value.strip():
            discarded = True
            continue
        if len(text) + len(value) > 250_000:
            raise IngestionError("text_limit", "OCR page text exceeds the safe limit.")
        box = _polygon_box(polygon, pixel_width, pixel_height, artifact, pdf_page)
        lines.append(TextLine(text=value, start=len(text), end=len(text) + len(value), box=box))
        text += value + "\n"
        accepted_scores.append(score)
    quality = (
        "unreadable"
        if not lines
        else "partial"
        if discarded or min(accepted_scores) < READABLE_SCORE
        else "readable"
    )
    issue = (
        "OCR transcription; recognition scores are uncalibrated and do not guarantee visual truth."
    )
    if quality != "readable":
        issue += " Low-score or missing text requires human review or a readable replacement."
    return artifact.model_copy(
        update={
            "text": text,
            "text_sha256": hashlib.sha256(text.encode()).hexdigest(),
            "lines": lines,
            "method": "ocr",
            "quality": quality,
            "issue": issue,
        }
    )


def _ocr_pages(
    path: Path, version_id: str, pages: list[PageArtifact], expected_hash: str
) -> list[PageArtifact]:
    import numpy as np
    from PIL import Image

    data, media_type = inspect_file(path)
    if not expected_hash or hashlib.sha256(data).hexdigest() != expected_hash:
        raise IngestionError(
            "changed_source", "The OCR source hash does not match the immutable original."
        )
    if not pages or any(p.document_version_id != version_id for p in pages):
        raise IngestionError("changed_source", "OCR requires pages from the same document version.")
    if any(
        p.coordinate_system != "normalized_unrotated_cropbox"
        or p.text_sha256 != hashlib.sha256(p.text.encode()).hexdigest()
        for p in pages
    ):
        raise IngestionError("changed_source", "OCR input page geometry or text hash is invalid.")
    if all(p.method == "digital" and p.quality == "readable" for p in pages):
        return pages
    engine = _engine()
    document = (
        pymupdf.open(stream=data, filetype="pdf") if media_type == "application/pdf" else None
    )
    output = []
    try:
        if document is not None and (document.needs_pass or document.page_count != len(pages)):
            raise IngestionError(
                "changed_source", "PDF page inventory does not match the parsed source."
            )
        if [p.page_number for p in pages] != list(range(1, len(pages) + 1)):
            raise IngestionError(
                "changed_source", "OCR page inventory must be complete and ordered."
            )
        for artifact in pages:
            if artifact.method == "digital" and artifact.quality == "readable":
                output.append(artifact)
                continue
            pdf_page = document[artifact.page_number - 1] if document is not None else None
            if pdf_page is not None:
                if (pdf_page.cropbox.width, pdf_page.cropbox.height, pdf_page.rotation) != (
                    artifact.width,
                    artifact.height,
                    artifact.rotation,
                ):
                    raise IngestionError("changed_source", "PDF geometry changed since parsing.")
                width, height = pdf_page.rect.width, pdf_page.rect.height
                scale = min(
                    160 / 72,
                    math.sqrt(MAX_PIXELS / (width * height)),
                    MAX_EDGE / max(width, height),
                )
                pixmap = pdf_page.get_pixmap(
                    matrix=pymupdf.Matrix(scale, scale), alpha=False, colorspace=pymupdf.csRGB
                )
                pixels = (
                    np.frombuffer(pixmap.samples, dtype=np.uint8)
                    .reshape(pixmap.height, pixmap.width, 3)[:, :, ::-1]
                    .copy()
                )
            else:
                with Image.open(io.BytesIO(data)) as image:
                    if image.width * image.height > 30_000_000 or image.size != (
                        artifact.width,
                        artifact.height,
                    ):
                        raise IngestionError(
                            "image_too_large", "OCR image geometry exceeds limits or changed."
                        )
                    scale = min(
                        1,
                        math.sqrt(MAX_PIXELS / (image.width * image.height)),
                        MAX_EDGE / max(image.size),
                    )
                    image = image.convert("RGB")
                    image.thumbnail(
                        (max(1, int(image.width * scale)), max(1, int(image.height * scale)))
                    )
                    pixels = np.asarray(image)[:, :, ::-1].copy()
            results = list(engine.predict(pixels))
            if len(results) != 1:
                raise IngestionError("ocr_response", "OCR did not return exactly one page result.")
            output.append(
                _artifact_from_result(
                    artifact, results[0], pixels.shape[1], pixels.shape[0], pdf_page
                )
            )
    finally:
        if document is not None:
            document.close()
    return output


def ocr_bounded(
    path: Path, version_id: str, pages: list[PageArtifact], expected_hash: str
) -> list[PageArtifact]:
    from app.intelligence.providers.assets import offline_environment

    offline_environment()
    request = {
        "path": str(Path(path).resolve()),
        "version_id": version_id,
        "pages": [p.model_dump(mode="json") for p in pages],
        "expected_hash": expected_hash,
    }
    with tempfile.TemporaryDirectory(prefix="intake-ocr-") as directory:
        destination = Path(directory) / "result.json"
        try:
            completed = subprocess.run(
                [sys.executable, "-m", "app.ingestion.ocr", str(destination)],
                input=json.dumps(request),
                text=True,
                capture_output=True,
                timeout=240,
                check=False,
                env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[2])},
            )
        except subprocess.TimeoutExpired as exc:
            raise IngestionError(
                "ocr_timeout", "OCR exceeded the 240-second per-file limit."
            ) from exc
        if completed.returncode != 0 or not destination.is_file():
            raise IngestionError(
                "ocr_failure", "The isolated OCR process failed; no baseline fallback was used."
            )
        payload = json.loads(destination.read_text())
        if "error" in payload:
            raise IngestionError(payload["code"], payload["error"])
        return [PageArtifact.model_validate(page) for page in payload["pages"]]


def ocr_pages(
    path: Path, version_id: str, pages: list[PageArtifact], expected_hash: str
) -> list[PageArtifact]:
    return ocr_bounded(path, version_id, pages, expected_hash)


if __name__ == "__main__":
    import resource

    resource.setrlimit(resource.RLIMIT_AS, (6 * 1024**3, 6 * 1024**3))
    resource.setrlimit(resource.RLIMIT_CPU, (900, 900))
    try:
        request = json.load(sys.stdin)
        with contextlib.redirect_stdout(sys.stderr):
            pages = _ocr_pages(
                Path(request["path"]),
                request["version_id"],
                [PageArtifact.model_validate(p) for p in request["pages"]],
                request["expected_hash"],
            )
        payload = {"pages": [p.model_dump(mode="json") for p in pages]}
    except IngestionError as exc:
        payload = {"code": exc.code, "error": str(exc)}
    except Exception as exc:
        payload = {
            "code": "ocr_failure",
            "error": f"Local OCR failed ({type(exc).__name__}): {exc}",
        }
    Path(sys.argv[1]).write_text(json.dumps(payload))
