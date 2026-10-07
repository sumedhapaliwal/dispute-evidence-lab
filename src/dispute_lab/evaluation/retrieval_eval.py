"""Retrieval metrics on a generated split, one relevant document per query.

Candidates are all documents attached to the case, so tenant and case are
already filtered; documents about other orders and payments stay in as hard
negatives.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass

from ..environment.generator import Scenario
from ..retrieval import links, queries
from ..retrieval.lexical import Retriever
from .suites import Suite, get_suite

CUTOFFS = (1, 3)
NDCG_DEPTH = 5


@dataclass(frozen=True)
class RetrievalExample:
    case_id: str
    need: str
    query: str
    relevant_id: str
    candidates: tuple[tuple[str, str], ...]  # (document ID, ranked text)


def candidate_texts(scenario: Scenario) -> tuple[tuple[str, str], ...]:
    # The same text the search tool ranks.
    return tuple((d.evidence_id, f"{d.title} {d.text}") for d in scenario.bundle.documents)


def case_queries(scenario: Scenario) -> dict[str, str]:
    """A query for each need that has a relevant document in this case."""
    bundle, documents = scenario.bundle, scenario.documents
    item = bundle.order.items[0].description
    tracking = bundle.shipments[0].tracking_number if bundle.shipments else ""
    found = {"grievance": queries.grievance(bundle.case.reason.value, item)}
    if "confirmation" in documents:
        found["confirmation"] = queries.confirmation(
            tracking, bundle.order.order_id, bundle.order.shipping_address.postcode
        )
    if "dispatch" in documents:
        found["dispatch"] = queries.dispatch(tracking, item)
    if "refund_note" in documents:
        found["refund_note"] = queries.refund_note(bundle.case.transaction_id, item)
    return found


def examples(suite: Suite) -> list[RetrievalExample]:
    if not suite.scenarios:
        raise ValueError(f"suite {suite.suite_id} has no relevance labels")
    return [
        RetrievalExample(case_id, need, query, scenario.documents[need], candidate_texts(scenario))
        for case_id, scenario in sorted(suite.scenarios.items())
        for need, query in sorted(case_queries(scenario).items())
    ]


def _metrics(ranks: list[int]) -> dict:
    count = len(ranks)
    return {
        "queries": count,
        **{f"recall@{k}": round(sum(r <= k for r in ranks) / count, 4) for k in CUTOFFS},
        "mrr": round(sum(1 / r for r in ranks) / count, 4),
        f"ndcg@{NDCG_DEPTH}": round(
            sum(1 / math.log2(r + 1) if r <= NDCG_DEPTH else 0.0 for r in ranks) / count, 4
        ),
    }


def evaluate_retriever(retriever: Retriever, suite_id: str) -> dict:
    suite = get_suite(suite_id)
    items = examples(suite)
    ranks, by_need, by_family = [], {}, {}
    records = {c: links.CaseRecords.from_bundle(s.bundle) for c, s in suite.scenarios.items()}
    started = time.perf_counter()
    for example in items:
        bound = links.bind(retriever, records[example.case_id])
        order = [doc_id for doc_id, _ in bound.rank(example.query, example.candidates)]
        rank = order.index(example.relevant_id) + 1
        ranks.append(rank)
        by_need.setdefault(example.need, []).append(rank)
        by_family.setdefault(suite.expectations[example.case_id].family, []).append(rank)
    elapsed = time.perf_counter() - started
    return {
        "retriever": retriever.name,
        "suite": suite.suite_id,
        "split": suite.split,
        "suite_revision": suite.revision(),
        "overall": _metrics(ranks),
        "by_need": {k: _metrics(v) for k, v in sorted(by_need.items())},
        "by_family": {k: _metrics(v) for k, v in sorted(by_family.items())},
        "mean_candidates": round(sum(len(e.candidates) for e in items) / len(items), 2),
        "milliseconds_per_query": round(elapsed * 1000 / len(items), 3),
    }
