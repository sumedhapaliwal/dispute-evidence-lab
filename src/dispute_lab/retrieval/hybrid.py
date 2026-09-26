"""Dense retrieval, rank fusion and cross-encoder reranking.

Models are passed in as plain callables so that the ranking logic has no
machine-learning dependency. ``retrieval.models`` supplies the real ones.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence

from .lexical import Retriever

Documents = Sequence[tuple[str, str]]
Encoder = Callable[[list[str]], list[list[float]]]  # texts -> vectors
PairScorer = Callable[[list[tuple[str, str]]], list[float]]  # (query, text) -> relevance

RRF_K = 60
RERANK_CANDIDATES = 10


def _ordered(scores: dict[str, float]) -> list[tuple[str, float]]:
    return sorted(scores.items(), key=lambda item: (-item[1], item[0]))


def _cosine(a: list[float], b: list[float]) -> float:
    norm = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return sum(x * y for x, y in zip(a, b, strict=True)) / norm if norm else 0.0


class DenseRetriever:
    name = "dense"

    def __init__(self, encode: Encoder) -> None:
        self._encode = encode

    def rank(self, query: str, documents: Documents) -> list[tuple[str, float]]:
        if not documents:
            return []
        vectors = self._encode([query] + [text for _, text in documents])
        return _ordered(
            {doc_id: _cosine(vectors[0], v) for (doc_id, _), v in zip(documents, vectors[1:], strict=True)}
        )


class HybridRetriever:
    """Reciprocal rank fusion: a document scores ``sum(1 / (k + rank))`` over the rankers."""

    name = "hybrid"

    def __init__(self, rankers: Sequence[Retriever], k: int = RRF_K) -> None:
        self._rankers, self._k = tuple(rankers), k

    def rank(self, query: str, documents: Documents) -> list[tuple[str, float]]:
        scores = {doc_id: 0.0 for doc_id, _ in documents}
        for ranker in self._rankers:
            for position, (doc_id, _) in enumerate(ranker.rank(query, documents), 1):
                scores[doc_id] += 1 / (self._k + position)
        return _ordered(scores)


class RerankRetriever:
    """Reorder the first ``candidates`` results of another retriever with a pair scorer."""

    def __init__(
        self, name: str, first: Retriever, score: PairScorer, candidates: int = RERANK_CANDIDATES
    ) -> None:
        self.name, self._first, self._score, self._candidates = name, first, score, candidates

    def rank(self, query: str, documents: Documents) -> list[tuple[str, float]]:
        ranked = self._first.rank(query, documents)
        texts = dict(documents)
        head, tail = ranked[: self._candidates], ranked[self._candidates :]
        if not head:
            return ranked
        scores = self._score([(query, texts[doc_id]) for doc_id, _ in head])
        reordered = _ordered({doc_id: float(s) for (doc_id, _), s in zip(head, scores, strict=True)})
        floor = min(score for _, score in reordered)
        # Documents outside the candidate budget keep their order, below every reranked one.
        return reordered + [(doc_id, floor - position) for position, (doc_id, _) in enumerate(tail, 1)]
