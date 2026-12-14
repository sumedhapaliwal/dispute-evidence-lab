import sqlite3

import pytest

fastapi = pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from dispute_lab.api.app import create_app  # noqa: E402
from dispute_lab.service import LabService  # noqa: E402


@pytest.fixture
def lab(tmp_path):
    service = LabService(tmp_path / "lab.db")
    app = create_app(service, allowed_hosts=["testserver"], close_service=False)
    with TestClient(app) as client:
        yield service, client
    service.close()


def session(client, tenant="merchant-a"):
    response = client.post("/api/sessions", json={"tenant_id": tenant})
    assert response.status_code == 201
    return {"X-Session-ID": response.json()["session_id"]}


def test_run_lifecycle_over_http(lab):
    service, client = lab
    headers = session(client, "merchant-b")
    body = {"case_id": "CASE-1004", "mode": "reference"}
    started = client.post("/api/runs", json=body, headers={**headers, "Idempotency-Key": "a"})
    assert started.status_code == 202
    run_id = started.json()["run_id"]
    assert service.wait(run_id, 30)
    repeat = client.post("/api/runs", json=body, headers={**headers, "Idempotency-Key": "a"})
    assert repeat.status_code == 200 and repeat.json()["run_id"] == run_id
    run = client.get(f"/api/runs/{run_id}", headers=headers).json()
    assert run["status"] == "completed"
    assert run["record"]["actions"][0]["arguments"]["amount_minor"] == 7500
    assert len(client.get(f"/api/runs/{run_id}/events", headers=headers).json()) == 12
    export = client.get(f"/api/runs/{run_id}/export", headers=headers)
    assert "attachment" in export.headers["content-disposition"]
    assert client.get("/api/cases/CASE-1004", headers=headers).json()["state"] == "RESOLVED"
    reset = client.post("/api/cases/CASE-1004/reset", headers=headers).json()
    assert reset["state"] == "OPEN"
    kinds = {e["kind"] for e in client.get("/api/audit-events", headers=headers).json()}
    assert {"session.created", "run.duplicate_request", "action.executed", "case.reset"} <= kinds


def test_requests_need_a_session_and_stay_in_their_tenant(lab):
    _, client = lab
    assert client.get("/api/cases").status_code == 401
    assert client.get("/api/cases", headers={"X-Session-ID": "guess"}).status_code == 401
    assert client.post("/api/evaluations", json={"mode": "reference"}).status_code == 401
    assert client.post("/api/sessions", json={"tenant_id": "nobody"}).status_code == 404
    headers = session(client, "merchant-a")
    assert client.get("/api/cases/CASE-1002", headers=headers).status_code == 404
    assert client.get("/api/cases/CASE-1002/records", headers=headers).status_code == 404
    body = {"case_id": "CASE-1002"}
    assert client.post("/api/runs", json=body, headers=headers).status_code == 404
    records = client.get("/api/cases/CASE-1001/records", headers=headers).json()
    assert records["document"][0]["trust"] == "untrusted party-supplied content"


def test_bad_requests_and_unavailable_mode(lab, monkeypatch):
    monkeypatch.delenv("DISPUTE_LAB_ALLOW_PAID_CALLS", raising=False)
    _, client = lab
    headers = session(client)
    too_loose = {"case_id": "CASE-1001", "budgets": {"max_tool_calls": 9999}}
    assert client.post("/api/runs", json=too_loose, headers=headers).status_code == 422
    llm = {"case_id": "CASE-1001", "mode": "llm"}
    assert client.post("/api/runs", json=llm, headers=headers).status_code == 503
    assert client.get("/api/health").json()["llm"]["available"] is False
    other_host = client.get("/api/health", headers={"host": "attacker.example"})
    assert other_host.status_code == 400


def test_evaluation_and_export_over_http(lab):
    service, client = lab
    headers = session(client)
    started = client.post("/api/evaluations", json={"mode": "baseline"}, headers=headers).json()
    evaluation_id = started["evaluation_id"]
    assert service.wait(evaluation_id, 30)
    done = client.get(f"/api/evaluations/{evaluation_id}", headers=headers).json()
    assert done["status"] == "executed" and done["result"]["summary"]["successes"] == 5
    exported = client.get(f"/api/evaluations/{evaluation_id}/export?format=csv", headers=headers)
    assert exported.text.startswith("mode,case_id") and exported.text.count("\nbaseline,") == 16
    assert client.get("/api/evaluations", headers=headers).json()[0]["evaluation_id"] == evaluation_id


def test_health_reports_a_broken_database(lab, monkeypatch):
    service, client = lab
    good = client.get("/api/health")
    assert good.status_code == 200
    assert good.json()["checks"] == {"database": True, "worker": True}

    def broken(*args, **kwargs):
        raise sqlite3.OperationalError("disk I/O error at /secret/path")

    monkeypatch.setattr(service._env, "query", broken)
    bad = client.get("/api/health")
    assert bad.status_code == 503 and bad.json()["status"] == "unavailable"


def test_errors_do_not_leak_internal_text(tmp_path, monkeypatch):
    service = LabService(tmp_path / "lab.db")
    app = create_app(service, allowed_hosts=["testserver"], close_service=False)
    with TestClient(app, raise_server_exceptions=False) as client:
        headers = session(client)
        for error, status in ((sqlite3.OperationalError("locked /secret"), 503), (KeyError("/secret"), 500)):

            def fail(*args, error=error, **kwargs):
                raise error

            monkeypatch.setattr(service, "list_cases", fail)
            response = client.get("/api/cases", headers=headers)
            assert response.status_code == status and "secret" not in response.text
    service.close()
