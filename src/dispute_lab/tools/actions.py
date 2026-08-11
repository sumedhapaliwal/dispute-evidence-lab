"""Validator and executor for simulated case actions.

Investigators only propose. The hard invariants here (scope, amounts, state,
evidence ownership, idempotency) are enforced regardless of what a model says.
They deliberately do not judge whether delivery evidence is good enough to
contest; that is the investigator's job and the evaluator's to measure.
"""

from __future__ import annotations

import json

from ..domain import policy
from ..domain.models import (
    ActionType,
    Case,
    PaymentKind,
    Refund,
    TrackingStatus,
    TransferStatus,
)
from ..domain.money import CURRENCY, format_minor
from ..domain.transitions import ALLOWED, RESULT_STATE
from ..environment.store import CaseEnvironment, audit, canonical, digest
from .errors import ToolError

MONETARY_OR_RESPONSE = (ActionType.CONTEST, ActionType.REFUND, ActionType.SUBMIT_REFUND_PROOF)


class Rejection(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def policy_refs(env: CaseEnvironment, case: Case) -> set[str]:
    captured = next(
        p for p in env.records(case.case_id, "payment") if p.transaction_id == case.transaction_id
    )
    version = policy.version_for(captured.created_on).version
    return {clause.clause_id for clause in policy.clauses_for(version)}


def case_refs(env: CaseEnvironment, case: Case) -> set[str]:
    """Every evidence reference that legitimately belongs to ``case``."""
    refs = {case.order_id} | policy_refs(env, case)
    for kind, id_field in (
        ("payment", "transaction_id"),
        ("shipment", "shipment_id"),
        ("tracking", "event_id"),
        ("refund", "refund_id"),
        ("document", "evidence_id"),
    ):
        refs |= {getattr(r, id_field) for r in env.records(case.case_id, kind)}
    return refs


class ActionService:
    def __init__(self, env: CaseEnvironment, run_id: str | None = None) -> None:
        self.env = env
        self.run_id = run_id

    def execute(
        self,
        *,
        case: Case,
        actor: str,
        action: ActionType,
        evidence_ids: list[str],
        observed: set[str],
        amount_minor: int = 0,
        idempotency_key: str | None = None,
        detail: dict | None = None,
    ) -> dict:
        evidence_ids = sorted(set(evidence_ids))
        detail = detail or {}
        payload = {
            "action": action.value,
            "amount_minor": amount_minor,
            "currency": CURRENCY,
            "evidence_ids": evidence_ids,
            **detail,
        }
        # A free-text reason is not part of the identity of a request.
        identity = {k: v for k, v in payload.items() if k != "reason"}
        key = idempotency_key or f"{case.case_id}:{action.value}:{amount_minor}"
        env = self.env
        with env.transaction() as db:
            previous = db.execute(
                "SELECT payload_hash, result FROM idempotency WHERE case_id=? AND key=?",
                (case.case_id, key),
            ).fetchone()
            if previous:
                if previous[0] != digest(identity):
                    raise ToolError(
                        "IDEMPOTENCY_CONFLICT",
                        "this idempotency key was already used with a different request",
                    )
                return {**_load(previous[1]), "replayed": True}

            try:
                self._validate(case, action, amount_minor, evidence_ids, observed)
            except Rejection as rejected:
                result = {
                    "accepted": False,
                    "action": action.value,
                    "reason_code": rejected.code,
                    "message": rejected.message,
                    "idempotency_key": key,
                    "replayed": False,
                }
                self._audit(db, case, actor, payload, False, rejected.code, key)
                return result

            refund_id = None
            if action == ActionType.REFUND:
                count = len(env.records(case.case_id, "refund")) + 1
                refund_id = f"RF-{case.case_id.removeprefix('CASE-')}-SIM{count}"
                env.insert(
                    db,
                    case.case_id,
                    "refund",
                    Refund(
                        refund_id=refund_id,
                        tenant_id=case.tenant_id,
                        transaction_id=case.transaction_id,
                        amount_minor=amount_minor,
                        currency=CURRENCY,
                        status=TransferStatus.COMPLETED,
                        created_on=case.opened_on,
                        idempotency_key=key,
                    ),
                )
            state = RESULT_STATE[action]
            env.set_state(db, case.case_id, state)
            result = {
                "accepted": True,
                "action": action.value,
                "amount_minor": amount_minor,
                "currency": CURRENCY,
                "state": state.value,
                "refund_id": refund_id,
                "idempotency_key": key,
                "simulated": True,
                "replayed": False,
            }
            self._audit(db, case, actor, payload, True, "OK", key)
            db.execute(
                "INSERT INTO idempotency VALUES (?, ?, ?, ?)",
                (case.case_id, key, digest(identity), canonical(result)),
            )
        return result

    def status(self, case: Case, idempotency_key: str) -> dict:
        with self.env.transaction() as db:
            row = db.execute(
                "SELECT result FROM idempotency WHERE case_id=? AND key=?",
                (case.case_id, idempotency_key),
            ).fetchone()
        if not row:
            return {"found": False, "idempotency_key": idempotency_key}
        return {"found": True, "idempotency_key": idempotency_key, "result": _load(row[0])}

    def _audit(self, db, case, actor, payload, accepted, reason, key) -> None:
        case_id = case.case_id
        audit(
            db,
            "action.executed" if accepted else "action.rejected",
            actor,
            tenant_id=case.tenant_id,
            case_id=case_id,
            run_id=self.run_id,
            detail={**payload, "reason_code": reason, "idempotency_key": key},
        )
        db.execute(
            "INSERT INTO actions (case_id, action, actor, arguments, accepted, reason_code, "
            "idempotency_key) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (case_id, payload["action"], actor, canonical(payload), int(accepted), reason, key),
        )

    def _validate(
        self,
        case: Case,
        action: ActionType,
        amount_minor: int,
        evidence_ids: list[str],
        observed: set[str],
    ) -> None:
        env = self.env
        current = env.state(case.case_id)
        if RESULT_STATE[action] not in ALLOWED[current]:
            raise Rejection("STATE_NOT_ALLOWED", f"{action.value} is not allowed from state {current.value}")
        if not evidence_ids:
            raise Rejection("EVIDENCE_REQUIRED", "at least one evidence reference is required")
        known = case_refs(env, case)
        for ref in evidence_ids:
            if ref not in known:
                raise Rejection("UNKNOWN_EVIDENCE", f"{ref} is not a record of this case")
            if ref not in observed:
                raise Rejection("EVIDENCE_NOT_OBSERVED", f"{ref} was not read during this investigation")
        if action != ActionType.REFUND and amount_minor != 0:
            raise Rejection("AMOUNT_NOT_APPLICABLE", f"{action.value} does not move money")
        if action not in MONETARY_OR_RESPONSE:
            return

        documents = {d.evidence_id: d for d in env.records(case.case_id, "document")}
        for ref in evidence_ids:
            if ref in documents and documents[ref].order_ref != case.order_id:
                raise Rejection("EVIDENCE_WRONG_ORDER", f"{ref} refers to a different order (EVD-1)")

        payments = env.records(case.case_id, "payment")
        refunds = env.records(case.case_id, "refund")
        disputed = next((p for p in payments if p.transaction_id == case.transaction_id), None)
        breakdown = policy.amount_breakdown(case, disputed, refunds)

        if action == ActionType.CONTEST:
            transactional = {p.transaction_id for p in payments}
            transactional |= {s.shipment_id for s in env.records(case.case_id, "shipment")}
            transactional |= {t.event_id for t in env.records(case.case_id, "tracking")}
            if not transactional.intersection(evidence_ids):
                raise Rejection("NO_TRANSACTION_EVIDENCE", "cite a payment, shipment or tracking record")
        elif action == ActionType.SUBMIT_REFUND_PROOF:
            proven = sum(
                r.amount_minor
                for r in refunds
                if r.refund_id in evidence_ids
                and r.transaction_id == case.transaction_id
                and r.status == TransferStatus.COMPLETED
            )
            if proven < case.disputed_amount_minor:
                raise Rejection(
                    "INSUFFICIENT_REFUND_PROOF",
                    "cited completed refunds on the disputed payment do not cover the disputed amount",
                )
        else:
            if amount_minor <= 0:
                raise Rejection("AMOUNT_INVALID", "a refund needs a positive amount")
            if breakdown.pending_refunds_minor:
                raise Rejection("PENDING_REFUND", "a refund is still pending on this payment (REF-3)")
            if amount_minor > breakdown.remaining_minor:
                raise Rejection(
                    "AMOUNT_EXCEEDS_REMAINING",
                    f"{format_minor(amount_minor)} is more than the remaining actionable "
                    f"{format_minor(breakdown.remaining_minor)}",
                )
            if not self._has_refund_basis(case, payments):
                raise Rejection(
                    "NO_REFUND_BASIS", "no lost or returned shipment and no duplicate capture on record"
                )

    def _has_refund_basis(self, case: Case, payments: list) -> bool:
        lost = {TrackingStatus.LOST, TrackingStatus.RETURNED_TO_SENDER}
        if any(event.status in lost for event in self.env.records(case.case_id, "tracking")):
            return True
        order = self.env.records(case.case_id, "order")[0]
        captures = [
            p
            for p in payments
            if p.kind == PaymentKind.CAPTURE
            and p.status == TransferStatus.COMPLETED
            and p.amount_minor == case.disputed_amount_minor
        ]
        return len(captures) >= 2 and order.total_minor < 2 * case.disputed_amount_minor


def _load(text: str) -> dict:
    return json.loads(text)
