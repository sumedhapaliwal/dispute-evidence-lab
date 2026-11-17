import sqlite3
import threading
import time

import pytest

from dispute_lab.agents.base import Budgets
from dispute_lab.agents.providers import ModelTurn, ToolCall
from dispute_lab.environment import migrations
from dispute_lab.environment.store import CaseEnvironment
from dispute_lab.service import Conflict, Invalid, LabService, NotFound

WAIT = 30


class BlockingProvider:
    """A stand-in model whose first reply is held until the test releases it."""

    name = model = "blocking-mock"

    def __init__(self):
        self.entered = threading.Event()
        self.release = threading.Event()

    def complete(self, system, messages, tools, max_tokens, timeout):
        self.entered.set()
        assert self.release.wait(WAIT)
        call = ToolCall("t1", "get_case", {"case_id": "CASE-1001"})
        return ModelTurn("tool_use", ["blocks"], [call], input_tokens=1, output_tokens=1)


@pytest.fixture
def lab(tmp_path):
    service = LabService(tmp_path / "lab.db")
    yield service
    service.close()


@pytest.fixture
def blocked(tmp_path):
    provider = BlockingProvider()
    service = LabService(tmp_path / "lab.db", provider_factory=lambda: provider)
    yield service, provider
    provider.release.set()
    service.close()


def finish(service, run):
    assert service.wait(run["run_id"], WAIT)
    return service.get_run(run["run_id"])


def test_run_history_and_tool_events_survive_a_restart(tmp_path):
    first = LabService(tmp_path / "lab.db")
    run = finish(first, first.start_run("CASE-1004"))
    first.close()
    second = LabService(tmp_path / "lab.db")
    stored = second.get_run(run["run_id"])
    assert stored["status"] == "completed" and stored["final_state"] == "RESOLVED"
    assert second.run_events(run["run_id"]) == stored["record"]["events"]
    assert second.case_summary("CASE-1004")["state"] == "RESOLVED"
    second.close()


def test_reset_restores_the_case_but_keeps_history(lab):
    run = finish(lab, lab.start_run("CASE-1004"))
    assert lab.reset_case("CASE-1004")["state"] == "OPEN"
    assert lab.latest_run("CASE-1004") is None
    assert lab.get_run(run["run_id"])["status"] == "completed"
    kinds = [e["kind"] for e in reversed(lab.audit_events(case_id="CASE-1004"))]
    assert kinds == ["run.requested", "run.started", "action.executed", "run.finished", "case.reset"]


def test_each_run_starts_from_the_same_initial_state(lab):
    first = finish(lab, lab.start_run("CASE-1012"))
    second = finish(lab, lab.start_run("CASE-1012", "baseline"))
    assert first["initial_state_hash"] == second["initial_state_hash"]
    assert first["budgets"] == second["budgets"]


def test_audit_log_cannot_be_rewritten(lab):
    finish(lab, lab.start_run("CASE-1001"))
    raw = sqlite3.connect(lab.path)
    for statement in ("DELETE FROM audit_events", "UPDATE audit_events SET actor='x'"):
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            raw.execute(statement)
    raw.close()


def test_repeated_request_key_returns_the_first_run(lab):
    first = lab.start_run("CASE-1001", idempotency_key="req-1")
    finish(lab, first)
    again = lab.start_run("CASE-1001", idempotency_key="req-1")
    assert again["duplicate"] and again["run_id"] == first["run_id"]
    assert len(lab.list_runs()) == 1
    with pytest.raises(Conflict):
        lab.start_run("CASE-1001", "baseline", idempotency_key="req-1")
    with pytest.raises(Conflict):
        lab.start_run("CASE-1001", budgets=Budgets(max_tool_calls=3), idempotency_key="req-1")


def test_tenant_scope_hides_other_tenants(lab):
    run = finish(lab, lab.start_run("CASE-1001", tenant_id="merchant-a"))
    for call in (
        lambda: lab.case_summary("CASE-1001", "merchant-b"),
        lambda: lab.start_run("CASE-1001", tenant_id="merchant-b"),
        lambda: lab.reset_case("CASE-1001", "merchant-b"),
        lambda: lab.get_run(run["run_id"], "merchant-b"),
        lambda: lab.cancel_run(run["run_id"], "merchant-b"),
    ):
        with pytest.raises(NotFound):
            call()
    assert lab.list_runs("merchant-b") == [] and lab.audit_events("merchant-b") == []
    assert {c["tenant_id"] for c in lab.list_cases("merchant-b")} == {"merchant-b"}


def test_one_active_run_per_case_and_no_reset_underneath_it(blocked):
    service, provider = blocked
    run = service.start_run("CASE-1001", "llm")
    assert provider.entered.wait(WAIT)
    with pytest.raises(Conflict):
        service.start_run("CASE-1001")
    with pytest.raises(Conflict):
        service.reset_case("CASE-1001")
    other = finish(service, service.start_run("CASE-1002"))  # other cases are unaffected
    assert other["status"] == "completed"
    provider.release.set()
    finish(service, run)


def test_cancel_stops_a_run_before_its_next_tool_call(blocked):
    service, provider = blocked
    run = service.start_run("CASE-1001", "llm")
    assert provider.entered.wait(WAIT)
    assert service.cancel_run(run["run_id"])["cancel_requested"]
    provider.release.set()
    done = finish(service, run)
    assert done["status"] == "cancelled"
    assert done["record"]["events"] == [] and done["record"]["actions"] == []
    assert service.cancel_run(run["run_id"])["status"] == "cancelled"  # repeat is harmless


def test_wall_clock_budget_is_recorded_as_timeout(lab):
    done = finish(lab, lab.start_run("CASE-1001", budgets=Budgets(max_seconds=-1)))
    assert done["status"] == "timeout"


def test_abandoned_run_is_marked_interrupted_and_frees_the_case(tmp_path):
    service = LabService(tmp_path / "lab.db", stale_after_seconds=5)
    with service.environment() as env, env.transaction() as db:
        db.execute(
            "INSERT INTO runs (run_id, tenant_id, case_id, mode, status, created_at, heartbeat_at, "
            "request_hash, budgets) VALUES ('run-dead', 'merchant-a', 'CASE-1001', 'reference', "
            "'running', '2026-01-01', ?, 'h', '{}')",
            (time.time() - 60,),
        )
    done = finish(service, service.start_run("CASE-1001"))
    assert done["status"] == "completed"
    assert service.get_run("run-dead")["status"] == "interrupted"
    assert "run.interrupted" in [e["kind"] for e in service.audit_events()]
    service.close()


def test_unexpected_failure_is_recorded_not_left_running(tmp_path):
    def broken():
        raise KeyError("boom")

    service = LabService(tmp_path / "lab.db", provider_factory=broken)
    done = finish(service, service.start_run("CASE-1001", "llm"))
    assert (done["status"], done["detail"]) == ("error", "KeyError")
    service.close()


def test_background_evaluation_is_stored(lab):
    started = lab.start_evaluation("reference", idempotency_key="e-1")
    assert lab.wait(started["evaluation_id"], WAIT)
    done = lab.get_evaluation(started["evaluation_id"])
    assert done["status"] == "executed"
    assert done["cases_done"] == done["cases_total"] == done["result"]["summary"]["cases"]
    assert lab.start_evaluation("reference", idempotency_key="e-1")["duplicate"]


def test_database_from_release_0_1_0_upgrades_in_place(tmp_path):
    path = tmp_path / "old.db"
    raw = sqlite3.connect(path, isolation_level=None)
    for statement in migrations.MIGRATIONS[0][1]:
        raw.execute(statement)
    raw.execute("INSERT INTO case_state VALUES ('CASE-1001', 'RESOLVED')")
    assert migrations.schema_version(raw) == 0
    raw.close()
    env = CaseEnvironment(path)
    assert env.state("CASE-1001") == "RESOLVED"  # existing rows are kept
    assert env.query("PRAGMA user_version")[0]["user_version"] == migrations.LATEST
    env.close()


def test_newer_database_and_other_seed_are_refused(tmp_path):
    path = tmp_path / "lab.db"
    CaseEnvironment(path).close()
    with pytest.raises(migrations.SchemaError, match="not generator"):
        CaseEnvironment(path, seed=8)
    raw = sqlite3.connect(path, isolation_level=None)
    raw.execute("PRAGMA user_version = 99")
    raw.close()
    with pytest.raises(migrations.SchemaError, match="newer version"):
        CaseEnvironment(path)


def test_another_process_on_the_same_database_can_cancel(blocked):
    owner, provider = blocked
    run = owner.start_run("CASE-1001", "llm")
    assert provider.entered.wait(WAIT)
    other = LabService(owner.path)  # stands in for a second process
    with pytest.raises(Conflict):
        other.start_run("CASE-1001")
    other.cancel_run(run["run_id"])
    other.close()
    provider.release.set()
    assert finish(owner, run)["status"] == "cancelled"


def test_evaluation_can_use_a_generated_suite_and_the_verifier(lab):
    started = lab.start_evaluation("baseline", suite="gen-val", verify=True, retriever="bm25+links")
    assert lab.wait(started["evaluation_id"], WAIT)
    result = lab.get_evaluation(started["evaluation_id"])["result"]
    assert (result["suite"], result["verifier"], result["retrieval"]) == ("gen-val", True, "bm25+links")
    assert result["summary"]["cases"] == 45 and result["summary"]["verifier_holds"] > 0
    with pytest.raises(Invalid):
        lab.start_evaluation("reference", retriever="dense")
    with pytest.raises(Invalid):
        lab.start_evaluation("reference", suite="nope")
