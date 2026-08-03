import pytest

from dispute_lab.environment.store import CaseEnvironment
from dispute_lab.tools.registry import ToolSession


@pytest.fixture
def env():
    environment = CaseEnvironment()
    yield environment
    environment.close()


@pytest.fixture
def open_case(env):
    """Start a session on a case and read every record, as an investigator would."""

    def _open(case_id: str, *, read: bool = True) -> ToolSession:
        session = ToolSession(env, case_id, actor="test")
        if read:
            case = session.call("get_case", {"case_id": case_id})["result"]
            order = session.call("get_order", {"order_id": case["order_id"]})["result"]
            for transaction_id in order["transaction_ids"]:
                session.call("get_payment", {"transaction_id": transaction_id})
                session.call("list_refunds", {"transaction_id": transaction_id})
            shipments = session.call("list_shipments", {"order_id": case["order_id"]})
            if not shipments["ok"]:
                shipments = session.call("list_shipments", {"order_id": case["order_id"]})
            for shipment in shipments["result"]["shipments"]:
                session.call("get_tracking_events", {"shipment_id": shipment["shipment_id"]})
            session.call("search_evidence", {"case_id": case_id, "query": "delivery refund message"})
        return session

    return _open
