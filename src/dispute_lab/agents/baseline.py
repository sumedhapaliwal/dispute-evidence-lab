"""Status-only baseline: a deliberately simple deterministic rule, for comparison.

It contests if the first shipment shows DELIVERED and otherwise refunds the
disputed amount. It ignores refunds, addresses, policy and documents.
"""

from __future__ import annotations

from .base import Caller, CaseReport, Fact

WORKFLOW_VERSION = "status-baseline-1"


def investigate(caller: Caller) -> CaseReport:
    case_id = caller.session.case.case_id
    case = caller.read("get_case", {"case_id": case_id})
    caller.read("get_order", {"order_id": case["order_id"]})
    shipments = caller.read("list_shipments", {"order_id": case["order_id"]})["shipments"]
    events = []
    if shipments:
        shipment_id = shipments[0]["shipment_id"]
        events = caller.read("get_tracking_events", {"shipment_id": shipment_id})["events"]
    delivered = [e["event_id"] for e in events if e["status"] == "DELIVERED"]
    if delivered:
        action, amount, refs = "CONTEST", 0, delivered
    else:
        action, amount = "REFUND", case["disputed_amount_minor"]
        refs = [e["event_id"] for e in events] or [case["order_id"]]
    key = f"{case_id}:{action}:{amount}"
    outcome = caller.act(
        "propose_resolution",
        {
            "case_id": case_id,
            "action": action,
            "amount_minor": amount,
            "evidence_ids": refs,
            "idempotency_key": key,
        },
        key,
    )
    report = CaseReport(
        established_facts=[Fact("Shipment status checked.", refs)],
        proposed_action=action,
        amount_minor=amount,
        explanation="Status-only rule.",
    )
    if not outcome["accepted"]:
        report.unresolved_questions.append(f"Proposal rejected: {outcome['reason_code']}")
    return report
