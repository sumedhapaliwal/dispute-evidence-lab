"""Small Okapi BM25 ranker over already-scoped candidate documents."""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Sequence
from typing import Protocol

_TOKEN = re.compile(r"[a-z0-9]+")
_STOP = frozenset("a an and are as at be by for from i in is it my of on or that the this to was we".split())


def tokenize(text: str) -> list[str]:
    return [t for t in _TOKEN.findall(text.lower().replace("_", " ")) if t not in _STOP]


def rank(
    query: str, documents: Sequence[tuple[str, str]], k1: float = 1.5, b: float = 0.75
) -> list[tuple[str, float]]:
    """Rank ``(doc_id, text)`` pairs. Ties break by ID so results are deterministic.

    The caller must filter by tenant and case before calling; nothing here does.
    """
    if not documents:
        return []
    tokens = {doc_id: tokenize(text) for doc_id, text in documents}
    average = sum(len(t) for t in tokens.values()) / len(tokens) or 1.0
    frequency = Counter(term for t in tokens.values() for term in set(t))
    scores: list[tuple[str, float]] = []
    for doc_id, doc_tokens in tokens.items():
        counts = Counter(doc_tokens)
        score = 0.0
        for term in set(tokenize(query)):
            tf = counts.get(term, 0)
            if not tf:
                continue
            idf = math.log(1 + (len(tokens) - frequency[term] + 0.5) / (frequency[term] + 0.5))
            score += idf * tf * (k1 + 1) / (tf + k1 * (1 - b + b * len(doc_tokens) / average))
        scores.append((doc_id, round(score, 6)))
    return sorted(scores, key=lambda item: (-item[1], item[0]))


class Retriever(Protocol):
    """Orders already-scoped candidates for a query, best first."""

    name: str

    def rank(self, query: str, documents: Sequence[tuple[str, str]]) -> list[tuple[str, float]]: ...


class Bm25Retriever:
    name = "bm25"

    def rank(self, query: str, documents: Sequence[tuple[str, str]]) -> list[tuple[str, float]]:
        return rank(query, documents)
