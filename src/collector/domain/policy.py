from datetime import date, time
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, field_validator, model_validator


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

    @model_validator(mode="after")
    def _policy_consistency(self) -> "Policy":
        if len({len(b.cash_steps) for b in self.bands}) > 1:
            raise ValueError("all bands must have the same number of steps")
        if any(not 1 <= n <= self.max_installments for n in self.default_installment_counts):
            raise ValueError("default_installment_counts must be within 1..max_installments")
        return self

    @field_validator("contact_windows", mode="before")
    @classmethod
    def _parse_windows(cls, v: Any) -> dict[str, Any]:
        if not isinstance(v, dict) or not {"weekday", "saturday"} <= v.keys():
            raise ValueError("contact_windows needs weekday and saturday")
        return {k: tuple(time.fromisoformat(t) for t in pair) for k, pair in v.items()}


def load_policy(path: Path) -> Policy:
    return Policy.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
