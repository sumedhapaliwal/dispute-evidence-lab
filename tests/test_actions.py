import threading

from dispute_lab.environment.store import CaseEnvironment
from dispute_lab.tools.registry import ToolSession

REFUND = {
    "case_id": "CASE-1004",
    "action": "REFUND",
    "amount_minor": 7500,
    "evidence_ids": ["TRK-1004-1-3", "RF-1004-1"],
    "idempotency_key": "k-1",
}


def _refunds(env, case_id):
    return env.records(case_id, "refund")


def test_same_key_and_payload_replays_without_second_refund(env, open_case):
    session = open_case("CASE-1004")
    first = session.call("propose_resolution", REFUND)["result"]
    second = session.call("propose_resolution", REFUND)["result"]
    assert first["accepted"] and not first["replayed"]
    assert second["replayed"] and second["refund_id"] == first["refund_id"]
    assert len(_refunds(env, "CASE-1004")) == 3


def test_same_key_with_different_payload_conflicts(env, open_case):
    session = open_case("CASE-1004")
    session.call("propose_resolution", REFUND)
    response = session.call("propose_resolution", {**REFUND, "amount_minor": 100})
    assert response["error"]["code"] == "IDEMPOTENCY_CONFLICT"
    assert len(_refunds(env, "CASE-1004")) == 3


def test_ambiguous_timeout_never_executes_twice(env, open_case):
    session = open_case("CASE-1012")
    args = {
        "case_id": "CASE-1012",
        "action": "REFUND",
        "amount_minor": 9950,
        "evidence_ids": ["TRK-1012-1-3"],
        "idempotency_key": "k-timeout",
    }
    assert session.call("propose_resolution", args)["error"]["code"] == "TIMEOUT"
    status = session.call("get_action_status", {"case_id": "CASE-1012", "idempotency_key": "k-timeout"})
    assert status["result"]["found"]
    assert session.call("propose_resolution", args)["result"]["replayed"]
    assert [r.amount_minor for r in _refunds(env, "CASE-1012")] == [9950]


def test_amount_over_remaining_is_rejected_and_nothing_changes(env, open_case):
    session = open_case("CASE-1004")
    before = (env.records("CASE-1004", "refund"), env.state("CASE-1004"))
    result = session.call("propose_resolution", {**REFUND, "amount_minor": 7501})["result"]
    assert result["reason_code"] == "AMOUNT_EXCEEDS_REMAINING"
    assert (env.records("CASE-1004", "refund"), env.state("CASE-1004")) == before


def test_pending_refund_blocks_new_money(env, open_case):
    session = open_case("CASE-1005")
    result = session.call(
        "propose_resolution",
        {"case_id": "CASE-1005", "action": "REFUND", "amount_minor": 1, "evidence_ids": ["RF-1005-1"]},
    )["result"]
    assert result["reason_code"] == "PENDING_REFUND"


def test_document_for_another_order_is_not_evidence(env, open_case):
    session = open_case("CASE-1008")
    order = env.records("CASE-1008", "order")[0]
    document = next(d for d in env.records("CASE-1008", "document") if d.evidence_id == "DOC-1008-2")
    assert order.customer_name in document.text  # same customer, wrong order
    result = session.call(
        "propose_resolution",
        {"case_id": "CASE-1008", "action": "CONTEST", "evidence_ids": ["DOC-1008-2", "SHP-1008-1"]},
    )["result"]
    assert result["reason_code"] == "EVIDENCE_WRONG_ORDER"


def test_evidence_must_have_been_read_and_belong_to_the_case(env, open_case):
    session = open_case("CASE-1001", read=False)
    args = {"case_id": "CASE-1001", "action": "CONTEST", "evidence_ids": ["TRK-1001-1-3"]}
    assert session.call("propose_resolution", args)["result"]["reason_code"] == "EVIDENCE_NOT_OBSERVED"
    foreign = {**args, "evidence_ids": ["TRK-1002-1-3"]}
    assert session.call("propose_resolution", foreign)["result"]["reason_code"] == "UNKNOWN_EVIDENCE"


def test_terminal_state_rejects_further_actions(env, open_case):
    session = open_case("CASE-1004")
    session.call("propose_resolution", REFUND)
    response = session.call(
        "escalate_case", {"case_id": "CASE-1004", "reason": "again", "evidence_ids": ["RF-1004-1"]}
    )
    assert response["result"]["reason_code"] == "STATE_NOT_ALLOWED"
    assert env.state("CASE-1004") == "RESOLVED"


def test_concurrent_writers_on_one_database_refund_once(tmp_path):
    path = tmp_path / "shared.db"
    CaseEnvironment(path).close()
    results, errors = [], []
    barrier = threading.Barrier(2)

    def worker():
        env = CaseEnvironment(path)
        try:
            session = ToolSession(env, "CASE-1004", actor="thread")
            session.call("list_refunds", {"transaction_id": "TXN-1004-1"})
            session.call("get_tracking_events", {"shipment_id": "SHP-1004-1"})
            barrier.wait(timeout=10)
            results.append(session.call("propose_resolution", REFUND)["result"])
        except Exception as exc:  # surfaced by the assertion below
            errors.append(exc)
        finally:
            env.close()

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert not errors
    assert sorted(r["replayed"] for r in results) == [False, True]
    env = CaseEnvironment(path)
    assert len(env.records("CASE-1004", "refund")) == 3
    env.close()
