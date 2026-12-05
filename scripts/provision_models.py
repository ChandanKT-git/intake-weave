#!/usr/bin/env python3
"""Explicit, bounded public downloads; never called from the inference path."""

import argparse
import hashlib
import json
import shutil
import sys
import tarfile
import urllib.request
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from app.intelligence.providers.assets import (
    LLM_DIGEST,
    LLM_NAME,
    MODEL_ROOT,
    OLLAMA_ARCHIVE_SHA,
    OLLAMA_ROOT,
    OLLAMA_VERSION,
    SNAPSHOTS,
    sha256,
)


def remote_json(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=60) as response:
        return json.loads(response.read(2_000_000))


def download(
    url: str,
    destination: Path,
    size: int,
    digest: str | None = None,
    git_blob: str | None = None,
) -> dict:
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.is_file() and destination.stat().st_size == size:
        actual = sha256(destination)
        if digest and actual == digest:
            return {"bytes": size, "sha256": actual}
        if git_blob:
            data = destination.read_bytes()
            if (
                hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
                == git_blob
            ):
                return {"bytes": size, "sha256": actual}
    temporary = destination.with_name(destination.name + ".part")
    count = 0
    try:
        with (
            urllib.request.urlopen(url, timeout=120) as response,
            temporary.open("wb") as out,
        ):
            while block := response.read(1024 * 1024):
                count += len(block)
                if count > size:
                    raise ValueError(f"Download exceeds bound: {destination.name}")
                out.write(block)
        if count != size:
            raise ValueError(
                f"Wrong download size: {destination.name}: {count} != {size}"
            )
        actual = sha256(temporary)
        if digest and actual != digest:
            raise ValueError(f"SHA256 mismatch: {destination.name}")
        if git_blob:
            data = temporary.read_bytes()
            if (
                hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
                != git_blob
            ):
                raise ValueError(f"Git blob mismatch: {destination.name}")
        temporary.replace(destination)
        print(f"Downloaded and hashed {destination}: {count} bytes", flush=True)
        return {"bytes": count, "sha256": actual}
    finally:
        temporary.unlink(missing_ok=True)


def provision_hf() -> None:
    common = {
        "config.json",
        "model.safetensors",
        "tokenizer.json",
        "tokenizer_config.json",
        "special_tokens_map.json",
        "vocab.txt",
    }
    for name, (repo, revision) in SNAPSHOTS.items():
        metadata = remote_json(
            f"https://huggingface.co/api/models/{repo}/revision/{revision}?blobs=true"
        )
        if metadata["sha"] != revision:
            raise ValueError("Snapshot mismatch")
        allowed = (
            {"config.json", "inference.json", "inference.pdiparams", "inference.yml"}
            if name.startswith("ocr_")
            else common.copy()
        )
        if name == "embedding":
            allowed |= {
                "1_Pooling/config.json",
                "modules.json",
                "sentence_bert_config.json",
                "config_sentence_transformers.json",
            }
        entries = {
            entry["rfilename"]: entry
            for entry in metadata["siblings"]
            if entry["rfilename"] in allowed
        }
        if (
            set(entries) != allowed
            or sum(entry["size"] for entry in entries.values()) > 100_000_000
        ):
            raise ValueError("Unexpected snapshot layout or size")
        files = {}
        for filename, entry in entries.items():
            lfs = entry.get("lfs", {})
            files[filename] = download(
                f"https://huggingface.co/{repo}/resolve/{revision}/{filename}",
                MODEL_ROOT / name / filename,
                entry["size"],
                lfs.get("sha256"),
                None if lfs else entry["blobId"],
            )
        # Inspect architecture metadata before allowing local loaders to use it.
        config = json.loads((MODEL_ROOT / name / "config.json").read_text())
        if config.get("auto_map"):
            raise ValueError("Remote custom model code is not allowed")
        (MODEL_ROOT / name / "manifest.json").write_text(
            json.dumps(
                {"repository": repo, "revision": revision, "files": files}, indent=2
            )
            + "\n"
        )


def provision_ollama() -> None:
    release = remote_json(
        f"https://api.github.com/repos/ollama/ollama/releases/tags/v{OLLAMA_VERSION}"
    )
    asset = next(a for a in release["assets"] if a["name"] == "ollama-linux-amd64.tgz")
    if (
        asset["size"] > 2_100_000_000
        or asset["digest"] != f"sha256:{OLLAMA_ARCHIVE_SHA}"
    ):
        raise ValueError("Unapproved Ollama release size or SHA256")
    archive = OLLAMA_ROOT / asset["name"]
    download(asset["browser_download_url"], archive, asset["size"], OLLAMA_ARCHIVE_SHA)
    files = {}
    with tarfile.open(archive, "r:gz") as package:
        total = 0
        for entry in package:
            name = PurePosixPath(entry.name).as_posix()
            parts = PurePosixPath(name).parts
            if (
                entry.name.startswith("/")
                or ".." in parts
                or not (entry.isfile() or entry.isdir() or entry.issym())
            ):
                raise ValueError(f"Unsafe archive member: {entry.name}")
            # CPU deployment does not need CUDA/Vulkan libraries.
            if name != "bin/ollama" and not (
                name.startswith("lib/ollama/") and len(parts) == 3
            ):
                continue
            if not entry.isfile():
                continue
            total += entry.size
            if total > 1_000_000_000:
                raise ValueError("CPU archive extraction exceeds bound")
            target = OLLAMA_ROOT / name
            target.parent.mkdir(parents=True, exist_ok=True)
            if not target.resolve().is_relative_to(OLLAMA_ROOT.resolve()):
                raise ValueError("Extraction path escapes the local runtime directory")
            if target.is_symlink():
                raise ValueError("Refusing existing extraction symlink")
            with package.extractfile(entry) as source, target.open("wb") as output:
                shutil.copyfileobj(source, output)
            target.chmod(0o755 if name == "bin/ollama" else 0o644)
            files[name] = {"sha256": sha256(target), "bytes": entry.size}
    if "bin/ollama" not in files:
        raise ValueError("Ollama executable absent")
    registry = "https://registry.ollama.ai/v2/library/qwen2.5"
    request = urllib.request.Request(
        f"{registry}/manifests/{LLM_NAME.split(':')[1]}",
        headers={"Accept": "application/vnd.docker.distribution.manifest.v2+json"},
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        raw = response.read(1_000_000)
    if "sha256:" + hashlib.sha256(raw).hexdigest() != LLM_DIGEST:
        raise ValueError("Ollama model manifest digest mismatch")
    manifest = json.loads(raw)
    blobs = [manifest["config"], *manifest["layers"]]
    if sum(blob["size"] for blob in blobs) > 450_000_000:
        raise ValueError("Ollama model exceeds approved bound")
    for blob in blobs:
        algorithm, digest = blob["digest"].split(":")
        if (
            algorithm != "sha256"
            or len(digest) != 64
            or any(c not in "0123456789abcdef" for c in digest)
        ):
            raise ValueError("Invalid model blob digest")
        relpath = "models/blobs/sha256-" + digest
        files[relpath] = download(
            f"{registry}/blobs/{blob['digest']}",
            OLLAMA_ROOT / relpath,
            blob["size"],
            digest,
        )
    manifest_path = (
        OLLAMA_ROOT
        / "models/manifests/registry.ollama.ai/library/qwen2.5"
        / LLM_NAME.split(":")[1]
    )
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_bytes(raw)
    files[str(manifest_path.relative_to(OLLAMA_ROOT))] = {
        "sha256": LLM_DIGEST.split(":")[1],
        "bytes": len(raw),
    }
    (OLLAMA_ROOT / "manifest.json").write_text(
        json.dumps(
            {
                "version": OLLAMA_VERSION,
                "archive_sha256": OLLAMA_ARCHIVE_SHA,
                "model": LLM_NAME,
                "model_digest": LLM_DIGEST,
                "files": files,
            },
            indent=2,
        )
        + "\n"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--only", choices=["hf", "ollama", "all"], default="all")
    args = parser.parse_args()
    MODEL_ROOT.mkdir(parents=True, exist_ok=True)
    OLLAMA_ROOT.mkdir(parents=True, exist_ok=True)
    if args.only in {"hf", "all"}:
        provision_hf()
    if args.only in {"ollama", "all"}:
        provision_ollama()
