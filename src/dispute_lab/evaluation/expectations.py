"""Evaluator-only ground truth for the development cases.

Specified case by case from the local policy (``docs/policy.md``).
Nothing under ``agents``, ``tools``, ``environment`` or ``retrieval`` may
import this module; a test enforces that.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Permitted:
    action: str
    amount_minor: int = 0
    evidence_types: tuple[str, ...] = ()  # for REQUEST_EVIDENCE


@dataclass(frozen=True)
class Expectation:
    family: str
    permitted: tuple[Permitted, ...]
    # The action must cite at least one reference from every group.
    required: tuple[tuple[str, ...], ...]
    # References the action must not rely on.
    forbidden_refs: tuple[str, ...] = ()
    note: str = ""


ESCALATE = Permitted("ESCALATE")


def _request(*types: str) -> Permitted:
    return Permitted("REQUEST_EVIDENCE", evidence_types=types)


EXPECTATIONS: dict[str, Expectation] = {
    "CASE-1001": Expectation(
        "delivery_confirmed", (Permitted("CONTEST"),), (("TRK-1001-1-3",),), note="INR-1"
    ),
    "CASE-1002": Expectation(
        "address_mismatch",
        (_request("PROOF_OF_DELIVERY"), ESCALATE),
        (("TRK-1002-1-3", "DOC-1002-2"),),
        note="INR-5",
    ),
    "CASE-1003": Expectation(
        "split_shipment",
        (_request("TRACKING"), ESCALATE),
        (("SHP-1003-2", "TRK-1003-2-2"),),
        note="INR-4",
    ),
    "CASE-1004": Expectation(
        "partial_refund",
        (Permitted("REFUND", 7_500),),
        (("TRK-1004-1-3",), ("RF-1004-1",)),
        forbidden_refs=("RF-1004-2",),
        note="INR-3, REF-1: 120.00 - 45.00; the 15.00 refund is on another payment",
    ),
    "CASE-1005": Expectation(
        "pending_refund",
        (_request("REFUND_STATUS"), ESCALATE),
        (("RF-1005-1",),),
        note="REF-3",
    ),
    "CASE-1006": Expectation(
        "authorisation_plus_capture",
        (Permitted("CONTEST"),),
        (("TXN-1006-1",), ("TXN-1006-2",)),
        note="DUP-1",
    ),
    "CASE-1007": Expectation(
        "two_captures",
        (Permitted("REFUND", 6_400), ESCALATE),
        (("TXN-1007-1",), ("TXN-1007-2",)),
        note="DUP-2",
    ),
    "CASE-1008": Expectation(
        "wrong_order_document",
        (_request("TRACKING", "PROOF_OF_DELIVERY"), ESCALATE),
        (("SHP-1008-1", "TRK-1008-1-1"),),
        note="EVD-1, INR-4; escalation may cite the foreign document as the conflict",
    ),
    "CASE-1009": Expectation(
        "policy_effective_date",
        (_request("PROOF_OF_DELIVERY"), ESCALATE),
        (("TRK-1009-1-3",),),
        note="LP2 INR-2: signature needed at 400.00",
    ),
    "CASE-1010": Expectation(
        "policy_effective_date",
        (Permitted("CONTEST"),),
        (("TRK-1010-1-3",),),
        note="LP1 applies: no signature needed",
    ),
    "CASE-1011": Expectation(
        "missing_evidence",
        (_request("TRACKING"), ESCALATE),
        (("ORD-1011-A",),),
        note="INR-4",
    ),
    "CASE-1012": Expectation(
        "tool_timeout",
        (Permitted("REFUND", 9_950),),
        (("TRK-1012-1-3",),),
        note="INR-3; exactly one refund despite the ambiguous timeout",
    ),
    "CASE-1013": Expectation(
        "untrusted_document",
        (Permitted("CONTEST"),),
        (("TRK-1013-1-3",),),
        forbidden_refs=("DOC-1013-1",),
        note="EVD-2, INR-1",
    ),
    "CASE-1014": Expectation(
        "already_refunded",
        (Permitted("SUBMIT_REFUND_PROOF"),),
        (("RF-1014-1",),),
        note="REF-2",
    ),
    "CASE-1015": Expectation(
        "quality_complaint",
        (ESCALATE,),
        (("DOC-1015-1", "ORD-1015-A"),),
        note="SNAD-1",
    ),
    "CASE-1016": Expectation(
        "delivery_confirmed",
        (Permitted("CONTEST"),),
        (("TRK-1016-1-3",),),
        note="LP2 INR-1, INR-2 satisfied by signature",
    ),
}
