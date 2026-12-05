import hashlib
from collections.abc import Callable
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from app.core.config import Settings, settings
from app.core.contracts import DocumentResult, PacketResult
from app.ingestion.parser import IngestionError, inspect_file, parse_bounded
from app.intelligence.classifier import classify
from app.intelligence.extractor import extract
from app.reconciliation.engine import reconcile

SUPPORTED_SUFFIXES = {".pdf", ".png", ".jpg", ".jpeg"}


def packet_paths(folder: Path) -> list[Path]:
    if not folder.is_dir():
        raise IngestionError(
            "not_a_directory", "Provide a directory containing synthetic PDF/PNG/JPG documents."
        )
    return sorted(
        p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in SUPPORTED_SUFFIXES
    )


def process_packet(
    paths: list[Path],
    *,
    synthetic_acknowledged: bool,
    case_id: str | None = None,
    run_id: str | None = None,
    limits: Settings = settings,
    progress: Callable[[str, str], None] | None = None,
) -> PacketResult:
    if not synthetic_acknowledged:
        raise IngestionError(
            "synthetic_only", "Acknowledge that every document contains synthetic data only."
        )
    if not 1 <= len(paths) <= limits.max_packet_files:
        raise IngestionError(
            "packet_size", f"Choose between 1 and {limits.max_packet_files} supported documents."
        )
    inspected = []
    for path in sorted(paths, key=lambda p: p.name):
        data, media_type = inspect_file(path, limits)
        inspected.append((path, hashlib.sha256(data).hexdigest(), media_type, len(data)))
    fingerprint = hashlib.sha256(
        "|".join(sorted({entry[1] for entry in inspected})).encode()
    ).hexdigest()
    case_id = case_id or str(uuid5(NAMESPACE_URL, f"intake-weave:packet:{fingerprint}"))
    run_id = run_id or str(uuid5(NAMESPACE_URL, f"{case_id}:baseline-1:{fingerprint}"))
    documents, observations, rejected = [], [], []
    hashes: dict[str, int] = {}
    for path, digest, media_type, byte_size in inspected:
        if digest in hashes:
            position = hashes[digest]
            original = documents[position]
            documents[position] = original.model_copy(
                update={"duplicate_names": original.duplicate_names + [path.name]}
            )
            continue
        if progress:
            progress("parse", path.name)
        doc_id = str(uuid5(NAMESPACE_URL, f"{case_id}:document:{digest}"))
        version_id = str(uuid5(NAMESPACE_URL, f"{doc_id}:version:1"))
        pages = [
            classify(page) for page in parse_bounded(path, version_id, limits, expected_hash=digest)
        ]
        document = DocumentResult(
            id=doc_id,
            version_id=version_id,
            name=path.name,
            sha256=digest,
            media_type=media_type,
            byte_size=byte_size,
            pages=pages,
        )
        hashes[digest] = len(documents)
        documents.append(document)
        for page in pages:
            found, invalid = extract(page, path.name, run_id)
            observations.extend(found)
            rejected.extend(invalid)
    if progress:
        progress("reconcile", "Comparing source-backed values")
    fields, findings = reconcile(documents, observations, run_id)
    count = len(findings)
    summary = (
        f"{len(documents)} unique documents and {len(observations)} source-backed observations. "
        f"{count} finding{'s' if count != 1 else ''} require review. "
        "Synthetic administrative review only. Policy validation and human approval are still required."
    )
    return PacketResult(
        case_id=case_id,
        run_id=run_id,
        documents=documents,
        observations=observations,
        rejected_candidates=rejected,
        fields=fields,
        findings=findings,
        summary=summary,
    )
