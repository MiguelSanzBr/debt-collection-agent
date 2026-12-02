from datetime import date, datetime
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
