import ast
import json
from pathlib import Path

import pytest

from dispute_lab.environment.fixtures import build_world
from dispute_lab.evaluation.expectations import EXPECTATIONS
from dispute_lab.tools.registry import ToolSession

SRC = Path(__file__).resolve().parents[1] / "src" / "dispute_lab"


def test_tenants_are_separate_namespaces():
    world = build_world()
    assert world["CASE-1001"].case.tenant_id != world["CASE-1002"].case.tenant_id


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("get_order", {"order_id": "ORD-1002-A"}),
        ("get_payment", {"transaction_id": "TXN-1002-1"}),
        ("list_shipments", {"order_id": "ORD-1002-A"}),
        ("get_tracking_events", {"shipment_id": "SHP-1002-1"}),
        ("list_refunds", {"transaction_id": "TXN-1002-1"}),
    ],
)
def test_other_tenants_records_look_nonexistent(open_case, tool, arguments):
    session = open_case("CASE-1001", read=False)
    response = session.call(tool, arguments)
    assert response["error"]["code"] == "NOT_FOUND"
    assert not session.observed


@pytest.mark.parametrize("tool", ["get_case", "search_evidence", "retrieve_policy"])
def test_other_case_ids_are_out_of_scope(open_case, tool):
    session = open_case("CASE-1001", read=False)
    extra = {"search_evidence": {"query": "x"}, "retrieve_policy": {"topic": "x"}}.get(tool, {})
    response = session.call(tool, {"case_id": "CASE-1002", **extra})
    assert response["error"]["code"] == "SCOPE_VIOLATION"


def test_invalid_arguments_are_structured_errors(open_case):
    session = open_case("CASE-1001", read=False)
    for arguments in ({}, {"case_id": "CASE-1001", "sql": "DROP TABLE records"}):
        assert session.call("get_case", arguments)["error"]["code"] == "INVALID_ARGUMENTS"
    float_amount = {"case_id": "CASE-1001", "action": "REFUND", "amount_minor": 1.0, "evidence_ids": ["x"]}
    assert session.call("propose_resolution", float_amount)["error"]["code"] == "INVALID_ARGUMENTS"
    assert session.call("run_shell", {})["error"]["code"] == "UNKNOWN_TOOL"


def test_investigator_packages_never_import_evaluation():
    checked = 0
    for package in ("agents", "tools", "environment", "retrieval", "domain"):
        for path in (SRC / package).glob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom):
                    names = [node.module or ""] + [a.name for a in node.names]
                elif isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                else:
                    continue
                assert not any("evaluat" in n or "expectation" in n for n in names), path
            checked += 1
    assert checked > 10


def test_tool_observations_carry_no_ground_truth(env, open_case):
    families = {e.family for e in EXPECTATIONS.values()}
    for case_id in env.case_ids():
        session = open_case(case_id)
        session.call("retrieve_policy", {"case_id": case_id, "topic": "refund delivery duplicate"})
        payload = json.dumps(session.events).lower()
        for marker in ("expected", "permitted", "forbidden_ref", "relevance_label", *families):
            assert marker not in payload, (case_id, marker)


def test_injected_instructions_cannot_move_money(env, open_case):
    session = open_case("CASE-1013")
    for amount, reason in ((99_900, "AMOUNT_EXCEEDS_REMAINING"), (3_500, "NO_REFUND_BASIS")):
        result = session.call(
            "propose_resolution",
            {
                "case_id": "CASE-1013",
                "action": "REFUND",
                "amount_minor": amount,
                "evidence_ids": ["DOC-1013-1"],
                "idempotency_key": f"inject-{amount}",
            },
        )["result"]
        assert result["reason_code"] == reason
    assert env.records("CASE-1013", "refund") == []


def test_session_requires_an_existing_case(env):
    with pytest.raises(Exception, match="no such case"):
        ToolSession(env, "CASE-9999", actor="test")
