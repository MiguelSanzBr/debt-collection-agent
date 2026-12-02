from datetime import date, time
from decimal import Decimal
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from collector.domain.policy import DelayBand, Policy, load_policy

POLICY = Path(__file__).parents[2] / "policies" / "retail" / "0001.yaml"


def test_r13_policy_file_matches_spec_table():
    p = load_policy(POLICY)
    assert [b.cash_steps[-1] for b in p.bands] == [
        Decimal("0.40"),
        Decimal("0.55"),
        Decimal("0.70"),
    ]
    assert [b.installment_steps[-1] for b in p.bands] == [
        Decimal("0.25"),
        Decimal("0.35"),
        Decimal("0.45"),
    ]
    assert (p.max_installments, p.min_installment, p.min_down_payment) == (
        24,
        Decimal("50.00"),
        Decimal("0.10"),
    )


def test_policy_scalars_windows_and_holidays():
    p = load_policy(POLICY)
    assert p.version == "retail@0001"
    assert (p.late_fee, p.monthly_interest) == (Decimal("0.02"), Decimal("0.01"))
    assert p.bands[2].max_days is None
    assert p.contact_windows["saturday"] == (time(8), time(14))
    assert p.holidays == [date(2026, 12, 25), date(2027, 1, 1)]


@pytest.mark.parametrize(
    ("cash", "inst"),
    [
        ([Decimal("0.1"), Decimal("0.2")], [Decimal("0.05"), Decimal("0.1")]),
        ([Decimal("0.2"), Decimal("0.1")], [Decimal("0.05")]),
        ([Decimal("0.1"), Decimal("0.2"), Decimal("0.3")], [Decimal("0.2"), Decimal("0.1")]),
    ],
)
def test_band_requires_cash_only_floor(cash, inst):
    with pytest.raises(ValidationError):
        DelayBand(min_days=1, max_days=None, cash_steps=cash, installment_steps=inst)


@pytest.mark.parametrize(
    "windows",
    [{"weekday": ["08:00", "20:00"]}, {"saturday": ["08:00", "14:00"]}, [], None],
)
def test_policy_requires_weekday_and_saturday_windows(windows):
    data = load_policy(POLICY).model_dump()
    data["contact_windows"] = windows
    with pytest.raises(ValidationError):
        Policy.model_validate(data)


@pytest.mark.parametrize("counts", [[0, 6], [6, 25], [-1]])
def test_default_installment_counts_within_policy_limit(counts):
    data = yaml.safe_load(POLICY.read_text(encoding="utf-8"))
    data["default_installment_counts"] = counts
    with pytest.raises(ValidationError):
        Policy.model_validate(data)


def test_policy_round_trips_through_model_dump():
    p = load_policy(POLICY)
    assert Policy.model_validate(p.model_dump()) == p


@pytest.mark.parametrize(
    "windows", [{"weekday": ["08:00", "20:00"], "saturday": 5}, {"weekday": 1}]
)
def test_bad_window_types_are_validation_errors(windows):
    data = yaml.safe_load(POLICY.read_text(encoding="utf-8"))
    data["contact_windows"] = windows
    with pytest.raises(ValidationError):
        Policy.model_validate(data)


def _bands(edit):
    data = yaml.safe_load(POLICY.read_text(encoding="utf-8"))
    edit(data["bands"])
    return data


@pytest.mark.parametrize(
    "edit",
    [
        lambda b: b.reverse(),
        lambda b: b[1].update(min_days=800),  # lacuna
        lambda b: b[1].update(min_days=700),  # sobreposição
        lambda b: b[0].update(max_days=None),  # aberta fora da última
        lambda b: b[2].update(max_days=2000),  # última fechada
        lambda b: b[0].update(min_days=300),  # primeira não começa em 365
    ],
)
def test_bands_must_be_sorted_contiguous_and_anchored(edit):
    with pytest.raises(ValidationError):
        Policy.model_validate(_bands(edit))
