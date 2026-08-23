"""Drive the workbench script in Streamlit's test harness (no server or browser)."""

import time
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from dispute_lab.environment.store import CaseEnvironment

APP = str(Path(__file__).resolve().parents[1] / "app" / "streamlit_app.py")


@pytest.fixture
def database(tmp_path, monkeypatch):
    path = tmp_path / "ui.db"
    monkeypatch.setenv("DISPUTE_LAB_DB", str(path))
    return path


def _app():
    app = AppTest.from_file(APP, default_timeout=60)
    app.run()
    return app


def _button(app, label):
    return next(b for b in app.button if b.label == label)


def _query(database, sql):
    env = CaseEnvironment(database)
    try:
        return env.query(sql)
    finally:
        env.close()


def test_starts_runs_and_resets_a_case(database):
    app = _app()
    assert not app.exception
    app.selectbox(key="case").set_value("CASE-1004").run()
    _button(app, "Run investigation").click().run()
    assert not app.exception
    assert _query(database, "SELECT state FROM case_state WHERE case_id='CASE-1004'") == [
        {"state": "RESOLVED"}
    ]
    assert _query(database, "SELECT status FROM runs") == [{"status": "completed"}]
    assert not any("USD 75.00" in str(m.value) for m in app.metric)  # already refunded
    _button(app, "Reset case").click().run()
    assert any("USD 75.00" in str(m.value) for m in app.metric)
    assert len(_query(database, "SELECT run_id FROM runs")) == 1  # history is kept


def test_history_survives_a_new_browser_session(database):
    first = _app()
    _button(first, "Run investigation").click().run()
    second = _app()
    assert any("last run: Reference workflow, completed" in t.value for t in second.text)


def test_an_active_run_can_be_cancelled(database):
    env = CaseEnvironment(database)
    with env.transaction() as db:
        db.execute(
            "INSERT INTO runs (run_id, tenant_id, case_id, mode, status, created_at, heartbeat_at, "
            "request_hash, budgets) VALUES ('run-live', 'merchant-a', 'CASE-1001', 'reference', "
            "'running', '2026-01-01', ?, 'h', '{}')",
            (time.time() + 3600,),  # another, live process
        )
    env.close()
    app = _app()
    assert _button(app, "Run investigation").disabled and _button(app, "Reset case").disabled
    _button(app, "Cancel run").click().run()
    assert not app.exception
    assert _query(database, "SELECT cancel_requested FROM runs") == [{"cancel_requested": 1}]


def test_unavailable_llm_mode_cannot_be_run(database, monkeypatch):
    monkeypatch.delenv("DISPUTE_LAB_ALLOW_PAID_CALLS", raising=False)
    app = _app()
    app.radio(key="mode").set_value("llm").run()
    assert _button(app, "Run investigation").disabled


def test_evaluation_lab_runs_the_suite(database):
    app = _app()
    next(r for r in app.radio if r.label == "Results to show").set_value("Run now").run()
    _button(app, "Run suite").click().run()
    assert not app.exception
    rows = _query(database, "SELECT mode, status FROM evaluations ORDER BY mode")
    assert rows == [
        {"mode": "baseline", "status": "executed"},
        {"mode": "reference", "status": "executed"},
    ]
