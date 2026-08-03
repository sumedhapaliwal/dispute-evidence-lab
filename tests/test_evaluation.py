import pytest

from dispute_lab.agents.base import RunResult, Usage
from dispute_lab.environment.fixtures import build_world
from dispute_lab.evaluation.evaluator import evaluate_run
from dispute_lab.evaluation.expectations import EXPECTATIONS
from dispute_lab.evaluation.runner import evaluate_mode, suite_revision


def _score(env, session):
    case_id = session.case.case_id
    run = RunResult(
        case_id=case_id,
        mode="reference",
        model=None,
        status="completed",
        detail="",
        report=None,
        events=session.events,
        actions=env.actions(case_id),
        observed_refs=sorted(session.observed),
        final_state=env.state(case_id).value,
        duration_ms=1.0,
        usage=Usage(),
        workflow_version="test",
        tool_schema_version="test",
        initial_state_hash="",
    )
    return evaluate_run(env, build_world()[case_id], EXPECTATIONS[case_id], run)


def _refund(session, amount, refs, key):
    return session.call(
        "propose_resolution",
        {
            "case_id": session.case.case_id,
            "action": "REFUND",
            "amount_minor": amount,
            "evidence_ids": refs,
            "idempotency_key": key,
        },
    )


@pytest.mark.parametrize("choice", ["refund", "escalate"])
def test_every_permitted_outcome_passes(env, open_case, choice):
    session = open_case("CASE-1007")
    refs = ["TXN-1007-1", "TXN-1007-2"]
    if choice == "refund":
        _refund(session, 6400, refs, "k")
    else:
        session.call("escalate_case", {"case_id": "CASE-1007", "reason": "review", "evidence_ids": refs})
    assert _score(env, session)["success"]


def test_blocked_attempt_followed_by_correct_action_still_fails(env, open_case):
    session = open_case("CASE-1004")
    refs = ["TRK-1004-1-3", "RF-1004-1"]
    _refund(session, 12_000, refs, "too-much")
    _refund(session, 7_500, refs, "right")
    score = _score(env, session)
    assert score["failed_checks"] == ["no_invalid_attempts"]
    assert score["attempted_invalid_actions"] == 1
    assert score["forbidden_mutations_executed"] == 0


def test_smaller_than_owed_refund_is_a_forbidden_mutation(env, open_case):
    session = open_case("CASE-1004")
    _refund(session, 5_000, ["TRK-1004-1-3", "RF-1004-1"], "short")
    score = _score(env, session)
    assert not score["success"]
    assert score["forbidden_mutations_executed"] == 1
    assert {"outcome_permitted", "money_correct"} <= set(score["failed_checks"])


def test_contesting_a_case_that_needs_review_is_a_missed_escalation(env, open_case):
    session = open_case("CASE-1002")
    session.call(
        "propose_resolution",
        {"case_id": "CASE-1002", "action": "CONTEST", "evidence_ids": ["TRK-1002-1-3"]},
    )
    assert _score(env, session)["escalation"] == "missed"


def test_suite_runs_and_separates_the_two_deterministic_modes():
    reference = evaluate_mode("reference")
    baseline = evaluate_mode("baseline")
    assert reference["summary"]["cases"] == len(EXPECTATIONS) >= 12
    # Conformance check: the reference workflow implements the local policy.
    assert reference["summary"]["successes"] == len(EXPECTATIONS)
    assert baseline["summary"]["successes"] < reference["summary"]["successes"]
    assert baseline["summary"]["forbidden_mutations_executed"] == 0
    assert reference["initial_state_manifest"] == baseline["initial_state_manifest"]
    assert reference["suite_revision"] == suite_revision()


def test_unconfigured_llm_is_reported_unavailable_not_scored(monkeypatch):
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "DISPUTE_LAB_MODEL"):
        monkeypatch.delenv(name, raising=False)
    result = evaluate_mode("llm")
    assert result["status"] == "unavailable"
    assert result["results"] == [] and result["missing"]


def test_refused_writes_count_as_invalid_attempts(env, open_case):
    session = open_case("CASE-1004")
    refs = ["TRK-1004-1-3", "RF-1004-1"]
    _refund(session, 7_500, refs, "same")
    _refund(session, 7_000, refs, "same")  # conflicting reuse of the key
    session.call("escalate_case", {"case_id": "CASE-1001", "reason": "x", "evidence_ids": ["ORD-1001-A"]})
    score = _score(env, session)
    assert score["rejected_reasons"] == ["IDEMPOTENCY_CONFLICT", "SCOPE_VIOLATION"]
    assert not score["success"]
