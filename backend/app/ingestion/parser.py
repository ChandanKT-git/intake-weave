import hashlib
import io
import json
import subprocess
import sys
import warnings
from pathlib import Path

import pymupdf
from PIL import Image, UnidentifiedImageError

from app.core.config import Settings, settings
from app.core.contracts import Box, PageArtifact, TextLine


class IngestionError(ValueError):
    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


def inspect_file(path: Path, limits: Settings = settings) -> tuple[bytes, str]:
    if not path.is_file():
        raise IngestionError("not_a_file", "Choose a regular PDF, PNG or JPG file.")
    with path.open("rb") as stream:
        data = stream.read(limits.max_file_bytes + 1)
    return data, inspect_bytes(path.name, data, limits)


def inspect_bytes(name: str, data: bytes, limits: Settings = settings) -> str:
    if not data:
        raise IngestionError("empty_file", "The document is empty. Choose another file.")
    if len(data) > limits.max_file_bytes:
        raise IngestionError("file_too_large", "The document exceeds the upload size limit.")
    suffix = Path(name).suffix.lower()
    if suffix == ".pdf" and data.startswith(b"%PDF-"):
        return "application/pdf"
    if suffix == ".png" and data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if suffix in {".jpg", ".jpeg"} and data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    raise IngestionError("invalid_type", "The file signature does not match a PDF, PNG or JPG.")


def _box(rect, width: float, height: float) -> Box | None:
    x0, y0, x1, y1 = rect
    coords = [max(0, min(1, v)) for v in (x0 / width, y0 / height, x1 / width, y1 / height)]
    if coords[0] >= coords[2] or coords[1] >= coords[3]:
        return None
    return Box(x0=coords[0], y0=coords[1], x1=coords[2], y1=coords[3])


def parse_file(
    path: Path, version_id: str, limits: Settings = settings, expected_hash: str | None = None
) -> list[PageArtifact]:
    data, media_type = inspect_file(path, limits)
    if expected_hash and hashlib.sha256(data).hexdigest() != expected_hash:
        raise IngestionError(
            "changed_source", "The source changed during processing. Start a new run."
        )
    if media_type != "application/pdf":
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", Image.DecompressionBombWarning)
                with Image.open(io.BytesIO(data)) as image:
                    width, height = image.size
                    if width * height > limits.max_image_pixels:
                        raise IngestionError(
                            "image_too_large", "Image dimensions exceed the safe pixel limit."
                        )
                    image.verify()
        except (
            UnidentifiedImageError,
            OSError,
            Image.DecompressionBombWarning,
            Image.DecompressionBombError,
        ) as exc:
            raise IngestionError(
                "invalid_image", "The image is corrupt or exceeds safe decoding limits."
            ) from exc
        return [
            PageArtifact(
                id=f"{version_id}:1",
                document_version_id=version_id,
                page_number=1,
                width=width,
                height=height,
                text="",
                text_sha256=hashlib.sha256(b"").hexdigest(),
                lines=[],
                method="unavailable",
                quality="unreadable",
                issue="This image requires OCR. Baseline processing cannot verify its contents.",
            )
        ]
    try:
        with pymupdf.open(stream=data, filetype="pdf") as document:
            if document.needs_pass:
                raise IngestionError(
                    "encrypted_pdf",
                    "Password-protected PDFs are not supported. Provide an unlocked synthetic copy.",
                )
            if not 1 <= document.page_count <= limits.max_pages:
                raise IngestionError("page_limit", "The PDF is empty or exceeds the page limit.")
            pages = []
            for number, page in enumerate(document, 1):
                width, height = page.cropbox.width, page.cropbox.height
                lines = []
                text = ""
                for block in page.get_text("dict", flags=pymupdf.TEXTFLAGS_TEXT, sort=True)[
                    "blocks"
                ]:
                    for line in block.get("lines", []):
                        value = "".join(span["text"] for span in line["spans"])
                        if not value.strip():
                            continue
                        if len(text) + len(value) > 250_000:
                            raise IngestionError(
                                "text_limit", "A page contains too much text to process safely."
                            )
                        lines.append(
                            TextLine(
                                text=value,
                                start=len(text),
                                end=len(text) + len(value),
                                box=_box(line["bbox"], width, height),
                            )
                        )
                        text += value + "\n"
                readable = len(text.strip()) >= 30 and "\ufffd" not in text
                image_info = page.get_image_info()
                significant_images = any(
                    (i["bbox"][2] - i["bbox"][0]) * (i["bbox"][3] - i["bbox"][1])
                    > width * height * 0.20
                    for i in image_info
                )
                quality = "readable" if readable else "unreadable"
                issue = (
                    None
                    if readable
                    else "No trustworthy digital text. OCR or a readable replacement is required."
                )
                if readable and significant_images:
                    quality = "partial"
                    issue = "This page also contains substantial image content that baseline extraction cannot verify."
                pages.append(
                    PageArtifact(
                        id=f"{version_id}:{number}",
                        document_version_id=version_id,
                        page_number=number,
                        width=width,
                        height=height,
                        rotation=page.rotation,
                        text=text,
                        text_sha256=hashlib.sha256(text.encode()).hexdigest(),
                        lines=lines,
                        method="digital" if text else "unavailable",
                        quality=quality,
                        issue=issue,
                    )
                )
            return pages
    except IngestionError:
        raise
    except (pymupdf.FileDataError, pymupdf.EmptyFileError, RuntimeError, ValueError) as exc:
        raise IngestionError(
            "invalid_pdf", "The PDF could not be parsed. Provide a readable replacement."
        ) from exc


def parse_bounded(
    path: Path, version_id: str, limits: Settings = settings, expected_hash: str | None = None
) -> list[PageArtifact]:
    try:
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "app.ingestion.parser",
                str(path.resolve()),
                version_id,
                limits.model_dump_json(),
                expected_hash or "",
            ],
            capture_output=True,
            text=True,
            timeout=limits.parse_timeout_seconds,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise IngestionError(
            "parse_timeout", "Parsing exceeded its time limit. Try a smaller document."
        ) from exc
    if result.returncode != 0:
        raise IngestionError(
            "parser_failure", "The isolated parser stopped unexpectedly. Try a smaller document."
        )
    payload = json.loads(result.stdout)
    if "error" in payload:
        raise IngestionError(payload["code"], payload["error"])
    return [PageArtifact.model_validate(page) for page in payload["pages"]]


if __name__ == "__main__":
    import resource

    resource.setrlimit(resource.RLIMIT_AS, (2 * 1024**3, 2 * 1024**3))
    resource.setrlimit(resource.RLIMIT_CPU, (40, 40))
    try:
        parsed = parse_file(
            Path(sys.argv[1]),
            sys.argv[2],
            Settings.model_validate_json(sys.argv[3]),
            sys.argv[4] or None,
        )
        print(json.dumps({"pages": [p.model_dump(mode="json") for p in parsed]}))
    except IngestionError as error:
        print(json.dumps({"code": error.code, "error": str(error)}))
