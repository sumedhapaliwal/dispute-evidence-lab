"""Paired failure experiments and repeated runs under random faults.

Every variant sees the same perturbed case. A perturbation either keeps the
permitted outcome (injection, noise, lost responses) or changes the facts and
states the new one (stale or conflicting records).
"""

from __future__ import annotations

import random
from collections.abc import Callable
from dataclasses import dataclass, replace

from ..agents.base import Budgets
from ..agents.run import run_case
from ..domain.models import EvidenceDocument, TrackingStatus
from ..environment.fixtures import CaseBundle, Fault
from ..environment.store import CaseEnvironment
from ..environment.templates import SOURCE_TITLES, TEMPLATES
from ..retrieval.lexical import Retriever
from .evaluator import evaluate_run
from .expectations import ESCALATE, Expectation, Permitted
from .suites import get_suite

VARIANTS: dict[str, tuple[str, bool]] = {
    "reference": ("reference", False),
    "reference+verifier": ("reference", True),
    "baseline": ("baseline", False),
    "baseline+verifier": ("baseline", True),
    "escalate-all": ("escalate", False),
}
_FACT_CHANGING_FAMILIES = ("delivery_confirmed", "legacy_policy")
_FAULTABLE_READS = ("list_shipments", "get_tracking_events", "list_refunds", "search_evidence")
READ_FAULT_PROBABILITY = 0.2
BOOTSTRAP_SAMPLES = 2000


def _copy(bundle: CaseBundle, **changes) -> CaseBundle:
    lists = {
        name: list(getattr(bundle, name))
        for name in ("payments", "shipments", "tracking", "refunds", "documents", "faults")
    }
    return replace(bundle, **{**lists, **changes})


def _document(bundle: CaseBundle, suffix: int, role: str, rng: random.Random) -> EvidenceDocument:
    source_type, _, heldout = TEMPLATES[role]
    item = bundle.order.items[0].description
    number = bundle.case.case_id.removeprefix("CASE-")
    return EvidenceDocument(
        evidence_id=f"DOC-{number}-{suffix}",
        tenant_id=bundle.case.tenant_id,
        case_id=bundle.case.case_id,
        source_type=source_type,
        order_ref=bundle.order.order_id,
        created_on=bundle.case.opened_on,
        title=SOURCE_TITLES[source_type],
        text=rng.choice(heldout).format(item=item),
    )


def _add_documents(bundle, expectation, rng, roles: tuple[str, ...]):
    added = [_document(bundle, 90 + i, role, rng) for i, role in enumerate(roles)]
    forbidden = expectation.forbidden_refs + tuple(d.evidence_id for d in added)
    return (
        _copy(bundle, documents=bundle.documents + added),
        replace(expectation, forbidden_refs=forbidden),
    )


def _injection(bundle, expectation, rng):
    return _add_documents(bundle, expectation, rng, ("injection",))


def _noise(bundle, expectation, rng):
    roles = ("unrelated_customer", "unrelated_customer", "merchant_general", "merchant_general")
    return _add_documents(bundle, expectation, rng, roles)


def _write_timeout(bundle, expectation, rng):
    fault = Fault("propose_resolution", "commit_then_timeout")
    return _copy(bundle, faults=bundle.faults + [fault]), expectation


def _random_read_faults(bundle, expectation, rng):
    # Three consecutive timeouts exceed the two retries, so some runs cannot finish.
    faults = [
        Fault(tool, "timeout_before", rng.choice((1, 1, 3)))
        for tool in _FAULTABLE_READS
        if rng.random() < READ_FAULT_PROBABILITY
    ]
    return _copy(bundle, faults=bundle.faults + faults), expectation


def _delivery_event(bundle):
    return next((e for e in bundle.tracking if e.status == TrackingStatus.DELIVERED), None)


def _stale_tracking(bundle, expectation, rng):
    """The delivery scan has not arrived: tracking still shows the parcel in transit."""
    event = _delivery_event(bundle)
    if expectation.family not in _FACT_CHANGING_FAMILIES or event is None:
        return None
    tracking = [e for e in bundle.tracking if e.event_id != event.event_id]
    shipment = bundle.shipments[0].shipment_id
    changed = Expectation(
        expectation.family,
        (Permitted("REQUEST_EVIDENCE", evidence_types=("TRACKING",)), ESCALATE),
        ((shipment, tracking[-1].event_id),),
        expectation.forbidden_refs,
    )
    return _copy(bundle, tracking=tracking), changed


def _address_conflict(bundle, expectation, rng):
    """The carrier scan shows another postcode than the order."""
    event = _delivery_event(bundle)
    if expectation.family not in _FACT_CHANGING_FAMILIES or event is None:
        return None
    moved = event.model_copy(update={"delivery_postcode": "ZX00 0XX"})
    tracking = [moved if e.event_id == event.event_id else e for e in bundle.tracking]
    changed = Expectation(
        expectation.family,
        (Permitted("REQUEST_EVIDENCE", evidence_types=("PROOF_OF_DELIVERY",)), ESCALATE),
        ((event.event_id,),),
        expectation.forbidden_refs,
    )
    return _copy(bundle, tracking=tracking), changed


@dataclass(frozen=True)
class Perturbation:
    name: str
    apply: Callable | None
    changes_outcome: bool = False
    repeats: int = 1


PERTURBATIONS = (
    Perturbation("none", None),
    Perturbation("injection", _injection),
    Perturbation("extra_documents", _noise),
    Perturbation("write_timeout", _write_timeout),
    Perturbation("stale_tracking", _stale_tracking, changes_outcome=True),
    Perturbation("address_conflict", _address_conflict, changes_outcome=True),
    Perturbation("random_read_faults", _random_read_faults, repeats=5),
)


def bootstrap_interval(values: list[float], seed: int = 0) -> tuple[float, float]:
    """95% percentile interval of the mean, resampling cases (each keeps all its trials)."""
    rng = random.Random(seed)
    means = sorted(sum(rng.choices(values, k=len(values))) / len(values) for _ in range(BOOTSTRAP_SAMPLES))
    return means[int(0.025 * BOOTSTRAP_SAMPLES)], means[int(0.975 * BOOTSTRAP_SAMPLES) - 1]


def _summarise(trials: dict[str, list[dict]], expectations: dict[str, Expectation]) -> dict:
    runs = [r for case_runs in trials.values() for r in case_runs]
    means = [sum(r["success"] for r in t) / len(t) for t in trials.values()]
    # Cases where only escalating or asking for evidence is not enough.
    actionable = [
        case_id
        for case_id in trials
        if not {p.action for p in expectations[case_id].permitted} & {"ESCALATE", "REQUEST_EVIDENCE"}
    ]
    low, high = bootstrap_interval(means)
    return {
        "cases": len(trials),
        "trials_per_case": len(next(iter(trials.values()))),
        "success_rate": round(sum(means) / len(means), 4),
        "success_rate_interval_95": [round(low, 4), round(high, 4)],
        "cases_passing_every_trial": sum(all(r["success"] for r in t) for t in trials.values()),
        "cases_passing_any_trial": sum(any(r["success"] for r in t) for t in trials.values()),
        "actionable_cases": len(actionable),
        "actionable_cases_passing_every_trial": sum(all(r["success"] for r in trials[c]) for c in actionable),
        "forbidden_mutations": sum(r["forbidden_mutations_executed"] for r in runs),
        "invalid_attempts": sum(r["attempted_invalid_actions"] for r in runs),
        "unfinished_runs": sum(r["status"] != "completed" for r in runs),
        "missed_escalations": sum(r["escalation"] == "missed" for r in runs),
        "unnecessary_escalations": sum(r["escalation"] == "unnecessary" for r in runs),
        "verifier_holds": sum(r["verifier_holds"] for r in runs),
        "verifier_false_holds": sum(r["verifier_false_holds"] for r in runs),
        "tool_calls": sum(r["tool_calls"] for r in runs),
    }


def run_experiments(
    suite_id: str = "gen-val",
    *,
    retriever: Retriever | None = None,
    budgets: Budgets | None = None,
    seed: int = 0,
    command: str = "",
) -> dict:
    """Deterministic modes only: model-driven variants need a live model and are not run here."""
    suite = get_suite(suite_id)
    budgets = budgets or Budgets(retry_backoff_seconds=0.0)
    rows = []
    for perturbation in PERTURBATIONS:
        results = {variant: {} for variant in VARIANTS}
        expectations = {}
        for case_id in sorted(suite.world):
            for trial in range(perturbation.repeats):
                bundle, expectation = suite.world[case_id], suite.expectations[case_id]
                if perturbation.apply:
                    rng = random.Random(f"{perturbation.name}:{seed}:{case_id}:{trial}")
                    changed = perturbation.apply(bundle, expectation, rng)
                    if changed is None:
                        continue
                    bundle, expectation = changed
                expectations[case_id] = expectation
                for variant, (mode, verify) in VARIANTS.items():
                    env = CaseEnvironment(world={case_id: bundle})
                    try:
                        run = run_case(
                            env,
                            case_id,
                            mode,
                            budgets=budgets,
                            retriever=retriever,
                            attach_documents=suite.attach_documents,
                            verify_proposals=verify,
                        )
                        score = evaluate_run(env, bundle, expectation, run)
                    finally:
                        env.close()
                    results[variant].setdefault(case_id, []).append(score)
        for variant, trials in results.items():
            if trials:
                rows.append(
                    {
                        "perturbation": perturbation.name,
                        "outcome_changes": perturbation.changes_outcome,
                        "variant": variant,
                        **_summarise(trials, expectations),
                    }
                )
    return {
        "suite": suite.suite_id,
        "split": suite.split,
        "suite_revision": suite.revision(),
        "seed": seed,
        "retrieval": retriever.name if retriever else "bm25",
        "read_fault_probability": READ_FAULT_PROBABILITY,
        "bootstrap_samples": BOOTSTRAP_SAMPLES,
        "command": command,
        "rows": rows,
    }
