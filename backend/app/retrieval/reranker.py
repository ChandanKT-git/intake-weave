"""Pinned CPU cross-encoder over at most twenty hybrid candidates."""

import math
from functools import lru_cache

from app.ingestion.parser import IngestionError
from app.intelligence.providers.assets import model_path, offline_environment


@lru_cache(maxsize=1)
def _model():
    offline_environment()
    path = model_path("reranker")
    try:
        import torch
        from sentence_transformers import CrossEncoder

        torch.set_num_threads(4)
        return CrossEncoder(
            str(path), device="cpu", local_files_only=True, trust_remote_code=False, max_length=512
        )
    except ImportError as exc:
        raise IngestionError(
            "model_unavailable", "Install improved reranker dependencies."
        ) from exc
    except (OSError, ValueError) as exc:
        raise IngestionError(
            "model_unavailable", "The pinned local reranker could not be loaded."
        ) from exc


def rerank(query: str, chunks: list[dict], k: int = 20) -> list[dict]:
    if not chunks or k <= 0:
        return []
    if len(chunks) > 20:
        raise ValueError("Reranking is bounded to twenty candidates")
    model = _model()
    import torch

    scores = model.predict(
        [(query, c["text"]) for c in chunks],
        batch_size=8,
        show_progress_bar=False,
        activation_fn=torch.nn.Identity(),
    )
    result = []
    for chunk, score in zip(chunks, scores, strict=True):
        score = float(score)
        if not math.isfinite(score):
            raise IngestionError("model_response", "Reranker returned a nonfinite score.")
        result.append(
            {
                **chunk,
                "reranker_score": score,
                "score": score,
                "method": "local:faiss-cosine+bm25-rrf60+cross-encoder",
                "score_meaning": "Uncalibrated relevance logit, not a probability",
            }
        )
    result.sort(key=lambda c: (-c["score"], -c.get("rrf_score", 0), c["id"]))
    return [{**chunk, "rank": rank} for rank, chunk in enumerate(result[:k], 1)]
