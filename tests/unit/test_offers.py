import re
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
import yaml
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from collector.domain.clock import BUSINESS_TZ
from collector.domain.money import Money
from collector.domain.offers import (
    DebtQuote,
    band_for,
    build_options,
    installments_text,
    next_step,
    summary,
    validate,
)
from collector.domain.policy import Policy, load_policy

_AMOUNTS = re.compile(r"R\$ ([\d.]+,\d{2})")
POLICY_PATH = Path(__file__).parents[2] / "policies" / "retail" / "0001.yaml"
P = load_policy(POLICY_PATH)


def q(balance: str, days: int, debt_id: str = "d1") -> DebtQuote:
    return DebtQuote(debt_id, Money.of("1500"), Money.of(balance), days)


def by_id(options):
    return {o.id: o for o in options}


def test_r13a_each_debt_uses_its_own_band():
    options, _ = build_options([q("1000", 400, "a"), q("1000", 800, "b")], 0, P)
    assert by_id(options)["cash:0"].total == Money.of("1650.00")


def test_band_below_first_raises():
    with pytest.raises(ValueError):
        band_for(10, P)


def test_r14_next_offer_never_below_floor():
    assert next_step(2, P) == 3
    assert next_step(3, P) is None


def test_r14_floor_is_cash_only():
    options, _ = build_options([q("1000", 400)], 3, P)
    opts = by_id(options)
    assert opts["cash:3"].discount == Decimal("0.4")
    assert opts["inst:3:6"].discount == Decimal("0.25")


def test_r15_fits_monthly_amount():
    options, missing = build_options([q("2000", 400)], 0, P, monthly_amount=Money.of("200"))
    assert missing == []
    opt = by_id(options)["inst:0:9"]
    assert opt.installments == (Money.of("190.00"),) * 9
    assert opt.down_payment == Money.of("190.00")
    assert [o.kind for o in options] == ["cash", "installments"]


def test_r15_too_low_monthly_amount():
    options, missing = build_options([q("2000", 400)], 0, P, monthly_amount=Money.of("10"))
    assert [o.kind for o in options] == ["cash", "installments"]  # plus the closest plan
    assert len(options[1].installments) == P.max_installments
    assert missing == ["monthly_amount_too_low"]


def test_default_counts_filtered_by_min_installment():
    options, missing = build_options([q("1000", 400)], 0, P)
    assert [o.id for o in options] == ["cash:0", "inst:0:6", "inst:0:12"]
    assert all(min(o.installments) >= Money.of(P.min_installment) for o in options[1:])
    assert missing == []


def test_requested_installments_and_down_payment():
    options, _ = build_options(
        [q("2000", 400)], 0, P, installments=12, down_payment=Money.of("500")
    )
    opt = by_id(options)["inst:0:12"]
    assert opt.down_payment == Money.of("500")
    assert len(opt.installments) == 12
    assert [o.kind for o in options] == ["cash", "installments"]


def test_requested_installments_not_allowed():
    options, missing = build_options([q("2000", 400)], 0, P, installments=30)
    assert [o.kind for o in options] == ["cash"]
    assert missing == ["installments_out_of_range"]


def test_r12_extended_allows_more_installments():
    quotes = [q("20000", 400)]
    _, missing = build_options(quotes, 0, P, installments=30)
    assert missing == ["installments_out_of_range"]
    options, missing = build_options(quotes, 0, P, installments=30, extended=True)
    assert missing == []
    assert "inst:0:30" in by_id(options)


def test_r16_validate_rejects_forged_options():
    quotes = [q("2000", 400)]
    options, _ = build_options(quotes, 0, P, installments=6)
    cash, inst = options
    assert validate(cash, quotes, P, False) == []
    assert validate(inst, quotes, P, False) == []
    assert validate(replace(cash, discount=Decimal("0.9")), quotes, P, False) == [
        "discount_above_policy"
    ]
    cheap = replace(cash, total=Money.of("200"), down_payment=Money.of("200"))
    assert "discount_above_policy" in validate(cheap, quotes, P, False)
    tiny = replace(inst, installments=(Money.of("10"),) * 6)
    assert "installment_below_min" in validate(tiny, quotes, P, False)
    many = replace(inst, installments=(Money.of("60"),) * 30)
    assert "too_many_installments" in validate(many, quotes, P, False)
    assert "too_many_installments" not in validate(many, quotes, P, True)
    low_down = replace(inst, down_payment=Money.of("1"))
    assert "down_payment_below_min" in validate(low_down, quotes, P, False)
    assert "sum_mismatch" in validate(low_down, quotes, P, False)


def test_r11_summary_lists_every_item():
    quotes = [q("2000", 400)]
    options, _ = build_options(quotes, 0, P, installments=9)
    inst = options[1]
    first_due = date(2026, 12, 10)
    expires = datetime(2026, 12, 3, 14, 30, tzinfo=BUSINESS_TZ)
    lines = summary(inst, quotes, first_due, expires).splitlines()
    assert lines[0] == "Valor original: R$ 1.500,00"
    assert lines[1] == "Valor atualizado: R$ 2.000,00"
    assert "Desconto: 5%" in lines
    assert "Entrada: R$ 190,00" in lines
    assert "9x de R$ 190,00" in lines
    assert "Primeiro vencimento: 10/12/2026" in lines
    assert "Total: R$ 1.900,00" in lines
    assert "Válida até: 03/12/2026 14:30" in lines
    assert lines[-2:] == [
        "O acordo é um reconhecimento da dívida.",
        "Se houver negativação, a baixa é feita em até 5 dias úteis após a quitação.",
    ]


def test_summary_fractional_discount_uses_decimal_comma():
    quotes = [q("2000", 400)]
    options, _ = build_options(quotes, 0, P)
    option = replace(options[0], discount=Decimal("0.21186"))
    expires = datetime(2026, 12, 3, 14, 30, tzinfo=BUSINESS_TZ)
    lines = summary(option, quotes, date(2026, 12, 10), expires).splitlines()
    assert "Desconto: 21,19%" in lines


def test_summary_cash_has_no_installment_lines():
    quotes = [q("1000", 400)]
    cash = build_options(quotes, 0, P)[0][0]
    text = summary(
        cash, quotes, date(2026, 12, 10), datetime(2026, 12, 3, 9, 0, tzinfo=BUSINESS_TZ)
    )
    assert "Total: R$ 900,00" in text
    assert "Primeiro vencimento" not in text and " de R$" not in text


@given(
    balances=st.lists(st.integers(min_value=100, max_value=10_000_000), min_size=1, max_size=4),
    step=st.integers(min_value=0, max_value=3),
    days=st.sampled_from([400, 800, 1200]),
)
def test_r17_option_sums_to_total(balances, step, days):
    quotes = [DebtQuote(f"d{i}", Money(b), Money(b), days) for i, b in enumerate(balances)]
    options, _ = build_options(quotes, step, P)
    for o in options:
        assert o.down_payment + sum(o.installments, Money(0)) == o.total
        assert validate(o, quotes, P, False) == []


def test_bands_must_have_same_step_count():
    data = yaml.safe_load(POLICY_PATH.read_text(encoding="utf-8"))
    data["bands"][0]["cash_steps"] = ["0.1", "0.2"]
    data["bands"][0]["installment_steps"] = ["0.05"]
    with pytest.raises(ValidationError):
        Policy.model_validate(data)


def test_requested_installments_below_min_installment():
    options, missing = build_options([q("1000", 400)], 0, P, installments=24)
    assert [o.kind for o in options] == ["cash"]
    assert missing == ["installments_not_allowed"]


@pytest.mark.parametrize("n", [0, -1, 10**9])
def test_installments_out_of_range_never_splits(n):
    options, missing = build_options([q("2000", 400)], 0, P, installments=n)
    assert [o.kind for o in options] == ["cash"]
    assert missing == ["installments_out_of_range"]


@pytest.mark.parametrize("step", [-1, 4, 9])
def test_step_out_of_range_rejected(step):
    with pytest.raises(ValueError):
        build_options([q("1000", 400)], step, P)
    with pytest.raises(ValueError):
        next_step(step, P)


def test_validate_rejects_forged_cash_and_installments_shapes():
    quotes = [q("2000", 400)]
    cash, inst = build_options(quotes, 0, P, installments=6)[0]
    split = replace(
        cash, down_payment=Money.of("100"), installments=(cash.total - Money.of("100"),)
    )
    assert validate(split, quotes, P, False) == ["cash_not_in_full"]
    tiny = replace(cash, down_payment=Money(0), installments=(Money(1),) * cash.total.cents)
    assert validate(tiny, quotes, P, False) == ["cash_not_in_full"]
    empty = replace(inst, down_payment=inst.total, installments=())
    assert validate(empty, quotes, P, False) == ["installments_empty"]
    above = replace(inst, down_payment=inst.total + Money(100), installments=(Money(-100),))
    assert "down_payment_above_total" in validate(above, quotes, P, False)


@pytest.mark.parametrize("step", [-1, 4])
def test_validate_rejects_forged_step_out_of_range(step):
    quotes = [q("1000", 400)]
    cash = build_options(quotes, 3, P)[0][0]
    forged = replace(cash, step=step)
    assert "step_out_of_range" in validate(forged, quotes, P, False)


def test_summary_prints_business_wall_time_for_utc_expiry():
    quotes = [q("1000", 400)]
    cash = build_options(quotes, 0, P)[0][0]
    text = summary(cash, quotes, date(2026, 12, 10), datetime(2026, 12, 3, 17, 30, tzinfo=UTC))
    assert "Válida até: 03/12/2026 14:30" in text


def test_summary_can_leave_out_the_validity():
    quotes = [q("1000", 400)]
    cash = build_options(quotes, 0, P)[0][0]
    at = datetime(2026, 12, 3, 17, 30, tzinfo=UTC)
    full = summary(cash, quotes, date(2026, 12, 10), at).splitlines()
    short = summary(cash, quotes, date(2026, 12, 10), at, with_validity=False).splitlines()
    assert short == [line for line in full if not line.startswith("Válida até")]


@pytest.mark.parametrize("quotes", [[], [q("0", 400)]])
def test_empty_quotes_or_zero_balance_raise_no_quotes(quotes):
    with pytest.raises(ValueError, match="no quotes"):
        build_options(quotes, 0, P)
    cash = build_options([q("1000", 400)], 0, P)[0][0]
    with pytest.raises(ValueError, match="no quotes"):
        validate(cash, quotes, P, False)


FIRST_DUE = date(2026, 12, 10)
EXPIRES = datetime(2026, 12, 3, 9, 0, tzinfo=BUSINESS_TZ)


def test_summary_uneven_installments_lists_both_amounts():
    quotes = [q("4110", 400)]
    options, _ = build_options(quotes, 0, P, installments=24, down_payment=Money.of("390.50"))
    inst = options[1]
    assert len(set(inst.installments)) == 2
    lines = summary(inst, quotes, FIRST_DUE, EXPIRES).splitlines()
    assert f"{len(inst.installments)}x ({len(inst.installments) - 1} de " in "\n".join(lines)
    assert installments_text(inst) in lines
    assert f"{max(inst.installments)}x" not in " ".join(lines)


def test_summary_even_installments_single_amount():
    quotes = [q("2000", 400)]
    inst = build_options(quotes, 0, P, installments=9)[0][1]
    assert "9x de R$ 190,00" in summary(inst, quotes, FIRST_DUE, EXPIRES).splitlines()


@given(
    balances=st.lists(st.integers(min_value=100, max_value=10_000_000), min_size=1, max_size=4),
    step=st.integers(min_value=0, max_value=3),
    count=st.sampled_from([3, 6, 12, 24]),
)
def test_summary_amounts_add_up_to_total(balances, step, count):
    quotes = [DebtQuote(f"d{i}", Money(b), Money(b), 400) for i, b in enumerate(balances)]
    for o in build_options(quotes, step, P, installments=count)[0]:
        text = summary(o, quotes, FIRST_DUE, EXPIRES)
        if o.kind == "installments":
            assert installments_text(o) in text.splitlines()
            amounts = {
                Money.of(a.replace(".", "").replace(",", "."))
                for a in _AMOUNTS.findall(installments_text(o))
            }
            assert amounts == set(o.installments)
        assert f"Total: {o.total}" in text


def test_r15_big_down_payment_gets_the_most_installments_that_fit():
    # R$ 800 of entrada leaves R$ 295,66: 6x would be R$ 49,27, below the R$ 50 minimum
    quotes = [q("1153.33", 400)]
    total = build_options(quotes, 0, P)[0][1].total
    down = total - Money.of("295.66")
    options, missing = build_options(quotes, 0, P, down_payment=down)
    (inst,) = [o for o in options if o.kind == "installments"]
    assert missing == [] and inst.down_payment == down and len(inst.installments) == 5
    assert validate(inst, quotes, P, False) == []


def test_r15_monthly_amount_too_low_still_offers_the_closest_plan():
    # "dou 500 e 50 por mês": no count makes R$ 50 exactly (the minimum installment is R$ 50)
    quotes = [q("1153.33", 400)]
    total = build_options(quotes, 0, P)[0][1].total
    down = total - Money.of("595.66")
    options, missing = build_options(quotes, 0, P, down_payment=down, monthly_amount=Money.of("50"))
    (inst,) = [o for o in options if o.kind == "installments"]
    assert missing == ["monthly_amount_too_low"]  # said, so the reply is honest about it
    assert len(inst.installments) == 11 and inst.down_payment == down  # 11x of R$ 54,15
    assert min(inst.installments) >= Money.of(P.min_installment)
    assert validate(inst, quotes, P, False) == []
