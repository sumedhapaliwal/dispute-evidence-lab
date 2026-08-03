"""Drive the workbench script in Streamlit's test harness (no server or browser)."""

from pathlib import Path

from streamlit.testing.v1 import AppTest

APP = str(Path(__file__).resolve().parents[1] / "app" / "streamlit_app.py")


def _app():
    app = AppTest.from_file(APP, default_timeout=60)
    app.run()
    return app


def _button(app, label):
    return next(b for b in app.button if b.label == label)


def test_starts_and_runs_a_case_end_to_end():
    app = _app()
    assert not app.exception
    app.selectbox(key="case").set_value("CASE-1004").run()
    _button(app, "Run investigation").click().run()
    assert not app.exception
    env = app.session_state["env"]
    assert env.state("CASE-1004") == "RESOLVED"
    assert app.session_state["runs"]["CASE-1004"]["actions"][-1]["arguments"]["amount_minor"] == 7500
    assert any("USD 75.00" in str(m.value) for m in app.metric) is False  # amount now refunded
    _button(app, "Reset case").click().run()
    assert env.state("CASE-1004") == "OPEN"
    assert any("USD 75.00" in str(m.value) for m in app.metric)


def test_unavailable_llm_mode_cannot_be_run(monkeypatch):
    monkeypatch.delenv("DISPUTE_LAB_ALLOW_PAID_CALLS", raising=False)
    app = _app()
    app.radio(key="mode").set_value("llm").run()
    assert _button(app, "Run investigation").disabled


def test_evaluation_lab_runs_the_suite():
    app = _app()
    next(r for r in app.radio if r.label == "Results to show").set_value("Run now").run()
    _button(app, "Run suite").click().run()
    assert not app.exception
    assert [e["mode"] for e in app.session_state["evaluations"]] == ["reference", "baseline"]
