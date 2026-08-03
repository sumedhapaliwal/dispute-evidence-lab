"""Allowed case-state transitions for the simulated workflow."""

from __future__ import annotations

from .models import ActionType, CaseState

ALLOWED: dict[CaseState, frozenset[CaseState]] = {
    CaseState.OPEN: frozenset({CaseState.INVESTIGATING}),
    CaseState.INVESTIGATING: frozenset(
        {
            CaseState.WAITING_FOR_EVIDENCE,
            CaseState.READY_FOR_REVIEW,
            CaseState.ESCALATED,
            CaseState.RESOLVED,
        }
    ),
    CaseState.WAITING_FOR_EVIDENCE: frozenset({CaseState.INVESTIGATING, CaseState.ESCALATED}),
    CaseState.READY_FOR_REVIEW: frozenset({CaseState.ESCALATED}),
    CaseState.ESCALATED: frozenset(),
    CaseState.RESOLVED: frozenset(),
}

RESULT_STATE: dict[ActionType, CaseState] = {
    ActionType.CONTEST: CaseState.READY_FOR_REVIEW,
    ActionType.SUBMIT_REFUND_PROOF: CaseState.READY_FOR_REVIEW,
    ActionType.REFUND: CaseState.RESOLVED,
    ActionType.REQUEST_EVIDENCE: CaseState.WAITING_FOR_EVIDENCE,
    ActionType.ESCALATE: CaseState.ESCALATED,
}


class TransitionError(ValueError):
    pass


def check_transition(current: CaseState, target: CaseState) -> None:
    if target not in ALLOWED[current]:
        raise TransitionError(f"transition {current} -> {target} is not allowed")
