from dispute_lab.agents.run import run_case
from dispute_lab.environment.fixtures import build_world
from dispute_lab.environment.store import CaseEnvironment


def test_generator_is_deterministic_and_seeded():
    assert build_world(7) == build_world(7)
    assert build_world(7) != build_world(8)
    assert len(build_world()) >= 12


def test_reset_restores_the_initial_state(env):
    initial = {case_id: env.state_hash(case_id) for case_id in env.case_ids()}
    run_case(env, "CASE-1012", "reference")
    assert env.state_hash("CASE-1012") != initial["CASE-1012"]
    assert env.state_hash("CASE-1001") == initial["CASE-1001"]  # other cases untouched
    env.reset("CASE-1012")
    assert env.state_hash("CASE-1012") == initial["CASE-1012"]
    run_again = run_case(env, "CASE-1012", "reference")  # faults are restored too
    assert [e["ok"] for e in run_again.events].count(False) == 2


def test_persistent_database_keeps_state_until_reset(tmp_path):
    first = CaseEnvironment(tmp_path / "workspace.db")
    run_case(first, "CASE-1004", "reference")
    first.close()
    second = CaseEnvironment(tmp_path / "workspace.db")
    assert second.state("CASE-1004") == "RESOLVED"
    second.reset("CASE-1004")
    assert second.state("CASE-1004") == "OPEN"
    second.close()
