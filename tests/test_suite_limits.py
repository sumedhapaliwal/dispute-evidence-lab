"""Suite caps and cancellation, exercised with a scripted stand-in model."""

import pytest

from dispute_lab.agents.providers import ModelTurn
from dispute_lab.evaluation.runner import evaluate_mode

PRICES = {"DISPUTE_LAB_PRICE_INPUT_PER_MTOK": "1", "DISPUTE_LAB_PRICE_OUTPUT_PER_MTOK": "1"}


class CountingProvider:
    name = model = "counting-mock"

    def __init__(self):
        self.calls = 0

    def complete(self, system, messages, tools, max_tokens, timeout):
        self.calls += 1
        return ModelTurn("end_turn", [], input_tokens=500_000, output_tokens=500_000)


def test_suite_cost_cap_stops_new_model_calls(monkeypatch):
    for name, value in PRICES.items():
        monkeypatch.setenv(name, value)  # each call costs exactly USD 1.00
    provider = CountingProvider()
    result = evaluate_mode("llm", provider=provider, max_suite_cost_usd=2.5)
    assert provider.calls == 3  # may pass the cap by the one call already allowed
    summary = result["summary"]
    assert summary["cases_not_run"] == summary["cases"] - 3
    assert summary["run_statuses"]["not_run_suite_budget"] == summary["cases"] - 3
    assert summary["successes"] == 0


def test_suite_token_cap(monkeypatch):
    provider = CountingProvider()
    result = evaluate_mode("llm", provider=provider, max_suite_tokens=2_000_000)
    assert provider.calls == 2
    assert result["summary"]["cases_not_run"] == result["summary"]["cases"] - 2


def test_cost_cap_without_prices_is_blocked(monkeypatch):
    for name in PRICES:
        monkeypatch.delenv(name, raising=False)
    provider = CountingProvider()
    result = evaluate_mode("llm", provider=provider, max_suite_cost_usd=1)
    assert result["status"] == "blocked" and provider.calls == 0


def test_live_model_suite_requires_a_cost_cap(monkeypatch):
    for name, value in {
        **PRICES,
        "ANTHROPIC_API_KEY": "placeholder",
        "DISPUTE_LAB_MODEL": "placeholder-model",
        "DISPUTE_LAB_ALLOW_PAID_CALLS": "1",
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr("dispute_lab.agents.providers.importlib.util.find_spec", lambda name: object())
    result = evaluate_mode("llm")
    assert result["status"] == "blocked"
    assert "cost cap" in result["missing"][0]


@pytest.mark.parametrize("cap", [0, -1])
def test_non_positive_caps_are_blocked(cap):
    assert evaluate_mode("reference", max_suite_tokens=cap)["status"] == "blocked"


def test_cancelling_a_suite_keeps_every_case_in_the_count():
    done = []
    result = evaluate_mode(
        "reference", on_progress=lambda n, total: done.append(n), should_cancel=lambda: len(done) >= 4
    )
    assert result["status"] == "cancelled"
    assert result["summary"]["successes"] == 4
    assert result["summary"]["cases_not_run"] == result["summary"]["cases"] - 4
