#!/usr/bin/env python3
"""Check hashes and run actual local inference before writing a verification marker."""

import argparse
import hashlib
import json
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from app.intelligence.providers.assets import (
    MODEL_ROOT,
    availability,
    offline_environment,
)


def smoke() -> dict:
    import numpy as np
    from app.ingestion.ocr import ocr_bounded
    from app.ingestion.parser import parse_file
    from app.intelligence.providers.local import extract_local
    from app.retrieval.vector_search import embed, hybrid_rank
    from PIL import Image, ImageDraw, ImageFont

    timings = {}
    with tempfile.TemporaryDirectory(
        prefix="intake-model-smoke-", dir=MODEL_ROOT
    ) as folder:
        path = Path(folder) / "synthetic-scan.png"
        image = Image.new("RGB", (1500, 500), "white")
        draw = ImageDraw.Draw(image)
        font = ImageFont.truetype("DejaVuSans.ttf", 42)
        for y, text in enumerate(
            [
                "SYNTHETIC DEMO ONLY",
                "Referral form",
                "Patient name: Synthetic Morgan Reed",
                "Member ID: SYN-81042",
            ]
        ):
            draw.text((60, 45 + y * 95), text, font=font, fill="black")
        image.save(path)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        pages = parse_file(path, "synthetic-smoke", expected_hash=digest)
        started = time.perf_counter()
        page = ocr_bounded(path, "synthetic-smoke", pages, digest)[0]
        timings["ocr_seconds"] = round(time.perf_counter() - started, 3)
        assert page.method == "ocr" and page.quality == "readable", page.model_dump()
        assert "SYN-81042" in page.text and "Synthetic Morgan Reed" in page.text, (
            page.text
        )
        assert page.text_sha256 == hashlib.sha256(page.text.encode()).hexdigest()
        assert all(
            page.text[line.start : line.end] == line.text and line.box is not None
            for line in page.lines
        )
        started = time.perf_counter()
        vectors = embed(
            ["A referral requires a member ID.", "Garden flowers need watering."]
        )
        assert vectors.shape == (2, 384) and np.allclose(
            np.linalg.norm(vectors, axis=1), 1, atol=1e-5
        )
        timings["embedding_seconds"] = round(time.perf_counter() - started, 3)
        started = time.perf_counter()
        ranked = hybrid_rank(
            "What member ID is required for the referral?",
            [
                {
                    "id": "member",
                    "text": "The referral must include the patient's insurance member ID.",
                },
                {"id": "garden", "text": "Garden flowers need watering daily."},
                {"id": "weather", "text": "Tomorrow will be cloudy."},
            ],
        )
        assert ranked[0]["id"] == "member" and all(
            "reranker_score" in r for r in ranked
        ), ranked
        timings["hybrid_reranker_seconds"] = round(time.perf_counter() - started, 3)
        started = time.perf_counter()
        observations, rejected = extract_local(page, path.name, "synthetic-smoke")
        assert any(
            o.field == "member_id" and o.raw_value == "SYN-81042" for o in observations
        ), (observations, rejected)
        assert all(o.evidence.verified for o in observations)
        assert any("local-llm" in o.method for o in observations), observations
        timings["llm_seconds"] = round(time.perf_counter() - started, 3)
        return {
            "timings": timings,
            "ocr_text": page.text,
            "ocr_quality": page.quality,
            "embedding_shape": list(vectors.shape),
            "retrieval": ranked,
            "observations": [o.model_dump(mode="json") for o in observations],
            "rejected": [r.model_dump(mode="json") for r in rejected],
        }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--status",
        action="store_true",
        help="Only inspect asset/version/verification status; no inference",
    )
    args = parser.parse_args()
    offline_environment()
    state = availability()
    if args.status:
        print(json.dumps(state, indent=2))
        return
    marker = MODEL_ROOT / "verified.json"
    marker.unlink(missing_ok=True)
    if not state["provisioned"]:
        raise RuntimeError(
            f"Missing or corrupt models: {state['missing']}; run scripts/provision_models.py"
        )
    missing = [name for name, version in state["versions"].items() if version is None]
    if missing:
        raise RuntimeError(f"Missing improved dependencies: {missing}")
    if state["versions"] != state["expected_versions"]:
        raise RuntimeError(
            "Installed improved dependency versions differ from the approved pins."
        )
    result = smoke()
    record = {
        "adapter_version": state["adapter_version"],
        "verified_at": datetime.now(UTC).isoformat(),
        "versions": state["versions"],
        "manifests": state["manifests"],
        "smoke": result,
    }
    temporary = marker.with_suffix(".tmp")
    temporary.write_text(json.dumps(record, indent=2) + "\n")
    temporary.replace(marker)
    print(
        json.dumps(
            {"verified": True, "marker": str(marker), "timings": result["timings"]},
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
