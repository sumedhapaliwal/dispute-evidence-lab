"""Query wording for each information need, built only from observable facts."""

from __future__ import annotations

NEEDS = ("confirmation", "dispatch", "grievance", "refund_note")
_GRIEVANCE = {
    "ITEM_NOT_RECEIVED": "customer says the {item} never arrived",
    "DUPLICATE_CHARGE": "customer says they were charged more than once for the {item}",
    "NOT_AS_DESCRIBED": "customer describes a fault with the {item}",
}


def confirmation(tracking: str, order_id: str, postcode: str) -> str:
    return f"carrier delivery confirmation for parcel {tracking} on order {order_id} to {postcode}"


def dispatch(tracking: str, item: str) -> str:
    return f"merchant record of sending the {item} in parcel {tracking}"


def grievance(reason: str, item: str) -> str:
    return _GRIEVANCE[reason].format(item=item)


def refund_note(transaction_id: str, item: str) -> str:
    return f"money refunded to the buyer on payment {transaction_id} for the {item}"
