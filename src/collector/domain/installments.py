from collections.abc import Callable
from decimal import Decimal
from functools import partial

from collector.domain.money import Money

Schedule = Callable[[Money, int], list[Money]]


def no_interest(principal: Money, n: int) -> list[Money]:
    return principal.split(n)


def price_table(principal: Money, n: int, rate: Decimal) -> list[Money]:
    """Tabela Price: n equal installments PMT = P*i / (1 - (1+i)^-n), rounded to cents."""
    pmt = Decimal(principal.cents) * rate / (1 - (1 + rate) ** -n)
    return [Money(int(pmt.to_integral_value()))] * n


def schedule_for(rate: Decimal) -> Schedule:
    return no_interest if rate == 0 else partial(price_table, rate=rate)
