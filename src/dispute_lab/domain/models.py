"""Typed records of the simulated environment. All data is synthetic."""

from __future__ import annotations

from datetime import date
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class Record(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class CaseState(StrEnum):
    OPEN = "OPEN"
    INVESTIGATING = "INVESTIGATING"
    WAITING_FOR_EVIDENCE = "WAITING_FOR_EVIDENCE"
    READY_FOR_REVIEW = "READY_FOR_REVIEW"
    ESCALATED = "ESCALATED"
    RESOLVED = "RESOLVED"


class DisputeReason(StrEnum):
    ITEM_NOT_RECEIVED = "ITEM_NOT_RECEIVED"
    DUPLICATE_CHARGE = "DUPLICATE_CHARGE"
    NOT_AS_DESCRIBED = "NOT_AS_DESCRIBED"


class ActionType(StrEnum):
    CONTEST = "CONTEST"
    REFUND = "REFUND"
    SUBMIT_REFUND_PROOF = "SUBMIT_REFUND_PROOF"
    REQUEST_EVIDENCE = "REQUEST_EVIDENCE"
    ESCALATE = "ESCALATE"


class EvidenceType(StrEnum):
    TRACKING = "TRACKING"
    PROOF_OF_DELIVERY = "PROOF_OF_DELIVERY"
    REFUND_STATUS = "REFUND_STATUS"


class PaymentKind(StrEnum):
    AUTHORIZATION = "AUTHORIZATION"
    CAPTURE = "CAPTURE"


class TransferStatus(StrEnum):
    COMPLETED = "COMPLETED"
    PENDING = "PENDING"
    FAILED = "FAILED"


class TrackingStatus(StrEnum):
    LABEL_CREATED = "LABEL_CREATED"
    IN_TRANSIT = "IN_TRANSIT"
    DELIVERED = "DELIVERED"
    LOST = "LOST"
    RETURNED_TO_SENDER = "RETURNED_TO_SENDER"


class Case(Record):
    case_id: str
    tenant_id: str
    reason: DisputeReason
    order_id: str
    transaction_id: str
    disputed_amount_minor: int = Field(ge=0)
    currency: str
    opened_on: date


class Address(Record):
    line1: str
    city: str
    postcode: str


class OrderItem(Record):
    item_id: str
    description: str
    quantity: int = Field(gt=0)
    unit_price_minor: int = Field(ge=0)


class Order(Record):
    order_id: str
    tenant_id: str
    customer_id: str
    customer_name: str
    shipping_address: Address
    items: tuple[OrderItem, ...]
    total_minor: int = Field(ge=0)
    currency: str
    placed_on: date
    transaction_ids: tuple[str, ...]


class Payment(Record):
    transaction_id: str
    tenant_id: str
    order_id: str
    kind: PaymentKind
    status: TransferStatus
    amount_minor: int = Field(ge=0)
    currency: str
    created_on: date
    related_transaction_id: str | None = None


class Shipment(Record):
    shipment_id: str
    tenant_id: str
    order_id: str
    item_ids: tuple[str, ...]
    carrier: str
    tracking_number: str


class TrackingEvent(Record):
    event_id: str
    tenant_id: str
    shipment_id: str
    status: TrackingStatus
    observed_on: date
    delivery_postcode: str | None = None
    signed_by: str | None = None


class Refund(Record):
    refund_id: str
    tenant_id: str
    transaction_id: str
    item_ids: tuple[str, ...] = ()
    amount_minor: int = Field(ge=0)
    currency: str
    status: TransferStatus
    created_on: date
    idempotency_key: str | None = None


class EvidenceDocument(Record):
    """A message or file supplied by a party. Its text is untrusted data."""

    evidence_id: str
    tenant_id: str
    case_id: str
    source_type: str
    order_ref: str | None
    created_on: date
    title: str
    text: str = Field(max_length=4000)


class PolicyClause(Record):
    clause_id: str
    version: str
    topic: str
    text: str
