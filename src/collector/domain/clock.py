from datetime import UTC, date, datetime
from typing import Protocol
from zoneinfo import ZoneInfo

BUSINESS_TZ = ZoneInfo("America/Sao_Paulo")


class Clock(Protocol):
    def now(self) -> datetime: ...


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)


def local_now(clock: Clock) -> datetime:
    return clock.now().astimezone(BUSINESS_TZ)


def local_today(clock: Clock) -> date:
    return local_now(clock).date()
