"""Optional second check on a proposal, run before the validator may execute it.

It applies the policy to the evidence graph and can only hold a proposal; it
cannot execute or change one, and the validator still applies afterwards. It is
rule-based, written from the same policy, and is not an independent reviewer.
"""

from __future__ import annotations

from ..domain import policy
from ..domain.models import ActionType, DisputeReason, PaymentKind, TrackingStatus, TransferStatus
from ..retrieval.links import CaseRecords, EvidenceGraph

VERIFIER_VERSION = "rules-1"
HOLD = "VERIFIER_HOLD"


def verify(records: CaseRecords, action: ActionType, amount_minor: int, evidence_ids: list[str]) -> list[str]:
    """Return objections to the proposal; an empty list lets it through."""
    case, graph = records.case, EvidenceGraph(records)
    disputed = next(p for p in records.payments if p.transaction_id == case.transaction_id)
    breakdown = policy.amount_breakdown(case, disputed, records.refunds)
    captures = [
        p
        for p in records.payments
        if p.kind == PaymentKind.CAPTURE
        and p.status == TransferStatus.COMPLETED
        and p.amount_minor == case.disputed_amount_minor
    ]
    lost = {TrackingStatus.LOST, TrackingStatus.RETURNED_TO_SENDER}
    objections = [
        f"{ref} is filed under another order" for ref in sorted(graph.foreign_documents() & set(evidence_ids))
    ]

    if action == ActionType.CONTEST:
        if case.reason == DisputeReason.NOT_AS_DESCRIBED:
            objections.append("quality complaints need a human reviewer (SNAD-1)")
        elif case.reason == DisputeReason.DUPLICATE_CHARGE:
            if len(captures) != 1 or not captures[0].related_transaction_id:
                objections.append("records do not show one authorization and one capture (DUP-1)")
        else:
            items = graph.delivery_by_item().values()
            if not all(i["delivered"] and i["address_matches"] for i in items):
                objections.append("not every item was delivered to the order address (INR-1)")
            version = policy.version_for(disputed.created_on)
            threshold = version.signature_threshold_minor
            if threshold is not None and case.disputed_amount_minor >= threshold:
                if not all(i["signed"] for i in items):
                    objections.append(f"{version.version} requires a signature at this amount (INR-2)")
    elif action == ActionType.REFUND:
        if breakdown.pending_refunds_minor:
            objections.append("a refund is still pending (REF-3)")
        if amount_minor != breakdown.remaining_minor:
            objections.append("the amount differs from the remaining actionable amount (REF-1)")
        duplicate = case.reason == DisputeReason.DUPLICATE_CHARGE and len(captures) >= 2
        if not duplicate and not any(e.status in lost for e in records.tracking):
            objections.append("no lost or returned parcel and no duplicate capture (INR-3, DUP-2)")
    elif action == ActionType.SUBMIT_REFUND_PROOF:
        if breakdown.completed_refunds_minor < case.disputed_amount_minor:
            objections.append("completed refunds do not cover the disputed amount (REF-2)")
    return objections
