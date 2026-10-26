"""Run one case in one mode, from whatever state the environment is in."""

from __future__ import annotations

import time
from collections.abc import Callable

from ..environment.store import CaseEnvironment
from ..retrieval.lexical import Retriever
from ..tools.registry import TOOL_SCHEMA_VERSION, ToolSession
from . import baseline, controller, escalate_all, reference, verifier
from .base import Budgets, Caller, CaseReport, RunResult, Stop, Usage
from .providers import MODEL_ENV, AnthropicProvider, ModelProvider, llm_status

SCRIPTED_MODES = {"reference": reference, "baseline": baseline, "escalate": escalate_all}
MODES = ("reference", "baseline", "escalate", "llm")
MODE_LABELS = {
    "reference": "Reference workflow (deterministic, not an LLM)",
    "baseline": "Status-only baseline (deterministic, deliberately simple)",
    "escalate": "Escalate everything (floor for comparison)",
    "llm": "LLM agent",
}


class ModeUnavailable(RuntimeError):
    pass


def run_case(
    env: CaseEnvironment,
    case_id: str,
    mode: str = "reference",
    *,
    budgets: Budgets | None = None,
    provider: ModelProvider | None = None,
    should_cancel: Callable[[], bool] = lambda: False,
    run_id: str | None = None,
    on_event: Callable[[dict], None] | None = None,
    retriever: Retriever | None = None,
    attach_documents: bool = False,
    verify_proposals: bool = False,
) -> RunResult:
    if mode not in MODES:
        raise ValueError(f"unknown mode {mode!r}")
    if mode == "llm" and provider is None:
        status = llm_status()
        if not status.available:
            raise ModeUnavailable(f"LLM agent is unavailable. Missing: {'; '.join(status.missing)}.")
        provider = AnthropicProvider(status.model or MODEL_ENV)
    budgets = budgets or Budgets()
    initial_hash = env.state_hash(case_id)
    started = time.perf_counter()
    session = ToolSession(
        env,
        case_id,
        actor=mode,
        run_id=run_id,
        on_event=on_event,
        retriever=retriever,
        verifier=verifier.verify if verify_proposals else None,
    )
    caller = Caller(session, budgets, should_cancel, attach_documents)
    report: CaseReport | None = None
    usage = Usage()
    detail = ""
    model = None

    if mode == "llm":
        loop = controller.run_loop(caller, provider)
        status, detail, report, usage = loop.status, loop.detail, loop.report, loop.usage
        model = loop.served_model or provider.model
        version = controller.PROMPT_VERSION
    else:
        workflow = SCRIPTED_MODES[mode]
        version = workflow.WORKFLOW_VERSION
        try:
            report = workflow.investigate(caller)
            acted = any(a["accepted"] for a in env.actions(case_id))
            status = "completed" if acted else "no_action"
        except Stop as stop:
            status, detail = stop.status, stop.detail

    return RunResult(
        case_id=case_id,
        mode=mode,
        model=model,
        status=status,
        detail=detail,
        report=report,
        events=session.events,
        actions=env.actions(case_id),
        observed_refs=sorted(session.observed),
        final_state=env.state(case_id).value,
        duration_ms=round((time.perf_counter() - started) * 1000, 3),
        usage=usage,
        workflow_version=version,
        tool_schema_version=TOOL_SCHEMA_VERSION,
        initial_state_hash=initial_hash,
    )
