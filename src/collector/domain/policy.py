from datetime import date, time
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, field_validator, model_validator


def _as_time(t: Any) -> time:
    return t if isinstance(t, time) else time.fromisoformat(t)  # TypeError for other types


class DelayBand(BaseModel):
    min_days: int
    max_days: int | None
    cash_steps: list[Decimal]
    installment_steps: list[Decimal]

    @model_validator(mode="after")
    def _steps_shape(self) -> "DelayBand":
        for steps in (self.cash_steps, self.installment_steps):
            if any(a >= b for a, b in zip(steps, steps[1:], strict=False)):
                raise ValueError("steps must be strictly increasing")
        if len(self.installment_steps) != len(self.cash_steps) - 1:
            raise ValueError("last step is cash only: installment_steps = cash_steps - 1")
        return self


class Policy(BaseModel):
    version: str
    min_delay_years: int
    prescription_years: int
    block_prescribed: bool
    late_fee: Decimal
    monthly_interest: Decimal
    bands: list[DelayBand]
    max_installments: int
    extended_max_installments: int
    min_installment: Decimal
    min_down_payment: Decimal
    default_installment_counts: list[int]
    proposal_ttl_hours: int
    max_verification_attempts: int
    verification_lock_hours: int
    contact_windows: dict[str, tuple[time, time]]
    holidays: list[date]
    down_payment_due_business_days: int
    max_first_due_days: int
    breach_days_late: int
    max_callback_days: int = 30
    installment_interest: Decimal = Decimal("0")  # monthly rate; 0 = plain split

    @model_validator(mode="after")
    def _policy_consistency(self) -> "Policy":
        if len({len(b.cash_steps) for b in self.bands}) > 1:
            raise ValueError("all bands must have the same number of steps")
        bands = self.bands
        if not bands or bands[0].min_days != 365 or any(b.max_days is None for b in bands[:-1]):
            raise ValueError("bands must start at 365 days and only the last may be open")
        if bands[-1].max_days is not None or any(
            a.max_days is None or b.min_days != a.max_days + 1
            for a, b in zip(bands, bands[1:], strict=False)
        ):
            raise ValueError("bands must be sorted, contiguous and end open")
        if any(not 1 <= n <= self.max_installments for n in self.default_installment_counts):
            raise ValueError("default_installment_counts must be within 1..max_installments")
        return self

    @field_validator("contact_windows", mode="before")
    @classmethod
    def _parse_windows(cls, v: Any) -> dict[str, Any]:
        if not isinstance(v, dict) or not {"weekday", "saturday"} <= v.keys():
            raise ValueError("contact_windows needs weekday and saturday")
        try:
            return {k: tuple(_as_time(t) for t in pair) for k, pair in v.items()}
        except TypeError as e:  # pair not iterable or item neither time nor str
            raise ValueError("contact window must be a pair of times") from e


def load_policy(path: Path) -> Policy:
    return Policy.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
