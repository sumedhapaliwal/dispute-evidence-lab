"""Controller and adapter tests with scripted stand-ins. No model is called.

Passing these says nothing about how a live model performs on the cases.
"""

from types import SimpleNamespace

import pytest

from dispute_lab.agents.base import Budgets
from dispute_lab.agents.providers import (
    AnthropicProvider,
    ModelTurn,
    ProviderError,
    ToolCall,
    estimate_cost,
    llm_status,
)
from dispute_lab.agents.run import ModeUnavailable, run_case


class ScriptedProvider:
    name = "scripted-mock"
    model = "scripted-mock"

    def __init__(self, *turns):
        self.turns = list(turns)
        self.seen = []

    def complete(self, system, messages, tools, max_tokens, timeout):
        self.seen.append([dict(m) for m in messages])
        turn = self.turns.pop(0) if self.turns else ModelTurn("end_turn", [])
        if isinstance(turn, Exception):
            raise turn
        return turn


def use(*calls, tokens=10):
    tool_calls = [ToolCall(f"id-{i}", name, args) for i, (name, args) in enumerate(calls)]
    return ModelTurn("tool_use", ["blocks"], tool_calls, input_tokens=tokens, output_tokens=tokens)


CASE = {"case_id": "CASE-1001"}
FINISH = (
    "finish_investigation",
    {
        "established_facts": [{"statement": "Delivered.", "refs": ["TRK-1001-1-3"]}],
        "explanation": "Delivery shown.",
    },
)


def test_loop_executes_tools_and_completes(env):
    provider = ScriptedProvider(
        use(("get_case", CASE), ("list_shipments", {"order_id": "ORD-1001-A"})),
        use(("get_tracking_events", {"shipment_id": "SHP-1001-1"})),
        use(("propose_resolution", {**CASE, "action": "CONTEST", "evidence_ids": ["TRK-1001-1-3"]})),
        use(FINISH),
    )
    run = run_case(env, "CASE-1001", "llm", provider=provider)
    assert (run.status, run.final_state) == ("completed", "READY_FOR_REVIEW")
    assert run.model == "scripted-mock"
    assert run.usage.model_calls == 4 and run.usage.input_tokens == 40
    assert run.usage.estimated_cost_usd is None
    # Both results of the parallel turn go back together in one user message.
    assert len(provider.seen[1][-1]["content"]) == 2


def test_bad_arguments_and_unread_citations_are_recoverable(env):
    provider = ScriptedProvider(
        use(("get_case", {"wrong": 1})),
        use(FINISH),  # cites a record that was never read
    )
    run = run_case(env, "CASE-1001", "llm", provider=provider)
    first = provider.seen[1][-1]["content"][0]
    second = provider.seen[2][-1]["content"][0]
    assert first["is_error"] and "INVALID_ARGUMENTS" in first["content"]
    assert second["is_error"] and "UNKNOWN_EVIDENCE" in second["content"]
    assert (run.status, run.report) == ("no_action", None)


@pytest.mark.parametrize(
    ("budgets", "status"),
    [
        (Budgets(max_tool_calls=2), "step_limit"),
        (Budgets(max_total_tokens=15), "token_budget"),
        (Budgets(max_seconds=-1), "timeout"),
    ],
)
def test_budget_limits_end_the_run_unsuccessfully(env, budgets, status):
    provider = ScriptedProvider(*[use(("get_case", CASE)) for _ in range(6)])
    run = run_case(env, "CASE-1001", "llm", provider=provider, budgets=budgets)
    assert run.status == status
    assert run.actions == []


def test_cancellation_and_provider_failure_are_distinct(env):
    cancelled = run_case(env, "CASE-1001", "llm", provider=ScriptedProvider(), should_cancel=lambda: True)
    assert cancelled.status == "cancelled"
    env.reset("CASE-1001")
    failed = run_case(
        env, "CASE-1001", "llm", provider=ScriptedProvider(ProviderError("RateLimitError (HTTP 429)"))
    )
    assert (failed.status, failed.mode) == ("provider_error", "llm")


def test_refusal_stop_reason_runs_no_tools(env):
    turn = use(("get_case", CASE))
    turn.stop_reason = "refusal"
    run = run_case(env, "CASE-1001", "llm", provider=ScriptedProvider(turn))
    assert run.status == "refusal" and run.events == []


def test_availability_needs_sdk_credential_model_and_opt_in():
    full = {
        "ANTHROPIC_API_KEY": "placeholder",
        "DISPUTE_LAB_MODEL": "configured-model",
        "DISPUTE_LAB_ALLOW_PAID_CALLS": "1",
    }
    assert llm_status(full, sdk_installed=True).available
    for name in full:
        partial = {k: v for k, v in full.items() if k != name}
        assert not llm_status(partial, sdk_installed=True).available
    assert not llm_status(full, sdk_installed=False).available


def test_unconfigured_llm_mode_raises_instead_of_substituting(env, monkeypatch):
    monkeypatch.delenv("DISPUTE_LAB_ALLOW_PAID_CALLS", raising=False)
    with pytest.raises(ModeUnavailable):
        run_case(env, "CASE-1001", "llm")


def test_cost_is_unavailable_without_prices():
    assert estimate_cost(1000, 1000, {}) is None
    prices = {"DISPUTE_LAB_PRICE_INPUT_PER_MTOK": "1", "DISPUTE_LAB_PRICE_OUTPUT_PER_MTOK": "2"}
    assert estimate_cost(1_000_000, 500_000, prices) == 2.0


class FakeClient:
    def __init__(self, response=None, error=None):
        self.response, self.error, self.kwargs = response, error, None
        self.messages = SimpleNamespace(create=self._create)

    def with_options(self, **_):
        return self

    def _create(self, **kwargs):
        self.kwargs = kwargs
        if self.error:
            raise self.error
        return self.response


def test_adapter_parses_tool_use_blocks_and_usage():
    response = SimpleNamespace(
        stop_reason="tool_use",
        model="served-model",
        content=[
            SimpleNamespace(type="text", text="Checking."),
            SimpleNamespace(type="tool_use", id="t1", name="get_case", input={"case_id": "c"}),
        ],
        usage=SimpleNamespace(input_tokens=7, output_tokens=3, cache_read_input_tokens=2),
    )
    client = FakeClient(response)
    turn = AnthropicProvider("configured-model", client).complete("sys", [], [], 100, 5)
    assert turn.tool_calls == [ToolCall("t1", "get_case", {"case_id": "c"})]
    assert (turn.input_tokens, turn.output_tokens, turn.served_model) == (9, 3, "served-model")
    assert client.kwargs["model"] == "configured-model"


def test_adapter_wraps_sdk_errors_without_their_message():
    client = FakeClient(error=RuntimeError("secret-bearing text"))
    with pytest.raises(ProviderError) as info:
        AnthropicProvider("configured-model", client).complete("sys", [], [], 100, 5)
    assert "secret-bearing" not in str(info.value)
