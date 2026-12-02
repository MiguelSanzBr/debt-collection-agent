from decimal import ROUND_HALF_UP, Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from collector.domain.installments import no_interest, price_table, schedule_for
from collector.domain.money import Money


def test_price_table_known_value():
    # PMT = 1000 * 0.0199 / (1 - 1.0199**-12) = 94.5015...
    # exact total 12 * 94.5015... = 1134.02; the last installment absorbs the rounding
    expected = [Money.of("94.50")] * 11 + [Money.of("94.52")]
    assert price_table(Money.of("1000"), 12, Decimal("0.0199")) == expected


def test_no_interest_is_split():
    assert no_interest(Money(1000), 3) == Money(1000).split(3)


def test_schedule_for_zero_rate_is_no_interest():
    assert schedule_for(Decimal("0")) is no_interest
    assert schedule_for(Decimal("0.0199"))(Money.of("1000"), 12)[-1] == Money.of("94.52")


@given(st.integers(1, 10**9), st.integers(1, 48), st.decimals("0.001", "0.1", places=4))
def test_r17_price_total_is_sum_of_installments(cents, n, rate):
    parts = price_table(Money(cents), n, rate)
    pmt = Decimal(cents) * rate / (1 - (1 + rate) ** -n)
    total = Money(int((pmt * n).quantize(Decimal(1), rounding=ROUND_HALF_UP)))
    assert len(parts) == n and sum(parts, Money(0)) == total


@pytest.mark.parametrize("n", [0, -1])
def test_no_interest_rejects_n_below_one(n):
    with pytest.raises(ValueError):
        no_interest(Money(1000), n)


@pytest.mark.parametrize("n", [0, -1])
def test_price_table_rejects_n_below_one(n):
    with pytest.raises(ValueError):
        price_table(Money(1000), n, Decimal("0.01"))


@pytest.mark.parametrize("rate", [Decimal("0"), Decimal("-0.01")])
def test_price_table_rejects_non_positive_rate(rate):
    with pytest.raises(ValueError):
        price_table(Money(1000), 3, rate)
