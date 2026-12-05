"""Pinned local assets. Provisioning is explicit; inference never downloads."""

import hashlib
import importlib.metadata
import json
import os
from functools import lru_cache
from pathlib import Path

from app.ingestion.parser import IngestionError

ROOT = Path(__file__).resolve().parents[4]
MODEL_ROOT = ROOT / "var/models"
OLLAMA_ROOT = ROOT / "var/ollama"
SNAPSHOTS = {
    "ocr_det": ("PaddlePaddle/PP-OCRv5_mobile_det", "0d63e78e2b680928f6b1747d76a08db6e645efb7"),
    "ocr_rec": ("PaddlePaddle/en_PP-OCRv5_mobile_rec", "267c36e24c331595590fe7bd72bde2436fd286f2"),
    "embedding": (
        "sentence-transformers/all-MiniLM-L6-v2",
        "1110a243fdf4706b3f48f1d95db1a4f5529b4d41",
    ),
    "reranker": (
        "cross-encoder/ms-marco-MiniLM-L-2-v2",
        "1b5cd67b15209f24824c50370e0397743aa9b787",
    ),
}
OLLAMA_VERSION = "0.13.5"
OLLAMA_ARCHIVE_SHA = "41fb93ff8be35e4d2d22bafd1c42b487efb15b766076d976766bd1ee4db3f8e2"
LLM_NAME = "qwen2.5:0.5b-instruct-q4_K_M"
LLM_DIGEST = "sha256:a8b0c51577010a279d933d14c2a8ab4b268079d44c5c8830c0a93900f1827c67"
ADAPTER_VERSION = "local-intelligence-4"
EXPECTED_VERSIONS = {
    "paddleocr": "3.3.2",
    "paddlex": "3.3.10",
    "paddlepaddle": "3.2.2",
    "torch": "2.9.1+cpu",
    "sentence-transformers": "5.2.0",
    "transformers": "4.57.3",
    "huggingface-hub": "0.36.0",
    "faiss-cpu": "1.13.1",
    "numpy": "2.2.6",
    "scipy": "1.15.3",
    "scikit-learn": "1.7.2",
}


def offline_environment() -> None:
    for key in (
        "HF_HUB_OFFLINE",
        "TRANSFORMERS_OFFLINE",
        "HF_DATASETS_OFFLINE",
        "PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK",
    ):
        os.environ[key] = "1" if key != "PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK" else "True"
    for key in (
        "OMP_NUM_THREADS",
        "MKL_NUM_THREADS",
        "OPENBLAS_NUM_THREADS",
        "NUMEXPR_NUM_THREADS",
    ):
        os.environ[key] = "4"
    os.environ["TOKENIZERS_PARALLELISM"] = "false"


def sha256(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


@lru_cache(maxsize=256)
def _file_digest(path: Path, size: int, mtime: int, ctime: int) -> str:
    return sha256(path)


def verify_files(root: Path, files: dict) -> None:
    if not isinstance(files, dict) or not files:
        raise ValueError("Missing asset manifest files")
    for filename, record in files.items():
        if not isinstance(filename, str) or not isinstance(record, dict):
            raise ValueError("Invalid asset manifest entry")
        path = root / filename
        if not path.resolve().is_relative_to(root.resolve()):
            raise ValueError("Unsafe asset path")
        stat = path.stat()
        if (
            stat.st_size != record["bytes"]
            or _file_digest(path, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
            != record["sha256"]
        ):
            raise ValueError(f"Asset hash mismatch: {filename}")


def model_path(name: str) -> Path:
    path = MODEL_ROOT / name
    try:
        manifest = json.loads((path / "manifest.json").read_text())
        if (manifest["repository"], manifest["revision"]) != SNAPSHOTS[name]:
            raise ValueError("wrong snapshot")
        verify_files(path, manifest["files"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise IngestionError(
            "model_unavailable",
            f"Local {name} assets unavailable; run scripts/provision_models.py.",
        ) from exc
    return path


def versions() -> dict:
    result = {}
    for name in EXPECTED_VERSIONS:
        try:
            result[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            result[name] = None
    return result


def availability() -> dict:
    manifests, missing = {}, []
    for name in SNAPSHOTS:
        try:
            path = model_path(name)
            manifests[name] = json.loads((path / "manifest.json").read_text())
        except IngestionError:
            missing.append(name)
    try:
        manifests["ollama"] = json.loads((OLLAMA_ROOT / "manifest.json").read_text())
        if (
            manifests["ollama"]["model_digest"] != LLM_DIGEST
            or manifests["ollama"]["version"] != OLLAMA_VERSION
            or manifests["ollama"]["archive_sha256"] != OLLAMA_ARCHIVE_SHA
            or not (OLLAMA_ROOT / "bin/ollama").is_file()
        ):
            raise ValueError("Wrong Ollama assets")
        verify_files(OLLAMA_ROOT, manifests["ollama"]["files"])
    except (OSError, ValueError, KeyError, TypeError):
        missing.append("ollama")
    marker = None
    try:
        marker = json.loads((MODEL_ROOT / "verified.json").read_text())
        if not isinstance(marker, dict):
            marker = None
    except (OSError, ValueError):
        pass
    current_versions = versions()
    verified = bool(
        not missing
        and marker
        and marker.get("manifests") == manifests
        and marker.get("versions") == current_versions == EXPECTED_VERSIONS
        and marker.get("adapter_version") == ADAPTER_VERSION
        and marker.get("smoke")
    )
    return {
        "provisioned": not missing,
        "verified": verified,
        "missing": missing,
        "versions": current_versions,
        "expected_versions": EXPECTED_VERSIONS,
        "adapter_version": ADAPTER_VERSION,
        "manifests": manifests,
        "verification": marker if verified else None,
    }
