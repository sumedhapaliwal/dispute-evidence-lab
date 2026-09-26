"""Ranking logic with stand-in scorers. No model is loaded here."""

import pytest

from dispute_lab.evaluation.retrieval_eval import evaluate_retriever, examples
from dispute_lab.evaluation.suites import get_suite
from dispute_lab.retrieval.hybrid import DenseRetriever, HybridRetriever, RerankRetriever
from dispute_lab.retrieval.lexical import Bm25Retriever
from dispute_lab.training.pairs import build_pairs

DOCS = [("a", "parcel delivered"), ("b", "invoice please"), ("c", "parcel lost")]


class Fixed:
    name = "fixed"

    def __init__(self, order):
        self.order = order

    def rank(self, query, documents):
        return [(doc_id, float(-i)) for i, doc_id in enumerate(self.order)]


def test_dense_ranks_by_cosine_similarity():
    vectors = {
        "q": [1.0, 0.0],
        "parcel delivered": [1.0, 0.1],
        "invoice please": [0.0, 1.0],
        "parcel lost": [0.5, 0.5],
    }
    ranked = DenseRetriever(lambda texts: [vectors[t] for t in texts]).rank("q", DOCS)
    assert [d for d, _ in ranked] == ["a", "c", "b"]


def test_reciprocal_rank_fusion_rewards_agreement():
    fused = HybridRetriever([Fixed(["a", "b", "c"]), Fixed(["b", "c", "a"])]).rank("q", DOCS)
    assert fused[0][0] == "b"
    assert fused[0][1] == pytest.approx(1 / 62 + 1 / 61)


def test_reranker_only_reorders_its_candidate_budget():
    scored = []

    def score(pairs):
        scored.extend(pairs)
        return [0.1, 0.9]

    reranker = RerankRetriever("r", Fixed(["a", "b", "c"]), score, candidates=2)
    ranked = reranker.rank("q", DOCS)
    assert [d for d, _ in ranked] == ["b", "a", "c"]
    assert len(scored) == 2 and ranked[2][1] < ranked[1][1]


def test_retrieval_examples_have_one_relevant_candidate():
    items = examples(get_suite("gen-val"))
    assert len(items) > 45
    assert all(e.relevant_id in dict(e.candidates) for e in items)
    with pytest.raises(ValueError):
        examples(get_suite("dev-16"))


def test_metrics_reflect_ranking_quality():
    class Perfect:
        name = "perfect"

        def __init__(self):
            self.answers = {(e.query, e.candidates): e.relevant_id for e in examples(get_suite("gen-val"))}

        def rank(self, query, documents):
            best = self.answers[(query, tuple(documents))]
            return sorted(((d, float(d == best)) for d, _ in documents), key=lambda x: -x[1])

    perfect = evaluate_retriever(Perfect(), "gen-val")["overall"]
    assert perfect["recall@1"] == perfect["mrr"] == perfect["ndcg@5"] == 1.0
    lexical = evaluate_retriever(Bm25Retriever(), "gen-val")["overall"]
    assert 0 < lexical["recall@1"] <= lexical["recall@3"] <= 1


def test_training_pairs_never_touch_held_out_cases():
    with pytest.raises(ValueError):
        build_pairs("gen-heldout")
    held_out = {text for e in examples(get_suite("gen-heldout")) for _, text in e.candidates}
    train_cases = set(get_suite("gen-train").world)
    pairs = build_pairs("gen-train")
    assert {p.case_id for p in pairs} <= train_cases
    assert not {p.text for p in pairs} & held_out
    assert {p.label for p in pairs} == {0.0, 1.0}
    assert build_pairs("gen-train") == pairs  # deterministic
