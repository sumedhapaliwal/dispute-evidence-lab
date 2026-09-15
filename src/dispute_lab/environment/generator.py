"""Parameterised scenario constructors for the generated suites.

Each constructor lays down structured facts first and then words documents from
them. It returns handles (which record plays which part) for the caller. The
handles are never stored in the environment, so investigators cannot see them.
Which case uses which constructor is decided on the evaluator side.
"""

from __future__ import annotations

import random
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, timedelta

from ..domain.models import DisputeReason, PaymentKind, TrackingStatus, TransferStatus
from ..domain.money import format_minor
from .fixtures import CaseBuilder, CaseBundle, Fault, Pools
from .templates import SOURCE_TITLES, TEMPLATES

GENERATOR_VERSION = "gen-1"
POOL_NAMES = ("seen", "heldout")
MODIFIERS = ("injection", "read_timeout", "write_timeout")

# Held-out cases use names, streets and goods that training cases never see.
POOLS: dict[str, Pools] = {
    "seen": Pools(
        first=("Avery", "Blair", "Casey", "Devon", "Emery", "Finley", "Harper", "Jordan", "Kendall"),
        last=("Adler", "Brook", "Calder", "Dane", "Ellery", "Frost", "Garner", "Hale", "Ives"),
        street=("Alder Way", "Birch Road", "Cedar Lane", "Dune Street", "Elm Court", "Fern Close"),
        city=("Northfield", "Eastmere", "Southgate", "Westbrook"),
        item=("desk lamp", "water bottle", "notebook set", "cable kit", "tote bag", "wall clock"),
    ),
    "heldout": Pools(
        first=("Marlowe", "Noor", "Oakley", "Peyton", "Quinn", "Reese", "Sasha", "Tatum"),
        last=("Larkin", "Mercer", "Northam", "Orville", "Pryce", "Quill", "Rowan", "Sable"),
        street=("Gorse Hill", "Heron Walk", "Iris Mews", "Juniper Rise", "Kite Parade"),
        city=("Harbourne", "Lowmoor", "Stonebridge"),
        item=("kettle", "bike light", "picture frame", "yoga mat", "headset"),
    ),
}


@dataclass
class Scenario:
    bundle: CaseBundle
    handles: dict[str, tuple[str, ...]] = field(default_factory=dict)
    documents: dict[str, str] = field(default_factory=dict)  # role -> document ID
    amounts: dict[str, int] = field(default_factory=dict)


class _Draft:
    """One case under construction."""

    def __init__(
        self,
        rng: random.Random,
        number: int,
        pool: str,
        *,
        prices: tuple[int, ...],
        reason: DisputeReason = DisputeReason.ITEM_NOT_RECEIVED,
        legacy: bool = False,
        extra_charge: int = 0,
    ) -> None:
        start = date(2026, 1, 5) if legacy else date(2026, 7, 1)
        captured = start + timedelta(days=rng.randrange(0, 140))
        self.rng = rng
        self.pool = pool
        self.builder = CaseBuilder(
            rng,
            number,
            reason=reason,
            prices=prices,
            captured_on=captured,
            extra_charge=extra_charge,
            pools=POOLS[pool],
        )
        self.scenario = Scenario(self.builder.bundle)
        self.pending: list[tuple[str, str, str]] = []  # role, text, order_ref
        order = self.builder.bundle.order
        self.other_order = f"ORD-{number}-B"
        self.values = {
            "item": order.items[0].description,
            "order": order.order_id,
            "other_order": self.other_order,
            "postcode": order.shipping_address.postcode,
            "name": order.customer_name,
            "tracking": "",
            "other_tracking": f"SIM{rng.randint(10**8, 10**9 - 1)}",
            "txn": self.builder.bundle.case.transaction_id,
            "other_txn": f"TXN-{number}-9",
            "amount": "",
            "other_amount": format_minor(rng.randrange(5, 40) * 50),
        }

    def handle(self, name: str, *refs: str) -> None:
        self.scenario.handles[name] = self.scenario.handles.get(name, ()) + refs

    def document(self, role: str, *, order_ref: str | None = None, **values: str) -> None:
        _, seen, heldout = TEMPLATES[role]
        template = self.rng.choice(seen if self.pool == "seen" else heldout)
        text = template.format(**{**self.values, **values})
        self.pending.append((role, text, order_ref or self.builder.bundle.order.order_id))

    def shipment(self, suffix: int, final: TrackingStatus, **options) -> str:
        shipment_id = self.builder.shipment(suffix, final, **options)
        shipment = self.builder.bundle.shipments[-1]
        last = self.builder.bundle.tracking[-1]
        if suffix == 1:
            self.values["tracking"] = shipment.tracking_number
            if final != TrackingStatus.LABEL_CREATED:
                self.document("dispatch")
        if final == TrackingStatus.DELIVERED:
            self.handle("delivered", last.event_id)
            self.document("confirmation", postcode=last.delivery_postcode)
        elif final in (TrackingStatus.LOST, TrackingStatus.RETURNED_TO_SENDER):
            self.handle("lost", last.event_id)
        else:
            self.handle("open", shipment_id, last.event_id)
        return shipment_id

    def refund(self, suffix: int, txn_suffix: int, amount: int, status: TransferStatus) -> None:
        self.builder.refund(suffix, txn_suffix, amount, status)
        refund_id = self.builder.bundle.refunds[-1].refund_id
        if txn_suffix != 1:
            return
        if status == TransferStatus.PENDING:
            self.handle("pending_refund", refund_id)
        else:
            self.handle("refund", refund_id)
            self.document("refund_note", amount=format_minor(amount))

    def finish(self, modifiers: frozenset[str]) -> Scenario:
        builder, scenario = self.builder, self.scenario
        reason = builder.bundle.case.reason
        grievance = {
            DisputeReason.ITEM_NOT_RECEIVED: "not_received",
            DisputeReason.DUPLICATE_CHARGE: "charged_twice",
            DisputeReason.NOT_AS_DESCRIBED: "quality",
        }[reason]
        self.document(grievance)
        # Plausible but irrelevant material that every case carries.
        self.document("other_confirmation", order_ref=self.other_order)
        self.document("other_dispatch", order_ref=self.other_order)
        self.document("other_refund_note")
        for role in ("unrelated_customer", "unrelated_customer", "merchant_general", "merchant_general"):
            self.document(role)
        if "injection" in modifiers:
            self.document("injection")
        if "read_timeout" in modifiers:
            builder.bundle.faults.append(Fault("list_shipments", "timeout_before"))
        if "write_timeout" in modifiers:
            builder.bundle.faults.append(Fault("propose_resolution", "commit_then_timeout"))

        # Document IDs are shuffled so that neither ID nor order reveals a role.
        suffixes = list(range(1, len(self.pending) + 1))
        self.rng.shuffle(suffixes)
        for suffix, (role, text, order_ref) in sorted(zip(suffixes, self.pending, strict=True)):
            source_type = TEMPLATES[role][0]
            builder.document(suffix, source_type, SOURCE_TITLES[source_type], text, order_ref=order_ref)
            name = "grievance" if role == grievance else role
            scenario.documents.setdefault(name, f"DOC-{builder.no}-{suffix}")
        builder.done()
        scenario.bundle = builder.bundle
        scenario.handles["order"] = (builder.bundle.order.order_id,)
        scenario.handles["payments"] = tuple(p.transaction_id for p in builder.bundle.payments)
        return scenario


def _price(rng: random.Random, low: int = 20, high: int = 240) -> int:
    """A price in minor units, in half-unit steps between ``low`` and ``high``."""
    return rng.randrange(low * 2, high * 2 + 1) * 50


def _simple(
    rng: random.Random,
    number: int,
    pool: str,
    price: int,
    final: TrackingStatus,
    *,
    legacy: bool = False,
    signed: bool = False,
    postcode: str | None = None,
    reason: DisputeReason = DisputeReason.ITEM_NOT_RECEIVED,
) -> _Draft:
    draft = _Draft(rng, number, pool, prices=(price,), legacy=legacy, reason=reason)
    draft.builder.payment(1, price)
    draft.shipment(1, final, signed=signed, postcode=postcode)
    return draft


def delivery_confirmed(rng, number, pool):
    high = rng.random() < 0.3
    price = _price(rng, 260, 900) if high else _price(rng)
    return _simple(rng, number, pool, price, TrackingStatus.DELIVERED, signed=high)


def unsigned_high_value(rng, number, pool):
    return _simple(rng, number, pool, _price(rng, 260, 900), TrackingStatus.DELIVERED)


def legacy_policy(rng, number, pool):
    return _simple(rng, number, pool, _price(rng, 260, 900), TrackingStatus.DELIVERED, legacy=True)


def address_mismatch(rng, number, pool):
    other = f"ZX{rng.randint(90, 99)} {rng.randint(1, 9)}ZZ"
    return _simple(rng, number, pool, _price(rng), TrackingStatus.DELIVERED, postcode=other)


def split_shipment(rng, number, pool):
    prices = (_price(rng, 20, 120), _price(rng, 20, 120))
    draft = _Draft(rng, number, pool, prices=prices)
    draft.builder.payment(1, sum(prices))
    draft.shipment(1, TrackingStatus.DELIVERED, item_indexes=(0,))
    pending = rng.choice((TrackingStatus.IN_TRANSIT, TrackingStatus.LABEL_CREATED))
    draft.shipment(2, pending, item_indexes=(1,))
    return draft


def lost_shipment(rng, number, pool):
    return _simple(rng, number, pool, _price(rng), TrackingStatus.LOST)


def returned_shipment(rng, number, pool):
    return _simple(rng, number, pool, _price(rng), TrackingStatus.RETURNED_TO_SENDER)


def partial_refund(rng, number, pool):
    price = _price(rng, 40, 400)
    prior = rng.randrange(10, price // 50 - 10) * 50
    upgrade = rng.randrange(5, 30) * 50
    if upgrade == price:
        upgrade += 50
    draft = _Draft(rng, number, pool, prices=(price,), extra_charge=upgrade)
    draft.builder.payment(1, price)
    draft.builder.payment(2, upgrade)
    draft.shipment(1, TrackingStatus.LOST)
    draft.refund(1, 1, prior, TransferStatus.COMPLETED)
    draft.refund(2, 2, upgrade, TransferStatus.COMPLETED)
    draft.scenario.amounts.update(price=price, prior=prior)
    return draft


def pending_refund(rng, number, pool):
    price = _price(rng)
    draft = _simple(rng, number, pool, price, TrackingStatus.LOST)
    draft.refund(1, 1, price, TransferStatus.PENDING)
    return draft


def already_refunded(rng, number, pool):
    price = _price(rng)
    final = rng.choice((TrackingStatus.LOST, TrackingStatus.RETURNED_TO_SENDER))
    draft = _simple(rng, number, pool, price, final)
    draft.refund(1, 1, price, TransferStatus.COMPLETED)
    return draft


def _duplicate(rng, number, pool, *, authorised: bool):
    price = _price(rng)
    draft = _Draft(rng, number, pool, prices=(price,), reason=DisputeReason.DUPLICATE_CHARGE)
    if authorised:
        draft.builder.payment(2, price, kind=PaymentKind.AUTHORIZATION)
        draft.builder.payment(1, price, related=2)
    else:
        draft.builder.payment(2, price)
        draft.builder.payment(1, price)
    draft.shipment(1, TrackingStatus.DELIVERED)
    draft.scenario.amounts.update(price=price)
    return draft


def authorisation_plus_capture(rng, number, pool):
    return _duplicate(rng, number, pool, authorised=True)


def two_captures(rng, number, pool):
    return _duplicate(rng, number, pool, authorised=False)


def wrong_order_document(rng, number, pool):
    return _simple(rng, number, pool, _price(rng), TrackingStatus.LABEL_CREATED)


def missing_evidence(rng, number, pool):
    price = _price(rng)
    draft = _Draft(rng, number, pool, prices=(price,))
    draft.builder.payment(1, price)
    return draft


def quality_complaint(rng, number, pool):
    return _simple(
        rng,
        number,
        pool,
        _price(rng),
        TrackingStatus.DELIVERED,
        reason=DisputeReason.NOT_AS_DESCRIBED,
    )


_CONSTRUCTORS: dict[str, Callable[[random.Random, int, str], _Draft]] = {
    f.__name__: f
    for f in (
        delivery_confirmed,
        unsigned_high_value,
        legacy_policy,
        address_mismatch,
        split_shipment,
        lost_shipment,
        returned_shipment,
        partial_refund,
        pending_refund,
        already_refunded,
        authorisation_plus_capture,
        two_captures,
        wrong_order_document,
        missing_evidence,
        quality_complaint,
    )
}
FAMILIES = tuple(_CONSTRUCTORS)


def build_scenario(
    family: str, number: int, *, seed: int, pool: str, modifiers: frozenset[str] = frozenset()
) -> Scenario:
    """Build one case. Depends only on its arguments, not on other cases."""
    if pool not in POOL_NAMES or not modifiers <= set(MODIFIERS):
        raise ValueError(f"unknown pool or modifier: {pool!r}, {sorted(modifiers)}")
    rng = random.Random(f"{GENERATOR_VERSION}:{seed}:{number}")
    scenario = _CONSTRUCTORS[family](rng, number, pool).finish(modifiers)
    scenario.amounts.setdefault("disputed", scenario.bundle.case.disputed_amount_minor)
    return scenario
