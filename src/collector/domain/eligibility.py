from datetime import date, datetime
from decimal import Decimal

from collector.domain.clock import BUSINESS_TZ
from collector.domain.dates import add_years
from collector.domain.money import Money
from collector.domain.policy import Policy


def updated_balance(principal: Money, days: int, policy: Policy) -> Money:
    factor = 1 + policy.late_fee + policy.monthly_interest * days / Decimal(30)
    return principal.times(factor)


def debt_reasons(due: date, today: date, policy: Policy) -> list[str]:
    reasons = []
    if today < add_years(due, policy.min_delay_years):
        reasons.append("below_min_delay")
    if policy.block_prescribed and today >= add_years(due, policy.prescription_years):
        reasons.append("prescribed")
    return reasons


def _to_business(now: datetime) -> datetime:
    if now.tzinfo is None:
        raise ValueError("naive datetime")
    return now.astimezone(BUSINESS_TZ)


def contact_reasons(now_local: datetime, opted_out: bool, policy: Policy) -> list[str]:
    now_local = _to_business(now_local)
    reasons = []
    day = now_local.date()
    weekday = now_local.weekday()
    if weekday == 6 or day in policy.holidays:
        in_window = False
    else:
        start, end = policy.contact_windows["saturday" if weekday == 5 else "weekday"]
        in_window = start <= now_local.time().replace(tzinfo=None) < end
    if not in_window:
        reasons.append("outside_contact_window")
    if opted_out:
        reasons.append("opt_out")
    return reasons


def opening_reasons(
    due_dates: list[date], opted_out: bool, now_local: datetime, policy: Policy
) -> list[str]:
    now_local = _to_business(now_local)
    reasons = contact_reasons(now_local, opted_out, policy)
    today = now_local.date()
    if not any(not debt_reasons(d, today, policy) for d in due_dates):
        reasons.append("no_eligible_debt")
    return reasons
