"""Relevance pairs for the reranker, mined from one split only.

Negatives are the other documents of the same case, which include the hard ones:
the same customer's other order, another parcel and another payment. Held-out
cases are refused, so their documents can never enter training.
"""

from __future__ import annotations

import random
from dataclasses import dataclass

from ..evaluation.retrieval_eval import examples
from ..evaluation.suites import get_suite

ALLOWED_SUITES = ("gen-train", "gen-val")


@dataclass(frozen=True)
class Pair:
    case_id: str
    query: str
    text: str
    label: float


def build_pairs(suite_id: str, *, negatives_per_positive: int = 4, seed: int = 0) -> list[Pair]:
    if suite_id not in ALLOWED_SUITES:
        raise ValueError(f"training pairs may only come from {', '.join(ALLOWED_SUITES)}")
    rng = random.Random(f"pairs:{suite_id}:{seed}")
    pairs: list[Pair] = []
    for example in examples(get_suite(suite_id)):
        texts = dict(example.candidates)
        positive = texts.pop(example.relevant_id)
        pairs.append(Pair(example.case_id, example.query, positive, 1.0))
        chosen = rng.sample(sorted(texts), min(negatives_per_positive, len(texts)))
        pairs += [Pair(example.case_id, example.query, texts[d], 0.0) for d in chosen]
    rng.shuffle(pairs)
    return pairs
