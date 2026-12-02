from decimal import Decimal

from hypothesis import given
from hypothesis import strategies as st

from collector.domain.money import Money


@given(st.integers(0, 10**9), st.integers(1, 48))
def test_r17_split_sums_back(cents, n):
    parts = Money(cents).split(n)
    assert sum(p.cents for p in parts) == cents and len(parts) == n


def test_money_format_brl():
    assert str(Money.of("1234.5")) == "R$ 1.234,50"


def test_money_times_rounds_half_up():
    assert Money.of("0.05").times(Decimal("0.5")) == Money(3)


def test_money_add_sub_order():
    assert Money(150) + Money(50) == Money(200)
    assert Money(150) - Money(50) == Money(100)
    assert Money(1) < Money(2)


def test_split_puts_remainder_on_last():
    assert Money(10).split(3) == [Money(3), Money(3), Money(4)]


def test_negative_money_format():
    assert str(Money(-150)) == "R$ -1,50"
