from datetime import date

import pytest

from dispute_lab.domain import policy
from dispute_lab.domain.money import MoneyError, format_minor, parse_amount, require_minor


def test_parse_and_format_exact_amounts():
    assert parse_amount("75.00") == 7500
    assert parse_amount("0.1") == 10
    assert format_minor(123456) == "USD 1,234.56"


@pytest.mark.parametrize("bad", ["0.001", "-1", "abc", "NaN", 1.5])
def test_parse_rejects_inexact_or_invalid(bad):
    with pytest.raises(MoneyError):
        parse_amount(bad)


@pytest.mark.parametrize("bad", [1.0, True, -1, "5"])
def test_minor_units_must_be_non_negative_integers(bad):
    with pytest.raises(MoneyError):
        require_minor(bad)


def test_partial_refund_ignores_refunds_on_other_payments(env):
    case = env.case("CASE-1004")
    payments = env.records("CASE-1004", "payment")
    disputed = next(p for p in payments if p.transaction_id == case.transaction_id)
    refunds = env.records("CASE-1004", "refund")
    assert len(refunds) == 2
    breakdown = policy.amount_breakdown(case, disputed, refunds)
    assert (breakdown.completed_refunds_minor, breakdown.remaining_minor) == (4500, 7500)


def test_pending_refunds_reserve_the_amount(env):
    case = env.case("CASE-1005")
    disputed = env.records("CASE-1005", "payment")[0]
    breakdown = policy.amount_breakdown(case, disputed, env.records("CASE-1005", "refund"))
    assert (breakdown.pending_refunds_minor, breakdown.remaining_minor) == (7000, 0)


def test_policy_version_follows_capture_date():
    assert policy.version_for(date(2026, 6, 30)).version == "LP1"
    assert policy.version_for(date(2026, 7, 1)).version == "LP2"
    with pytest.raises(ValueError):
        policy.version_for(date(2024, 1, 1))


@pytest.mark.parametrize(("case_id", "version"), [("CASE-1009", "LP2"), ("CASE-1010", "LP1")])
def test_retrieval_returns_only_the_applicable_version(open_case, case_id, version):
    session = open_case(case_id, read=False)
    result = session.call("retrieve_policy", {"case_id": case_id, "topic": "signature delivery"})["result"]
    assert result["policy_version"] == version
    assert result["clauses"] and all(c["version"] == version for c in result["clauses"])
