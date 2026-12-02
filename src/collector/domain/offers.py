from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from collector.domain.clock import BUSINESS_TZ
from collector.domain.money import Money
from collector.domain.policy import DelayBand, Policy


@dataclass(frozen=True)
class DebtQuote:
    debt_id: str
    principal: Money
    balance: Money
    days_late: int


@dataclass(frozen=True)
class Option:
    id: str
    kind: Literal["cash", "installments"]
    step: int
    discount: Decimal
    total: Money
    down_payment: Money
    installments: tuple[Money, ...]


def band_for(days_late: int, policy: Policy) -> DelayBand:
    for band in policy.bands:
        if band.min_days <= days_late and (band.max_days is None or days_late <= band.max_days):
            return band
    raise ValueError(f"days_late {days_late} below the first delay band")


def _rate(band: DelayBand, kind: str, step: int) -> Decimal:
    steps = band.cash_steps if kind == "cash" else band.installment_steps
    return steps[min(step, len(steps) - 1)]  # the floor step exists only in cash


def total_for(quotes: list[DebtQuote], kind: str, step: int, policy: Policy) -> Money:
    parts = [q.balance.times(1 - _rate(band_for(q.days_late, policy), kind, step)) for q in quotes]
    return sum(parts, Money(0))


def _discount(total: Money, quotes: list[DebtQuote]) -> Decimal:
    return 1 - Decimal(total.cents) / Decimal(sum(q.balance.cents for q in quotes))


def _check_quotes(quotes: list[DebtQuote]) -> None:
    if not sum(q.balance.cents for q in quotes):
        raise ValueError("no quotes")


def _check_step(step: int, policy: Policy) -> int:
    last = len(policy.bands[0].cash_steps) - 1
    if not 0 <= step <= last:
        raise ValueError(f"step {step} outside 0..{last}")
    return last


def next_step(step: int, policy: Policy) -> int | None:
    return step + 1 if step < _check_step(step, policy) else None


def build_options(
    quotes: list[DebtQuote],
    step: int,
    policy: Policy,
    *,
    monthly_amount: Money | None = None,
    down_payment: Money | None = None,
    installments: int | None = None,
    extended: bool = False,
) -> tuple[list[Option], list[str]]:
    _check_step(step, policy)
    _check_quotes(quotes)
    cash_total = total_for(quotes, "cash", step, policy)
    cash = Option(
        f"cash:{step}", "cash", step, _discount(cash_total, quotes), cash_total, cash_total, ()
    )
    options = [cash]
    total = total_for(quotes, "installments", step, policy)
    discount = _discount(total, quotes)
    down = min(max(total.times(policy.min_down_payment), down_payment or Money(0)), total)
    limit = policy.extended_max_installments if extended else policy.max_installments
    if installments is not None and not 1 <= installments <= limit:
        return options, ["installments_out_of_range"]
    counts = [installments] if installments is not None else policy.default_installment_counts
    if monthly_amount is not None:
        counts = list(range(1, limit + 1))

    found = False
    for n in counts:
        parts = (total - down).split(n)
        fits = min(parts) >= Money.of(policy.min_installment)
        if monthly_amount is not None:
            fits = fits and max(parts) <= monthly_amount
        if fits:
            found = True
            options.append(
                Option(
                    f"inst:{step}:{n}", "installments", step, discount, total, down, tuple(parts)
                )
            )
            if monthly_amount is not None:
                break
    exact = found
    if not found and installments is None and (down_payment, monthly_amount) != (None, None):
        # nothing matches the debtor's numbers (a big down payment, a monthly amount below the
        # minimum installment): the most installments that fit is the closest plan
        for n in range(limit, 0, -1):
            parts = (total - down).split(n)
            if min(parts) >= Money.of(policy.min_installment):
                found = True
                options.append(
                    Option(
                        f"inst:{step}:{n}",
                        "installments",
                        step,
                        discount,
                        total,
                        down,
                        tuple(parts),
                    )
                )
                break
    if exact or (found and monthly_amount is None):
        return options, []
    return options, ["monthly_amount_too_low" if monthly_amount else "installments_not_allowed"]


def validate(option: Option, quotes: list[DebtQuote], policy: Policy, extended: bool) -> list[str]:
    _check_quotes(quotes)
    if not 0 <= option.step < len(policy.bands[0].cash_steps):
        return ["step_out_of_range"]
    reasons = []
    floor_total = total_for(quotes, option.kind, option.step, policy)
    if option.total < floor_total or option.discount > _discount(floor_total, quotes):
        reasons.append("discount_above_policy")
    if option.down_payment + sum(option.installments, Money(0)) != option.total:
        reasons.append("sum_mismatch")
    if option.kind == "cash":
        if option.installments or option.down_payment != option.total:
            reasons.append("cash_not_in_full")
    else:
        if not option.installments:
            reasons.append("installments_empty")
        if option.down_payment > option.total:
            reasons.append("down_payment_above_total")
        limit = policy.extended_max_installments if extended else policy.max_installments
        if len(option.installments) > limit:
            reasons.append("too_many_installments")
        if any(i < Money.of(policy.min_installment) for i in option.installments):
            reasons.append("installment_below_min")
        if option.down_payment < option.total.times(policy.min_down_payment):
            reasons.append("down_payment_below_min")
    return reasons


def installments_text(o: Option) -> str:
    first, last, n = o.installments[0], o.installments[-1], len(o.installments)
    if first == last:
        return f"{n}x de {first}"
    return f"{n}x ({n - 1} de {first} e a última de {last})"  # split puts the remainder last


def discount_pct(option: Option) -> str:
    pct = (option.discount * 100).quantize(Decimal("0.01")).normalize()
    return f"{pct:f}".replace(".", ",")  # PT-BR decimal comma, like the amounts


def summary(
    option: Option,
    quotes: list[DebtQuote],
    first_due: date,
    expires_at: datetime,
    with_validity: bool = True,
) -> str:
    lines = [
        f"Valor original: {sum((q.principal for q in quotes), Money(0))}",
        f"Valor atualizado: {sum((q.balance for q in quotes), Money(0))}",
        f"Desconto: {discount_pct(option)}%",
    ]
    if option.installments:
        lines += [
            f"Entrada: {option.down_payment}",
            installments_text(option),
            f"Primeiro vencimento: {first_due:%d/%m/%Y}",
        ]
    lines.append(f"Total: {option.total}")
    if with_validity:  # a confirmed agreement no longer has a proposal deadline
        lines.append(f"Válida até: {expires_at.astimezone(BUSINESS_TZ):%d/%m/%Y %H:%M}")
    lines += [
        "O acordo é um reconhecimento da dívida.",
        "Se houver negativação, a baixa é feita em até 5 dias úteis após a quitação.",
    ]
    return "\n".join(lines)
