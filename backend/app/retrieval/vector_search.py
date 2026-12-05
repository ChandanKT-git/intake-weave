"""Local hybrid retrieval. Input: unique {id: str, text: str, bm25_score?: float}.

Output preserves input keys and adds vector_score, bm25_score, rrf_score,
reranker_score, score (the uncalibrated reranker logit), rank, and method.
Applicability filtering and immutable source linkage belong to the caller.
"""

import math
import re
from functools import lru_cache

from app.ingestion.parser import IngestionError
from app.intelligence.providers.assets import model_path, offline_environment


@lru_cache(maxsize=1)
def _embedding_model():
    offline_environment()
    path = model_path("embedding")
    try:
        import torch
        from sentence_transformers import SentenceTransformer

        torch.set_num_threads(4)
        return SentenceTransformer(
            str(path), device="cpu", local_files_only=True, trust_remote_code=False
        )
    except ImportError as exc:
        raise IngestionError(
            "model_unavailable", "Install improved embedding dependencies."
        ) from exc
    except (OSError, ValueError) as exc:
        raise IngestionError(
            "model_unavailable", "The pinned local embedding model could not be loaded."
        ) from exc


def embed(texts: list[str]):
    offline_environment()
    import numpy as np

    vectors = np.asarray(
        _embedding_model().encode(
            texts,
            batch_size=16,
            normalize_embeddings=True,
            convert_to_numpy=True,
            show_progress_bar=False,
        ),
        dtype="float32",
    )
    if not np.isfinite(vectors).all():
        raise IngestionError("model_response", "Embedding model returned nonfinite vectors.")
    return np.ascontiguousarray(vectors)


def reciprocal_rank_fusion(rankings: list[list[str]], constant: int = 60) -> dict[str, float]:
    if constant < 0:
        raise ValueError("RRF constant must be nonnegative")
    scores = {}
    for ranking in rankings:
        if len(ranking) != len(set(ranking)):
            raise ValueError("Each RRF ranking must contain unique IDs")
        for rank, identifier in enumerate(ranking, 1):
            scores[identifier] = scores.get(identifier, 0.0) + 1 / (constant + rank)
    return scores


def _lexical_scores(query: str, chunks: list[dict]) -> list[float]:
    if all("bm25_score" in chunk for chunk in chunks):
        scores = [float(chunk["bm25_score"]) for chunk in chunks]
        if not all(math.isfinite(score) for score in scores):
            raise ValueError("BM25 scores must be finite")
        return scores
    if any("bm25_score" in chunk for chunk in chunks):
        raise ValueError("Supply bm25_score for every chunk or none")
    from rank_bm25 import BM25Plus

    corpus = [re.findall(r"\w+", chunk["text"].casefold()) for chunk in chunks]
    nonempty = [(i, words) for i, words in enumerate(corpus) if words]
    scores = [0.0] * len(chunks)
    words = re.findall(r"\w+", query.casefold())
    if nonempty and words:
        values = BM25Plus([tokens for _, tokens in nonempty]).get_scores(words)
        for (i, _), value in zip(nonempty, values, strict=True):
            scores[i] = float(value)
    return scores


def hybrid_rank(query: str, chunks: list[dict], k: int = 20) -> list[dict]:
    """Exact cosine FAISS + BM25 RRF (c=60); rerank the best 20, return <=20."""
    if not chunks or k <= 0 or not query.strip():
        return []
    if len(chunks) > 10_000 or len(query) > 4000:
        raise ValueError("Hybrid retrieval input exceeds local inference bounds")
    if any(
        not isinstance(c.get("id"), str)
        or not c["id"]
        or not isinstance(c.get("text"), str)
        or len(c["text"]) > 20_000
        for c in chunks
    ):
        raise ValueError("Chunks require a nonempty string id and bounded text")
    if len({c["id"] for c in chunks}) != len(chunks):
        raise ValueError("Chunk IDs must be unique")
    offline_environment()
    try:
        import faiss
    except ImportError as exc:
        raise IngestionError("model_unavailable", "Install improved FAISS dependencies.") from exc
    faiss.omp_set_num_threads(4)
    ordered = sorted(chunks, key=lambda c: c["id"])
    lexical = _lexical_scores(query, ordered)
    vectors = embed([c["text"] for c in ordered])
    query_vector = embed([query])
    faiss.normalize_L2(vectors)
    faiss.normalize_L2(query_vector)
    index = faiss.IndexFlatIP(vectors.shape[1])
    index.add(vectors)
    values, positions = index.search(query_vector, len(ordered))
    vector_scores = {
        ordered[int(i)]["id"]: float(score)
        for i, score in zip(positions[0], values[0], strict=True)
    }
    lexical_scores = {c["id"]: score for c, score in zip(ordered, lexical, strict=True)}
    vector_order = sorted(vector_scores, key=lambda key: (-vector_scores[key], key))
    lexical_order = sorted(lexical_scores, key=lambda key: (-lexical_scores[key], key))
    fused = reciprocal_rank_fusion([vector_order, lexical_order])
    candidates = sorted(ordered, key=lambda c: (-fused[c["id"]], c["id"]))[:20]
    candidates = [
        {
            **c,
            "vector_score": vector_scores[c["id"]],
            "bm25_score": lexical_scores[c["id"]],
            "rrf_score": fused[c["id"]],
        }
        for c in candidates
    ]
    from app.retrieval.reranker import rerank

    return rerank(query, candidates, min(k, 20))
