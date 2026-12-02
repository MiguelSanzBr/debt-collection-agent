from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Protocol
from zoneinfo import ZoneInfo

BUSINESS_TZ = ZoneInfo("America/Sao_Paulo")


class Clock(Protocol):
    def now(self) -> datetime: ...


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)


@dataclass(frozen=True)
class FixedClock:
    at: datetime

    def now(self) -> datetime:
        return self.at


@dataclass(frozen=True)
class ShiftedClock:
    base: Clock
    offset: timedelta

    def now(self) -> datetime:
        return self.base.now() + self.offset


def local_now(clock: Clock) -> datetime:
    return clock.now().astimezone(BUSINESS_TZ)


def local_today(clock: Clock) -> date:
    return local_now(clock).date()
