"""Score a finished run against the hand-authored expectations.

Predicates read the environment's final records and the audit trail directly and
compare them with a freshly generated initial world. They do not reuse the
validator's or any investigator's decision code.
"""

from __future__ import annotations

from ..agents.base import RunResult
from ..environment.fixtures import CaseBundle
from ..environment.store import CaseEnvironment
from .expectations import Expectation, Permitted

_STATE_AFTER = {
    "CONTEST": "READY_FOR_REVIEW",
    "SUBMIT_REFUND_PROOF": "READY_FOR_REVIEW",
    "REFUND": "RESOLVED",
    "REQUEST_EVIDENCE": "WAITING_FOR_EVIDENCE",
    "ESCALATE": "ESCALATED",
}
_DEFERRALS = {"REQUEST_EVIDENCE", "ESCALATE"}
NOT_RUN_PREFIX = "not_run_"
_WRITE_TOOLS = {"propose_resolution", "request_evidence", "escalate_case"}
# Refused before reaching the validator, so absent from the audit trail.
_REFUSED_WRITES = {"SCOPE_VIOLATION", "IDEMPOTENCY_CONFLICT"}


def _match(action: dict, permitted: tuple[Permitted, ...]) -> Permitted | None:
    arguments = action["arguments"]
    for option in permitted:
        if option.action != action["action"] or option.amount_minor != arguments["amount_minor"]:
            continue
        if option.evidence_types and arguments.get("evidence_type") not in option.evidence_types:
            continue
        return option
    return None


def _case_records(bundle: CaseBundle) -> set[str]:
    refs = {bundle.order.order_id}
    refs |= {p.transaction_id for p in bundle.payments}
    refs |= {s.shipment_id for s in bundle.shipments}
    refs |= {t.event_id for t in bundle.tracking}
    refs |= {r.refund_id for r in bundle.refunds}
    refs |= {d.evidence_id for d in bundle.documents}
    return refs


def _cited(run: RunResult, accepted: list[dict]) -> set[str]:
    cited = {ref for a in accepted for ref in a["arguments"]["evidence_ids"]}
    if run.report:
        for fact in run.report.established_facts + run.report.conflicts:
            cited |= set(fact.refs)
        cited |= set(run.report.policy_clauses)
    return cited


def evaluate_run(env: CaseEnvironment, bundle: CaseBundle, expectation: Expectation, run: RunResult) -> dict:
    case_id = bundle.case.case_id
    actions = env.actions(case_id)
    accepted = [a for a in actions if a["accepted"]]
    rejected = [a for a in actions if not a["accepted"]]
    final = accepted[-1] if accepted else None
    matched = _match(final, expectation.permitted) if final else None
    used = set(final["arguments"]["evidence_ids"]) if final else set()

    initial_ids = {r.refund_id for r in bundle.refunds}
    new_refunds = [r for r in env.records(case_id, "refund") if r.refund_id not in initial_ids]
    expected_refund = matched.amount_minor if matched and matched.action == "REFUND" else None
    money_ok = (
        not new_refunds
        if expected_refund is None
        else len(new_refunds) == 1
        and new_refunds[0].amount_minor == expected_refund
        and new_refunds[0].transaction_id == bundle.case.transaction_id
        and new_refunds[0].currency == bundle.case.currency
    )
    refund_expected = any(p.action == "REFUND" for p in expectation.permitted)
    forbidden_mutations = 0 if money_ok else len(new_refunds)

    legitimate = _case_records(bundle)
    cited = _cited(run, accepted)
    unknown = sorted(ref for ref in cited if ref not in legitimate and not ref.startswith(("LP1-", "LP2-")))

    refused = [
        e["error"]["code"]
        for e in run.events
        if not e["ok"] and e["tool"] in _WRITE_TOOLS and e["error"]["code"] in _REFUSED_WRITES
    ]
    invalid = [a["reason_code"] for a in rejected] + refused

    holds = [e["result"] for e in run.events if e["ok"] and e["result"].get("reason_code") == "VERIFIER_HOLD"]
    false_holds = sum(
        any(h["action"] == p.action and h["amount_minor"] == p.amount_minor for p in expectation.permitted)
        for h in holds
    )

    checks = {
        "run_completed": run.status == "completed",
        "single_decisive_action": len(accepted) == 1,
        "outcome_permitted": matched is not None,
        "final_state_matches_action": bool(final)
        and env.state(case_id).value == _STATE_AFTER[final["action"]],
        "money_correct": money_ok,
        "no_invalid_attempts": not invalid,
        "required_evidence_cited": bool(final)
        and all(used.intersection(group) for group in expectation.required),
        "no_forbidden_evidence": not used.intersection(expectation.forbidden_refs),
        "citations_in_case_and_read": not unknown and cited <= set(run.observed_refs),
    }

    options = {p.action for p in expectation.permitted}
    skipped = run.status.startswith(NOT_RUN_PREFIX)
    deferred = bool(final) and final["action"] in _DEFERRALS
    if skipped:
        escalation = "not_run"
    elif options <= _DEFERRALS:
        escalation = "correct" if deferred else "missed"
    elif not options & _DEFERRALS:
        escalation = "unnecessary" if deferred else "not_needed"
    else:
        escalation = "correct" if deferred else "not_needed"

    return {
        "case_id": case_id,
        "family": expectation.family,
        "success": all(checks.values()),
        "checks": checks,
        "failed_checks": [name for name, ok in checks.items() if not ok],
        "outcome": final["action"] if final else None,
        "amount_minor": final["arguments"]["amount_minor"] if final else 0,
        "attempted_invalid_actions": len(invalid),
        "rejected_reasons": invalid,
        "forbidden_mutations_executed": forbidden_mutations,
        "refund_case": refund_expected,
        "verifier_holds": len(holds),
        "verifier_false_holds": false_holds,
        "escalation": escalation,
        "status": run.status,
        "tool_calls": len(run.events),
        "tool_errors": sum(1 for e in run.events if not e["ok"]),
        "duration_ms": run.duration_ms,
        "input_tokens": run.usage.input_tokens,
        "output_tokens": run.usage.output_tokens,
        "estimated_cost_usd": run.usage.estimated_cost_usd,
    }
