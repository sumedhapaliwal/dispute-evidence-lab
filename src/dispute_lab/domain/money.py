"""Money as integer minor units. The simulation supports a single currency."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation

CURRENCY = "USD"
_MINOR_PER_MAJOR = 100


class MoneyError(ValueError):
    pass


def require_minor(value: object) -> int:
    """Return ``value`` if it is a non-negative integer number of minor units."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise MoneyError(f"amounts must be integer minor units, got {type(value).__name__}")
    if value < 0:
        raise MoneyError("amounts must not be negative")
    return value


def parse_amount(text: str) -> int:
    """Parse a decimal string such as ``"75.00"`` into minor units."""
    if not isinstance(text, str):
        raise MoneyError("parse_amount expects a string; binary floats are not accepted")
    try:
        value = Decimal(text.strip())
    except InvalidOperation as exc:
        raise MoneyError(f"not a decimal amount: {text!r}") from exc
    if not value.is_finite() or value < 0:
        raise MoneyError(f"amount must be a finite non-negative number: {text!r}")
    minor = value * _MINOR_PER_MAJOR
    if minor != minor.to_integral_value():
        raise MoneyError(f"more than two decimal places: {text!r}")
    return int(minor)


def format_minor(minor: int, currency: str = CURRENCY) -> str:
    sign = "-" if minor < 0 else ""
    major, cents = divmod(abs(minor), _MINOR_PER_MAJOR)
    return f"{currency} {sign}{major:,}.{cents:02d}"
