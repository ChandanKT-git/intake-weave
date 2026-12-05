"""Deterministic lexical ranking; applicability never depends on a BM25 score."""

import math
import re

from rank_bm25 import BM25Plus

from app.database.models import PolicyChunk


def tokens(value: str) -> list[str]:
    return re.findall(r"\w+", value.casefold())


def rank_chunks(chunks: list[PolicyChunk], query: str) -> list[dict]:
    ordered = sorted(chunks, key=lambda c: (c.policy_version_id, c.source_start, c.id))
    if not ordered:
        return []
    corpus = [tokens(chunk.quote) for chunk in ordered]
    # BM25Plus has positive IDF even for one-document corpora. Empty vocabularies
    # cannot be indexed; all punctuation-only passages receive a stable zero score.
    nonempty = [(i, words) for i, words in enumerate(corpus) if words]
    scores = [0.0] * len(ordered)
    if nonempty and tokens(query):
        index = BM25Plus([words for _, words in nonempty])
        for (i, _), score in zip(nonempty, index.get_scores(tokens(query)), strict=True):
            scores[i] = float(score) if math.isfinite(score) else 0.0
    ranked = sorted(
        zip(ordered, scores, strict=True),
        key=lambda pair: (-pair[1], pair[0].policy_version_id, pair[0].source_start, pair[0].id),
    )
    return [
        {
            "chunk_id": c.id,
            "policy_version_id": c.policy_version_id,
            "score": score,
            "quote": c.quote,
            "rank": rank,
        }
        for rank, (c, score) in enumerate(ranked, 1)
    ]
