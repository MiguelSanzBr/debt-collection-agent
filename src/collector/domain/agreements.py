from datetime import date

from collector.domain.dates import days_late
from collector.domain.policy import Policy


def is_breached(due_dates: list[date], paid: list[bool], today: date, policy: Policy) -> bool:
    if len(due_dates) != len(paid):
        raise ValueError("due_dates and paid must have the same length")
    return any(
        not ok and days_late(due, today) >= policy.breach_days_late
        for due, ok in zip(due_dates, paid, strict=True)
    )


def on_down_payment(status: str) -> str | None:
    if status in ("awaiting_down_payment", "active"):
        return "active"
    return None
