from datetime import date
from pathlib import Path

import pytest

from collector.domain.agreements import is_breached, on_down_payment
from collector.domain.policy import load_policy

POLICY = load_policy(Path(__file__).parents[2] / "policies" / "retail" / "0001.yaml")
TODAY = date(2026, 12, 1)


def test_r21_breach_after_30_days_late():
    due = [date(2026, 11, 1)]  # exatos 30 dias
    assert is_breached(due, [False], TODAY, POLICY)
    assert not is_breached([date(2026, 11, 2)], [False], TODAY, POLICY)  # 29 dias


def test_paid_or_future_installments_never_breach():
    due = [date(2026, 1, 1), date(2027, 1, 1)]
    assert not is_breached(due, [True, False], TODAY, POLICY)
    assert not is_breached([], [], TODAY, POLICY)


def test_length_mismatch_raises():
    with pytest.raises(ValueError):
        is_breached([TODAY], [], TODAY, POLICY)


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ("awaiting_down_payment", "active"),
        ("active", "active"),
        ("paid", None),
        ("broken", None),
    ],
)
def test_on_down_payment(status: str, expected: str | None) -> None:
    assert on_down_payment(status) == expected
