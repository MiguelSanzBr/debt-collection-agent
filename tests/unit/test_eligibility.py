from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import pytest

from collector.domain.clock import BUSINESS_TZ
from collector.domain.eligibility import (
    contact_reasons,
    debt_reasons,
    opening_reasons,
    updated_balance,
)
from collector.domain.money import Money
from collector.domain.policy import load_policy

POLICY = load_policy(Path(__file__).parents[2] / "policies" / "retail" / "0001.yaml")


def at(day: str, hm: str) -> datetime:
    return datetime.fromisoformat(f"{day}T{hm}").replace(tzinfo=BUSINESS_TZ)


def test_updated_balance_example():
    assert updated_balance(Money.of("1000"), 400, POLICY) == Money.of("1153.33")


def test_r1_one_calendar_year():
    due = date(2025, 12, 2)
    assert debt_reasons(due, date(2026, 12, 1), POLICY) == ["below_min_delay"]
    assert debt_reasons(due, date(2026, 12, 2), POLICY) == []


def test_r2_prescribed_after_five_calendar_years():
    due = date(2021, 12, 2)
    assert debt_reasons(due, date(2026, 12, 2), POLICY) == ["prescribed"]
    assert debt_reasons(due, date(2026, 12, 1), POLICY) == []
    off = POLICY.model_copy(update={"block_prescribed": False})
    assert debt_reasons(due, date(2026, 12, 2), off) == []


def test_r2_only_prescribed_blocks_opening():
    reasons = opening_reasons([date(2021, 12, 2)], False, at("2026-12-02", "10:00"), POLICY)
    assert reasons == ["no_eligible_debt"]


def test_opening_ok_with_one_eligible_debt():
    dues = [date(2021, 12, 2), date(2024, 1, 10)]
    assert opening_reasons(dues, False, at("2026-12-02", "10:00"), POLICY) == []
    assert opening_reasons([], False, at("2026-12-02", "10:00"), POLICY) == ["no_eligible_debt"]


@pytest.mark.parametrize(
    ("day", "hm", "expected"),
    [
        ("2026-12-04", "19:30", []),
        ("2026-12-04", "20:00", ["outside_contact_window"]),
        ("2026-12-04", "20:30", ["outside_contact_window"]),
        ("2026-12-04", "07:59", ["outside_contact_window"]),
        ("2026-12-05", "13:00", []),
        ("2026-12-05", "14:00", ["outside_contact_window"]),
        ("2026-12-06", "10:00", ["outside_contact_window"]),
        ("2026-12-25", "10:00", ["outside_contact_window"]),
    ],
)
def test_r3_contact_window_in_business_tz(day, hm, expected):
    assert contact_reasons(at(day, hm), False, POLICY) == expected


def test_r4_opt_out_blocks():
    assert contact_reasons(at("2026-12-04", "10:00"), True, POLICY) == ["opt_out"]


def test_updated_balance_rounds_once():
    # R$ 1,01 por 44 dias: 101 + 2,02 + 1,4813... = 104,5013... centavos -> 105.
    # Arredondar multa (2) e juros (1) separadamente daria 104.
    exact = Decimal(101) * (1 + Decimal("0.02") + Decimal("0.01") * 44 / 30)
    assert updated_balance(Money.of("1.01"), 44, POLICY) == Money(
        int(exact.to_integral_value(ROUND_HALF_UP))
    )
    assert updated_balance(Money.of("1.01"), 44, POLICY) == Money(105)


def test_contact_window_converts_utc_to_business_tz():
    # sexta 2026-12-04: 22:30 UTC = 19:30 BRT (abre); 23:30 UTC = 20:30 BRT (fecha)
    open_ = datetime(2026, 12, 4, 22, 30, tzinfo=UTC)
    closed = datetime(2026, 12, 4, 23, 30, tzinfo=UTC)
    assert contact_reasons(open_, False, POLICY) == []
    assert contact_reasons(closed, False, POLICY) == ["outside_contact_window"]
    dues = [date(2024, 1, 1)]
    assert opening_reasons(dues, False, open_, POLICY) == []
    assert "outside_contact_window" in opening_reasons(dues, False, closed, POLICY)


def test_naive_datetime_rejected():
    naive = datetime(2026, 12, 4, 10, 0)
    with pytest.raises(ValueError):
        contact_reasons(naive, False, POLICY)
    with pytest.raises(ValueError):
        opening_reasons([date(2024, 1, 1)], False, naive, POLICY)
