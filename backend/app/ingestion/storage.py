import hashlib
import os
import tempfile
from pathlib import Path

from app.core.config import settings
from app.ingestion.parser import IngestionError


def resolve_storage(key: str, root: Path | None = None) -> Path:
    root = (root or settings.data_dir).resolve()
    path = (root / key).resolve()
    if not path.is_relative_to(root) or path == root:
        raise IngestionError("invalid_storage_key", "The document storage reference is invalid.")
    return path


def store_bytes(data: bytes, key: str, expected_hash: str, root: Path | None = None) -> Path:
    if hashlib.sha256(data).hexdigest() != expected_hash:
        raise IngestionError(
            "changed_source", "The source changed during processing. Start a new run."
        )
    path = resolve_storage(key, root)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        if hashlib.sha256(path.read_bytes()).hexdigest() != expected_hash:
            raise IngestionError("storage_integrity", "Stored evidence failed its integrity check.")
        return path
    fd, temporary = tempfile.mkstemp(prefix=".upload-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return path
