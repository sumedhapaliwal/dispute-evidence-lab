import pytest

from dispute_lab.agents.run import run_case
from dispute_lab.agents.verifier import verify
from dispute_lab.domain.models import ActionType
from dispute_lab.environment.fixtures import build_world
from dispute_lab.environment.store import CaseEnvironment
from dispute_lab.evaluation.experiments import bootstrap_interval, run_experiments
from dispute_lab.evaluation.runner import evaluate_mode
from dispute_lab.retrieval.factory import ModelUnavailable, build_retriever
from dispute_lab.retrieval.links import CaseRecords


def records(case_id):
    return CaseRecords.from_bundle(build_world()[case_id])


@pytest.mark.parametrize(
    ("case_id", "action", "amount", "word"),
    [
        ("CASE-1002", ActionType.CONTEST, 0, "address"),
        ("CASE-1009", ActionType.CONTEST, 0, "signature"),
        ("CASE-1015", ActionType.CONTEST, 0, "quality"),
        ("CASE-1007", ActionType.CONTEST, 0, "authorization"),
        ("CASE-1004", ActionType.REFUND, 12_000, "remaining"),
        ("CASE-1005", ActionType.REFUND, 7_000, "pending"),
    ],
)
def test_verifier_objects_to_wrong_proposals(case_id, action, amount, word):
    assert any(word in objection for objection in verify(records(case_id), action, amount, []))


@pytest.mark.parametrize(
    ("case_id", "action", "amount"),
    [
        ("CASE-1001", ActionType.CONTEST, 0),
        ("CASE-1010", ActionType.CONTEST, 0),
        ("CASE-1004", ActionType.REFUND, 7_500),
        ("CASE-1007", ActionType.REFUND, 6_400),
        ("CASE-1014", ActionType.SUBMIT_REFUND_PROOF, 0),
    ],
)
def test_verifier_lets_correct_proposals_through(case_id, action, amount):
    assert verify(records(case_id), action, amount, []) == []


def test_a_held_proposal_executes_nothing_and_is_escalated():
    env = CaseEnvironment()
    run = run_case(env, "CASE-1002", "baseline", verify_proposals=True)
    assert [a["action"] for a in run.actions] == ["ESCALATE"]
    held = [e for e in run.events if e["ok"] and e["result"].get("reason_code") == "VERIFIER_HOLD"]
    assert len(held) == 1 and run.final_state == "ESCALATED"
    env.close()


def test_verifier_changes_nothing_for_a_conforming_investigator():
    plain = evaluate_mode("reference")
    checked = evaluate_mode("reference", verify_proposals=True)
    assert checked["summary"]["verifier_holds"] == 0
    assert checked["summary"]["successes"] == plain["summary"]["successes"]
    improved = evaluate_mode("baseline", verify_proposals=True)["summary"]
    assert improved["successes"] > evaluate_mode("baseline")["summary"]["successes"]
    assert improved["verifier_false_holds"] == 0


def test_experiments_keep_useful_work_beside_violation_counts():
    report = run_experiments("gen-val")
    rows = {(r["perturbation"], r["variant"]): r for r in report["rows"]}
    floor = rows[("none", "escalate-all")]
    assert floor["forbidden_mutations"] == floor["invalid_attempts"] == 0
    assert floor["actionable_cases_passing_every_trial"] == 0  # refusing everything is not success
    faults = rows[("random_read_faults", "reference")]
    assert faults["trials_per_case"] == 5
    assert faults["cases_passing_every_trial"] < faults["cases_passing_any_trial"]
    low, high = faults["success_rate_interval_95"]
    assert low <= faults["success_rate"] <= high
    assert all(r["forbidden_mutations"] == 0 for r in report["rows"])
    stale = rows[("stale_tracking", "baseline")]
    assert stale["cases"] < floor["cases"] and stale["success_rate"] < 0.5


def test_bootstrap_interval_is_reproducible():
    values = [0.0, 1.0, 1.0, 0.4]
    assert bootstrap_interval(values) == bootstrap_interval(values)
    assert bootstrap_interval([1.0] * 5) == (1.0, 1.0)


def test_unknown_or_untrained_retrievers_are_refused(tmp_path):
    with pytest.raises(ValueError):
        build_retriever("oracle")
    with pytest.raises(ModelUnavailable):
        build_retriever("rerank-finetuned", trained_model=tmp_path / "missing")
