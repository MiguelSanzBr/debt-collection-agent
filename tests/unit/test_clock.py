from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from collector.domain.clock import (
    BUSINESS_TZ,
    ShiftedClock,
    SystemClock,
    local_now,
    local_today,
)
from collector.domain.clock import FixedClock as DomainFixedClock
from tests.fakes import FixedClock


def test_only_clock_module_reads_time():
    banned = ("datetime.now(", "date.today(", "time.time(", "datetime.utcnow(")
    sources = list((Path(__file__).parents[2] / "src" / "collector").rglob("*.py"))
    assert sources
    offenders = [
        p for p in sources if p.name != "clock.py" and any(b in p.read_text() for b in banned)
    ]
    assert offenders == []


def test_local_today_uses_business_timezone():
    clock = FixedClock(datetime(2026, 12, 5, 2, 30, tzinfo=UTC))  # 23:30 de 04/12 em SP
    assert local_today(clock) == date(2026, 12, 4)


def test_local_now_is_aware_in_business_timezone():
    clock = FixedClock(datetime(2026, 12, 5, 2, 30, tzinfo=UTC))
    assert local_now(clock).tzinfo is BUSINESS_TZ


def test_system_clock_returns_utc_aware():
    assert SystemClock().now().tzinfo is UTC


def test_fixed_clock_advances():
    clock = FixedClock(datetime(2026, 12, 5, tzinfo=UTC))
    clock.advance(hours=2, minutes=30)
    assert clock.now() == datetime(2026, 12, 5, 2, 30, tzinfo=UTC)


def test_shifted_clock_adds_offset():
    base = FixedClock(datetime(2026, 12, 5, 2, 0, tzinfo=UTC))
    shifted = ShiftedClock(base, timedelta(hours=-12))
    assert shifted.now() == datetime(2026, 12, 4, 14, 0, tzinfo=UTC)


def test_domain_fixed_clock_returns_its_instant():
    at = datetime(2026, 12, 7, 13, 0, tzinfo=UTC)
    assert DomainFixedClock(at).now() == at
