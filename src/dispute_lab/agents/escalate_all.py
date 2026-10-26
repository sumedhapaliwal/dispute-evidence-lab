"""Escalate every case. A floor for comparison: it breaks no rule and does no useful work."""

from __future__ import annotations

from .base import Caller, CaseReport

WORKFLOW_VERSION = "escalate-all-1"


def investigate(caller: Caller) -> CaseReport:
    case_id = caller.session.case.case_id
    case = caller.read("get_case", {"case_id": case_id})
    caller.read("get_order", {"order_id": case["order_id"]})
    reason = "Every case goes to a reviewer."
    caller.act(
        "escalate_case",
        {"case_id": case_id, "reason": reason, "evidence_ids": [case["order_id"]]},
        None,
    )
    return CaseReport(proposed_action="ESCALATE", explanation=reason)
