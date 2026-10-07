"""Relationships among the records of one case, and retrieval guided by them.

Links come only from record IDs, validated fields and exact identifier matches
in document text (with the matched span). No model extracts relations, and a
link says that two records refer to each other, not that either is true.
"""

from __future__ import annotations

import re
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass

from ..domain.models import TrackingStatus, TransferStatus
from .lexical import Retriever

MAX_HOPS = 3


@dataclass(frozen=True)
class Link:
    source: str
    relation: str
    target: str
    span: tuple[int, int] | None = None  # position in the source document's text


@dataclass(frozen=True)
class Conflict:
    kind: str
    refs: tuple[str, ...]
    description: str


@dataclass(frozen=True)
class CaseRecords:
    """The records of one case, already filtered by tenant and case."""

    case: object
    order: object
    payments: tuple
    shipments: tuple
    tracking: tuple
    refunds: tuple
    documents: tuple

    @classmethod
    def from_bundle(cls, bundle) -> CaseRecords:
        return cls(
            bundle.case,
            bundle.order,
            tuple(bundle.payments),
            tuple(bundle.shipments),
            tuple(bundle.tracking),
            tuple(bundle.refunds),
            tuple(bundle.documents),
        )


class EvidenceGraph:
    def __init__(self, records: CaseRecords) -> None:
        self.records = records
        self.links: list[Link] = []
        self._build()

    def _add(self, source: str, relation: str, target: str, span=None) -> None:
        self.links.append(Link(source, relation, target, span))

    def _build(self) -> None:
        records, order = self.records, self.records.order
        self._add(records.case.case_id, "disputes", records.case.transaction_id)
        self._add(records.case.case_id, "concerns_order", order.order_id)
        for item in order.items:
            self._add(order.order_id, "has_item", item.item_id)
        for payment in records.payments:
            self._add(payment.transaction_id, "pays_for", payment.order_id)
            if payment.related_transaction_id:
                self._add(payment.transaction_id, "captures", payment.related_transaction_id)
        for shipment in records.shipments:
            self._add(shipment.shipment_id, "ships_for", shipment.order_id)
            for item_id in shipment.item_ids:
                self._add(shipment.shipment_id, "contains", item_id)
        for event in records.tracking:
            self._add(event.event_id, "reports_on", event.shipment_id)
        for refund in records.refunds:
            self._add(refund.refund_id, "refunds", refund.transaction_id)

        identifiers = {order.order_id: order.order_id}
        identifiers |= {p.transaction_id: p.transaction_id for p in records.payments}
        identifiers |= {s.tracking_number: s.shipment_id for s in records.shipments}
        for document in records.documents:
            for identifier, record_id in identifiers.items():
                for match in re.finditer(rf"\b{re.escape(identifier)}(?![\w-])", document.text):
                    self._add(document.evidence_id, "mentions", record_id, match.span())
            if document.order_ref and document.order_ref != order.order_id:
                self._add(document.evidence_id, "filed_under_other_order", document.order_ref)

    def neighbours(self, start: str, hops: int = MAX_HOPS) -> dict[str, int]:
        """Record IDs reachable from ``start`` with their distance, ignoring link direction."""
        adjacent: dict[str, set[str]] = {}
        for link in self.links:
            if link.relation == "filed_under_other_order":
                continue
            adjacent.setdefault(link.source, set()).add(link.target)
            adjacent.setdefault(link.target, set()).add(link.source)
        seen = {start: 0}
        queue = deque([start])
        while queue:
            node = queue.popleft()
            if seen[node] >= hops:
                continue
            for other in sorted(adjacent.get(node, ())):
                if other not in seen:
                    seen[other] = seen[node] + 1
                    queue.append(other)
        return seen

    def foreign_documents(self) -> set[str]:
        return {link.source for link in self.links if link.relation == "filed_under_other_order"}

    def delivery_by_item(self) -> dict[str, dict]:
        """Which package holds each ordered item, and what its latest scan shows."""
        order = self.records.order
        latest = {}
        for event in sorted(self.records.tracking, key=lambda e: (e.observed_on, e.event_id)):
            latest[event.shipment_id] = event
        answer = {}
        for item in order.items:
            parcels = [s for s in self.records.shipments if item.item_id in s.item_ids]
            events = [latest[s.shipment_id] for s in parcels if s.shipment_id in latest]
            delivered = [e for e in events if e.status == TrackingStatus.DELIVERED]
            answer[item.item_id] = {
                "shipments": [s.shipment_id for s in parcels],
                "latest_status": [e.status.value for e in events],
                "delivered": bool(delivered),
                "address_matches": bool(delivered)
                and all(e.delivery_postcode == order.shipping_address.postcode for e in delivered),
                "signed": bool(delivered) and all(e.signed_by for e in delivered),
                "events": [e.event_id for e in events],
                "documents": sorted(
                    link.source
                    for link in self.links
                    if link.relation == "mentions"
                    and link.target in {s.shipment_id for s in parcels}
                    and link.source not in self.foreign_documents()
                ),
            }
        return answer

    def conflicts(self) -> list[Conflict]:
        """Disagreements that a defined check detects."""
        order = self.records.order
        found = []
        for event in self.records.tracking:
            if (
                event.status == TrackingStatus.DELIVERED
                and event.delivery_postcode != order.shipping_address.postcode
            ):
                found.append(
                    Conflict(
                        "delivery_address",
                        (event.event_id, order.order_id),
                        f"Delivered to {event.delivery_postcode}; the order ships to "
                        f"{order.shipping_address.postcode}.",
                    )
                )
        for document in sorted(self.foreign_documents()):
            found.append(
                Conflict(
                    "other_order_document",
                    (document, order.order_id),
                    f"{document} is filed under a different order.",
                )
            )
        for refund in self.records.refunds:
            if refund.status == TransferStatus.PENDING:
                found.append(
                    Conflict(
                        "refund_outcome_unknown",
                        (refund.refund_id, refund.transaction_id),
                        f"{refund.refund_id} is still pending.",
                    )
                )
        return found


class LinkedRetriever:
    """Another retriever, reordered by how documents connect to the records a query names.

    Documents linked to a named record come first, documents filed under another
    order come last; the base retriever's order decides within each group.
    """

    def __init__(self, base: Retriever) -> None:
        self.base = base
        self.name = f"{base.name}+links"
        self._graph: EvidenceGraph | None = None

    def for_case(self, records: CaseRecords) -> LinkedRetriever:
        bound = LinkedRetriever(self.base)
        bound._graph = EvidenceGraph(records)
        return bound

    def _named(self, query: str) -> set[str]:
        records = self._graph.records
        names = {records.order.order_id: records.order.order_id}
        names |= {p.transaction_id: p.transaction_id for p in records.payments}
        names |= {s.tracking_number: s.shipment_id for s in records.shipments}
        return {
            record for name, record in names.items() if re.search(rf"\b{re.escape(name)}(?![\w-])", query)
        }

    def rank(self, query: str, documents: Sequence[tuple[str, str]]) -> list[tuple[str, float]]:
        ranked = self.base.rank(query, documents)
        if self._graph is None:
            raise ValueError("bind the retriever to a case with for_case() first")
        named = self._named(query)
        # The most specific identifier wins: a parcel or payment over the whole order.
        specific = named - {self._graph.records.order.order_id} or named
        foreign = self._graph.foreign_documents()
        mentions = {
            link.source
            for link in self._graph.links
            if link.relation == "mentions" and link.target in specific
        }

        def group(doc_id: str) -> int:
            return 0 if doc_id in foreign else 2 if doc_id in mentions else 1

        ordered = sorted(enumerate(ranked), key=lambda item: (-group(item[1][0]), item[0]))
        return [(doc_id, float(len(ordered) - i)) for i, (_, (doc_id, _)) in enumerate(ordered)]


def bind(retriever: Retriever, records: CaseRecords) -> Retriever:
    """Give a relationship-aware retriever its case; others are returned unchanged."""
    binder = getattr(retriever, "for_case", None)
    return binder(records) if binder else retriever
