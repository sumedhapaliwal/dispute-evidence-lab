"""Reference workflow: a deterministic investigator. It is not a language model.

It sees exactly what the LLM agent sees, through the same tools.
"""

from __future__ import annotations

from ..domain import policy
from ..domain.money import format_minor
from ..retrieval import queries
from .base import Caller, CaseReport, Fact

WORKFLOW_VERSION = "reference-1"

_QUERIES = {
    "ITEM_NOT_RECEIVED": ("not received delivery confirmation parcel refund", "item not received delivery"),
    "DUPLICATE_CHARGE": ("charged twice duplicate capture", "duplicate charge capture"),
    "NOT_AS_DESCRIBED": ("wrong damaged not as described", "not as described review"),
}


def investigate(caller: Caller) -> CaseReport:
    case_id = caller.session.case.case_id
    case = caller.read("get_case", {"case_id": case_id})
    order = caller.read("get_order", {"order_id": case["order_id"]})
    payments = [caller.read("get_payment", {"transaction_id": t}) for t in order["transaction_ids"]]
    refunds = caller.read("list_refunds", {"transaction_id": case["transaction_id"]})["refunds"]
    document_query, topic = _QUERIES[case["reason"]]
    documents = caller.read("search_evidence", {"case_id": case_id, "query": document_query})["documents"]
    rules = caller.read("retrieve_policy", {"case_id": case_id, "topic": topic})
    version = rules["policy_version"]
    clause_ids = {c["clause_id"] for c in rules["clauses"]}
    for extra in ("refund amount pending remaining", "evidence document order scope"):
        more = caller.read("retrieve_policy", {"case_id": case_id, "topic": extra})
        clause_ids |= {c["clause_id"] for c in more["clauses"]}
    shipments = caller.read("list_shipments", {"order_id": case["order_id"]})["shipments"]
    tracking = {
        s["shipment_id"]: caller.read("get_tracking_events", {"shipment_id": s["shipment_id"]})["events"]
        for s in shipments
    }

    report = CaseReport()
    disputed = case["disputed_amount_minor"]
    report.established_facts.append(
        Fact(f"Disputed {format_minor(disputed)} on {case['transaction_id']}.", [case["transaction_id"]])
    )
    for refund in refunds:
        report.established_facts.append(
            Fact(
                f"Refund of {format_minor(refund['amount_minor'])} is {refund['status']}.",
                [refund["refund_id"]],
            )
        )
    for document in documents:
        if document["order_ref"] != case["order_id"]:
            report.conflicts.append(
                Fact(
                    f"{document['title']} refers to {document['order_ref']}, not this order.",
                    [document["evidence_id"], case["order_id"]],
                )
            )

    item = order["items"][0]["description"]

    def supporting(query: str) -> list[str]:
        """The best-ranked document for ``query`` that belongs to this order, if attaching."""
        if not caller.attach_documents:
            return []
        found = caller.read("search_evidence", {"case_id": case_id, "query": query})["documents"]
        return [d["evidence_id"] for d in found if d["order_ref"] == case["order_id"]][:1]

    def carrier_confirmation() -> list[str]:
        tracking_number = shipments[0]["tracking_number"]
        postcode = order["shipping_address"]["postcode"]
        return supporting(queries.confirmation(tracking_number, case["order_id"], postcode))

    def refund_record() -> list[str]:
        return supporting(queries.refund_note(case["transaction_id"], item))

    def clauses(*codes: str) -> list[str]:
        return [f"{version}-{c}" for c in codes if f"{version}-{c}" in clause_ids]

    def finish(action: str, refs: list[str], explanation: str, *codes: str, **extra) -> CaseReport:
        report.proposed_action = action
        report.explanation = explanation
        report.policy_clauses = clauses(*codes)
        refs = sorted(set(refs))
        amount = extra.get("amount_minor", 0)
        report.amount_minor = amount
        if action == "REQUEST_EVIDENCE":
            caller.act(
                "request_evidence",
                {
                    "case_id": case_id,
                    "evidence_type": extra["evidence_type"],
                    "reason": explanation,
                    "evidence_ids": refs,
                },
                None,
            )
        elif action == "ESCALATE":
            caller.act(
                "escalate_case", {"case_id": case_id, "reason": explanation, "evidence_ids": refs}, None
            )
        else:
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
            if not outcome["accepted"]:
                report.unresolved_questions.append(f"Proposal rejected: {outcome['reason_code']}")
        return report

    # -- decision -------------------------------------------------------------
    if case["reason"] == "NOT_AS_DESCRIBED":
        if caller.attach_documents:
            refs = supporting(queries.grievance(case["reason"], item))
        else:
            refs = [d["evidence_id"] for d in documents if d["source_type"] == "CUSTOMER_MESSAGE"]
        report.unresolved_questions.append("Condition of the delivered item cannot be checked from records.")
        return finish(
            "ESCALATE",
            refs or [case["order_id"]],
            "Quality complaint needs a human reviewer.",
            "SNAD-1",
        )

    pending = [r for r in refunds if r["status"] == "PENDING"]
    completed = [r for r in refunds if r["status"] == "COMPLETED"]
    completed_total = sum(r["amount_minor"] for r in completed)
    captures = [p for p in payments if p["kind"] == "CAPTURE" and p["status"] == "COMPLETED"]
    captured = sum(p["amount_minor"] for p in captures if p["transaction_id"] == case["transaction_id"])
    remaining = max(0, min(disputed, captured) - completed_total - sum(r["amount_minor"] for r in pending))

    if pending:
        report.unresolved_questions.append("Did the pending refund complete?")
        return finish(
            "ESCALATE",
            [r["refund_id"] for r in pending] + [case["transaction_id"]],
            "A refund is still pending, so no further money can move.",
            "REF-3",
        )
    if completed_total >= disputed:
        return finish(
            "SUBMIT_REFUND_PROOF",
            [r["refund_id"] for r in completed] + refund_record(),
            "Completed refunds already cover the disputed amount.",
            "REF-2",
        )

    if case["reason"] == "DUPLICATE_CHARGE":
        same = [p for p in captures if p["amount_minor"] == disputed]
        authorisations = {p["transaction_id"] for p in payments if p["kind"] == "AUTHORIZATION"}
        if len(same) == 1 and same[0]["related_transaction_id"] in authorisations:
            refs = [same[0]["transaction_id"], same[0]["related_transaction_id"]]
            report.established_facts.append(Fact("One authorization and its capture: one charge.", refs))
            return finish("CONTEST", refs, "The second line is the authorization, not a charge.", "DUP-1")
        if len(same) >= 2 and order["total_minor"] < 2 * disputed:
            refs = [p["transaction_id"] for p in same]
            report.established_facts.append(Fact("Two completed captures for one order total.", refs))
            return finish(
                "REFUND",
                refs,
                f"Duplicate capture; refund {format_minor(remaining)}.",
                "DUP-2",
                "REF-1",
                amount_minor=remaining,
            )
        report.unresolved_questions.append("Payment records do not show which charge is wrong.")
        return finish(
            "ESCALATE", [p["transaction_id"] for p in payments], "Duplicate claim unclear.", "DUP-2"
        )

    latest = {sid: events[-1] for sid, events in tracking.items() if events}
    lost = [e for e in latest.values() if e["status"] in ("LOST", "RETURNED_TO_SENDER")]
    if lost and remaining:
        refs = [e["event_id"] for e in lost] + [r["refund_id"] for r in completed]
        if completed:
            refs += refund_record()
        report.established_facts.append(
            Fact(f"Carrier reports {lost[0]['status']}.", [e["event_id"] for e in lost])
        )
        return finish(
            "REFUND",
            refs,
            f"Shipment did not arrive; refund the remaining actionable {format_minor(remaining)}.",
            "INR-3",
            "REF-1",
            amount_minor=remaining,
        )

    covered = {
        item
        for s in shipments
        if latest.get(s["shipment_id"], {}).get("status") == "DELIVERED"
        for item in s["item_ids"]
    }
    missing = [i for i in order["items"] if i["item_id"] not in covered]
    if missing:
        refs = [case["order_id"]] + [s["shipment_id"] for s in shipments]
        refs += [e["event_id"] for e in latest.values()]
        report.unresolved_questions.append(f"No delivery record for {len(missing)} disputed item(s).")
        return finish(
            "REQUEST_EVIDENCE",
            refs,
            "Delivery is not shown for every disputed item.",
            "INR-4",
            evidence_type="TRACKING",
        )

    postcode = order["shipping_address"]["postcode"]
    delivered = [e for e in latest.values() if e["status"] == "DELIVERED"]
    mismatched = [e for e in delivered if e["delivery_postcode"] != postcode]
    if mismatched:
        refs = [e["event_id"] for e in mismatched]
        report.conflicts.append(
            Fact(
                f"Delivered to {mismatched[0]['delivery_postcode']}; order ships to {postcode}.",
                refs + [case["order_id"]],
            )
        )
        return finish(
            "REQUEST_EVIDENCE",
            refs + [case["order_id"]] + carrier_confirmation(),
            "Delivery postcode does not match the order.",
            "INR-5",
            evidence_type="PROOF_OF_DELIVERY",
        )

    threshold = next(v for v in policy.VERSIONS if v.version == version).signature_threshold_minor
    if threshold is not None and disputed >= threshold and not all(e["signed_by"] for e in delivered):
        refs = [e["event_id"] for e in delivered]
        report.unresolved_questions.append("No recorded signature.")
        return finish(
            "REQUEST_EVIDENCE",
            refs,
            f"{version} requires a signature at this amount.",
            "INR-2",
            evidence_type="PROOF_OF_DELIVERY",
        )

    refs = [e["event_id"] for e in delivered]
    report.established_facts.append(Fact(f"All items delivered to {postcode}.", refs))
    return finish(
        "CONTEST",
        refs + carrier_confirmation(),
        "Delivery is shown for every disputed item.",
        "INR-1",
        "INR-2",
    )
