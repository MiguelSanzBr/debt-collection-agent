from collections.abc import Callable
from decimal import ROUND_HALF_UP, Decimal
from functools import partial

from collector.domain.money import Money

Schedule = Callable[[Money, int], list[Money]]


def no_interest(principal: Money, n: int) -> list[Money]:
    return principal.split(n)


def price_table(principal: Money, n: int, rate: Decimal) -> list[Money]:
    """Tabela Price: PMT = P*i / (1 - (1+i)^-n); the last installment absorbs the rounding."""
    pmt = Decimal(principal.cents) * rate / (1 - (1 + rate) ** -n)
    each = Money(int(pmt.quantize(Decimal(1), rounding=ROUND_HALF_UP)))
    total = Money(int((pmt * n).quantize(Decimal(1), rounding=ROUND_HALF_UP)))
    return [each] * (n - 1) + [Money(total.cents - each.cents * (n - 1))]


def schedule_for(rate: Decimal) -> Schedule:
    return no_interest if rate == 0 else partial(price_table, rate=rate)
