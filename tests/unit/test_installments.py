from decimal import Decimal

from hypothesis import given
from hypothesis import strategies as st

from collector.domain.installments import no_interest, price_table, schedule_for
from collector.domain.money import Money


def test_price_table_known_value():
    # PMT = 1000 * 0.0199 / (1 - 1.0199**-12) = 94.5015...
    assert price_table(Money.of("1000"), 12, Decimal("0.0199")) == [Money.of("94.50")] * 12


def test_no_interest_is_split():
    assert no_interest(Money(1000), 3) == Money(1000).split(3)


def test_schedule_for_zero_rate_is_no_interest():
    assert schedule_for(Decimal("0")) is no_interest
    assert schedule_for(Decimal("0.0199"))(Money.of("1000"), 12) == [Money.of("94.50")] * 12


@given(st.integers(1, 10**9), st.integers(1, 48), st.decimals("0.001", "0.1", places=4))
def test_r17_price_total_is_sum_of_installments(cents, n, rate):
    parts = price_table(Money(cents), n, rate)
    total = sum(parts, Money(0))
    assert len(parts) == n and total == Money(parts[0].cents * n)
