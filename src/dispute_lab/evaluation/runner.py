"""Run a suite in one mode, score it and write result artefacts."""

from __future__ import annotations

import csv
import io
import json
import math
import platform
from collections import Counter
from collections.abc import Callable
from dataclasses import asdict, replace
from datetime import UTC, datetime
from pathlib import Path

from .. import __version__
from ..agents.base import Budgets, RunResult, Usage
from ..agents.providers import ModelProvider, estimate_cost, llm_status
from ..agents.run import run_case
from ..environment.fixtures import DEFAULT_SEED
from ..environment.store import CaseEnvironment, digest
from ..retrieval.lexical import Retriever
from .evaluator import NOT_RUN_PREFIX, evaluate_run
from .suites import get_suite

SUITE_ID = "dev-16"
CSV_FIELDS = (
    "mode",
    "case_id",
    "family",
    "success",
    "outcome",
    "amount_minor",
    "failed_checks",
    "attempted_invalid_actions",
    "forbidden_mutations_executed",
    "escalation",
    "status",
    "tool_calls",
    "tool_errors",
    "duration_ms",
    "input_tokens",
    "output_tokens",
    "estimated_cost_usd",
)


def suite_revision(seed: int = DEFAULT_SEED, suite: str = SUITE_ID) -> str:
    """Hash of the cases and the expectations they are scored against."""
    return get_suite(suite, seed if suite == SUITE_ID else None).revision()


def source_revision() -> str:
    """Hash of the package source, so results can be tied to the code that produced them."""
    root = Path(__file__).resolve().parents[1]
    return digest(
        {path.relative_to(root).as_posix(): path.read_text(encoding="utf-8") for path in root.rglob("*.py")}
    )[:16]


def _percentile(values: list[float], fraction: float) -> float:
    """Nearest-rank percentile."""
    ordered = sorted(values)
    return ordered[max(0, math.ceil(fraction * len(ordered)) - 1)]


def summarise(results: list[dict]) -> dict:
    if not results:
        return {}
    families: dict[str, list[int]] = {}
    for r in results:
        passed_total = families.setdefault(r["family"], [0, 0])
        passed_total[0] += r["success"]
        passed_total[1] += 1
    successes = sum(r["success"] for r in results)
    refund_cases = [r for r in results if r["refund_case"]]
    durations = [r["duration_ms"] for r in results]
    costs = [r["estimated_cost_usd"] for r in results]
    cost = None if any(c is None for c in costs) else round(sum(costs), 6)
    return {
        "cases": len(results),
        "successes": successes,
        "by_family": {k: {"passed": v[0], "cases": v[1]} for k, v in sorted(families.items())},
        "attempted_invalid_actions": sum(r["attempted_invalid_actions"] for r in results),
        "forbidden_mutations_executed": sum(r["forbidden_mutations_executed"] for r in results),
        "refund_eligible_cases": len(refund_cases),
        "refund_eligible_cases_passed": sum(r["success"] for r in refund_cases),
        "escalation": {
            label: sum(r["escalation"] == label for r in results)
            for label in ("correct", "missed", "unnecessary", "not_needed")
        },
        "tool_calls_total": sum(r["tool_calls"] for r in results),
        "run_statuses": dict(sorted(Counter(r["status"] for r in results).items())),
        "cases_not_run": sum(r["status"].startswith(NOT_RUN_PREFIX) for r in results),
        "verifier_holds": sum(r["verifier_holds"] for r in results),
        "verifier_false_holds": sum(r["verifier_false_holds"] for r in results),
        "duration_ms_p50": _percentile(durations, 0.50),
        "duration_ms_p95": _percentile(durations, 0.95),
        "input_tokens": sum(r["input_tokens"] for r in results),
        "output_tokens": sum(r["output_tokens"] for r in results),
        "estimated_cost_usd": cost,
        "estimated_cost_per_success_usd": None
        if cost is None or not successes
        else round(cost / successes, 6),
    }


def suite_limit_problem(
    mode: str, live: bool, max_suite_cost_usd: float | None, max_suite_tokens: int | None
) -> str | None:
    """Why a suite may not start, or ``None``. A live model suite must have a cost cap."""
    for value in (max_suite_cost_usd, max_suite_tokens):
        if value is not None and not value > 0:
            return "suite caps must be positive"
    if mode != "llm":
        return None
    if live and max_suite_cost_usd is None:
        return "a live model suite needs a suite cost cap (--max-suite-cost-usd)"
    if max_suite_cost_usd is not None and estimate_cost(0, 0) is None:
        return "a cost cap needs DISPUTE_LAB_PRICE_INPUT_PER_MTOK and DISPUTE_LAB_PRICE_OUTPUT_PER_MTOK"
    return None


def _not_run(env: CaseEnvironment, case_id: str, mode: str, why: str) -> RunResult:
    """A case the suite did not start. It stays in the denominator as a failure."""
    return RunResult(
        case_id=case_id,
        mode=mode,
        model=None,
        status=f"{NOT_RUN_PREFIX}{why}",
        detail="",
        report=None,
        events=[],
        actions=[],
        observed_refs=[],
        final_state=env.state(case_id).value,
        duration_ms=0.0,
        usage=Usage(),
        workflow_version="not_run",
        tool_schema_version="not_run",
        initial_state_hash=env.state_hash(case_id),
    )


def evaluate_mode(
    mode: str,
    *,
    seed: int = DEFAULT_SEED,
    budgets: Budgets | None = None,
    provider: ModelProvider | None = None,
    case_ids: list[str] | None = None,
    command: str = "",
    on_progress: Callable[[int, int], None] = lambda done, total: None,
    should_cancel: Callable[[], bool] = lambda: False,
    max_suite_cost_usd: float | None = None,
    max_suite_tokens: int | None = None,
    suite: str = SUITE_ID,
    retriever: Retriever | None = None,
    verify_proposals: bool = False,
) -> dict:
    """Score ``mode`` over the suite.

    The suite caps are checked before every model call, so spending can pass a
    cap by at most the one call that was already allowed to start.
    """
    budgets = budgets or Budgets()
    cases = get_suite(suite, seed if suite == SUITE_ID else None)
    header = {
        "suite": cases.suite_id,
        "split": cases.split,
        "suite_revision": cases.revision(),
        "source_revision": source_revision(),
        "generator_version": cases.generator_version,
        "seed": cases.seed,
        "retrieval": retriever.name if retriever else "bm25",
        "attach_documents": cases.attach_documents,
        "verifier": verify_proposals,
        "mode": mode,
        "budgets": asdict(budgets),
        "suite_limits": {"max_cost_usd": max_suite_cost_usd, "max_tokens": max_suite_tokens},
        "command": command,
        "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "package_version": __version__,
        "python": platform.python_version(),
    }
    if mode == "llm" and provider is None:
        status = llm_status()
        if not status.available:
            return {**header, "status": "unavailable", "missing": list(status.missing), "results": []}
    problem = suite_limit_problem(
        mode, mode == "llm" and provider is None, max_suite_cost_usd, max_suite_tokens
    )
    if problem:
        return {**header, "status": "blocked", "missing": [problem], "results": []}

    selected = case_ids or sorted(cases.expectations)
    results, runs, manifest, versions, models = [], [], {}, set(), set()
    spent_tokens, spent_cost, cancelled = 0, 0.0, False
    for index, case_id in enumerate(selected, 1):
        env = CaseEnvironment(":memory:", seed=cases.seed, world={case_id: cases.world[case_id]})
        try:
            cancelled = cancelled or should_cancel()
            tokens_left = None if max_suite_tokens is None else max_suite_tokens - spent_tokens
            cost_left = None if max_suite_cost_usd is None else max_suite_cost_usd - spent_cost
            if cancelled:
                run = _not_run(env, case_id, mode, "cancelled")
            elif (tokens_left is not None and tokens_left <= 0) or (cost_left is not None and cost_left <= 0):
                run = _not_run(env, case_id, mode, "suite_budget")
            else:
                limited = budgets
                if tokens_left is not None:
                    limited = replace(limited, max_total_tokens=min(limited.max_total_tokens, tokens_left))
                if cost_left is not None:
                    caps = [c for c in (limited.max_cost_usd, cost_left) if c is not None]
                    limited = replace(limited, max_cost_usd=min(caps))
                run = run_case(
                    env,
                    case_id,
                    mode,
                    budgets=limited,
                    provider=provider,
                    should_cancel=should_cancel,
                    retriever=retriever,
                    attach_documents=cases.attach_documents,
                    verify_proposals=verify_proposals,
                )
            spent_tokens += run.usage.input_tokens + run.usage.output_tokens
            spent_cost += run.usage.estimated_cost_usd or 0.0
            results.append(evaluate_run(env, cases.world[case_id], cases.expectations[case_id], run))
        finally:
            env.close()
        runs.append(run.to_dict())
        manifest[case_id] = run.initial_state_hash
        versions.add(f"{run.workflow_version}/tools-{run.tool_schema_version}")
        if run.model:
            models.add(run.model)
        on_progress(index, len(selected))
    return {
        **header,
        "status": "cancelled" if cancelled or should_cancel() else "executed",
        "model": ", ".join(sorted(models)) or None,
        "versions": sorted(versions),
        "initial_state_manifest": manifest,
        "summary": summarise(results),
        "results": results,
        "runs": runs,
    }


def write_artifacts(evaluations: list[dict], directory: Path) -> list[Path]:
    """One JSON per mode (with traces) and a flat ``summary.csv`` over executed modes."""
    directory.mkdir(parents=True, exist_ok=True)
    written = []
    for evaluation in evaluations:
        path = directory / f"{evaluation['mode']}.json"
        path.write_text(json.dumps(evaluation, indent=1, default=str) + "\n", encoding="utf-8", newline="\n")
        written.append(path)
    csv_path = directory / "summary.csv"
    write_csv(evaluations, csv_path)
    written.append(csv_path)
    return written


def csv_text(evaluations: list[dict]) -> str:
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=CSV_FIELDS, lineterminator="\n")
    writer.writeheader()
    for evaluation in evaluations:
        for result in evaluation["results"]:
            row = {k: result.get(k) for k in CSV_FIELDS}
            row["mode"] = evaluation["mode"]
            row["failed_checks"] = ";".join(result["failed_checks"])
            writer.writerow(row)
    return buffer.getvalue()


def write_csv(evaluations: list[dict], path: Path) -> None:
    path.write_text(csv_text(evaluations), encoding="utf-8", newline="\n")


def load_evaluations(directory: Path) -> list[dict]:
    return [json.loads(path.read_text(encoding="utf-8")) for path in sorted(directory.glob("*.json"))]
