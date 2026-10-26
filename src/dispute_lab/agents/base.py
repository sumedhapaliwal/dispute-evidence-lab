"""Shared run records, budgets and tool-calling helpers."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field

from ..tools.registry import ToolSession

DECISIVE_TOOLS = ("propose_resolution", "request_evidence", "escalate_case")


@dataclass(frozen=True)
class Budgets:
    max_tool_calls: int = 30
    max_seconds: float = 120.0
    max_total_tokens: int = 200_000
    max_output_tokens: int = 16_000
    max_cost_usd: float | None = None
    max_read_retries: int = 2
    retry_backoff_seconds: float = 0.02


@dataclass
class Fact:
    statement: str
    refs: list[str]


@dataclass
class CaseReport:
    established_facts: list[Fact] = field(default_factory=list)
    conflicts: list[Fact] = field(default_factory=list)
    unresolved_questions: list[str] = field(default_factory=list)
    policy_clauses: list[str] = field(default_factory=list)
    proposed_action: str | None = None
    amount_minor: int = 0
    explanation: str = ""


@dataclass
class Usage:
    model_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    estimated_cost_usd: float | None = None


class Stop(Exception):
    """Ends a run early. ``status`` is recorded; it is never a success."""

    def __init__(self, status: str, detail: str = "") -> None:
        super().__init__(detail or status)
        self.status = status
        self.detail = detail


class Caller:
    """Counts tool calls against the budget and retries safe, retryable reads."""

    def __init__(
        self,
        session: ToolSession,
        budgets: Budgets,
        should_cancel: Callable[[], bool] = lambda: False,
        attach_documents: bool = False,
    ) -> None:
        self.attach_documents = attach_documents
        self.session = session
        self.budgets = budgets
        self.should_cancel = should_cancel
        self.started = time.monotonic()

    def remaining_seconds(self) -> float:
        return max(1.0, self.budgets.max_seconds - (time.monotonic() - self.started))

    def check(self) -> None:
        if self.should_cancel():
            raise Stop("cancelled")
        if time.monotonic() - self.started > self.budgets.max_seconds:
            raise Stop("timeout", "wall-clock budget exhausted")

    def call(self, name: str, arguments: dict) -> dict:
        attempt = 0
        while True:
            self.check()
            if len(self.session.events) >= self.budgets.max_tool_calls:
                raise Stop("step_limit", "tool-call budget exhausted")
            response = self.session.call(name, arguments)
            error = response.get("error")
            # Writes are never retried here: the caller must check their status first.
            if (
                error
                and error["retryable"]
                and name not in DECISIVE_TOOLS
                and attempt < self.budgets.max_read_retries
            ):
                time.sleep(self.budgets.retry_backoff_seconds * (2**attempt))
                attempt += 1
                continue
            return response

    def read(self, name: str, arguments: dict) -> dict:
        response = self.call(name, arguments)
        if not response["ok"]:
            raise Stop("tool_error", f"{name}: {response['error']['code']}")
        return response["result"]

    def act(self, name: str, arguments: dict, key: str | None) -> dict:
        """Perform a write; after a timeout, query status before any second attempt."""
        response = self.call(name, arguments)
        if not response["ok"] and response["error"]["code"] == "TIMEOUT" and key:
            status = self.read(
                "get_action_status", {"case_id": self.session.case.case_id, "idempotency_key": key}
            )
            if status["found"]:
                return status["result"]
            response = self.call(name, arguments)  # same key: cannot execute twice
        if not response["ok"]:
            raise Stop("tool_error", f"{name}: {response['error']['code']}")
        result = response["result"]
        if result.get("reason_code") == "VERIFIER_HOLD":
            # A scripted investigator cannot argue with the verifier: hand the case over.
            self.read(
                "escalate_case",
                {
                    "case_id": self.session.case.case_id,
                    "reason": ("Verifier held the proposal: " + "; ".join(result["objections"]))[:500],
                    "evidence_ids": arguments["evidence_ids"],
                },
            )
        return result


@dataclass
class RunResult:
    case_id: str
    mode: str
    model: str | None
    status: str
    detail: str
    report: CaseReport | None
    events: list[dict]
    actions: list[dict]
    observed_refs: list[str]
    final_state: str
    duration_ms: float
    usage: Usage
    workflow_version: str
    tool_schema_version: str
    initial_state_hash: str

    def to_dict(self) -> dict:
        return asdict(self)
