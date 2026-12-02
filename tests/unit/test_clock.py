from datetime import UTC, date, datetime
from pathlib import Path

from collector.domain.clock import BUSINESS_TZ, SystemClock, local_now, local_today
from tests.fakes import FixedClock


def test_only_clock_module_reads_time():
    banned = ("datetime.now(", "date.today(", "time.time(", "datetime.utcnow(")
    offenders = [
        p
        for p in Path("src/collector").rglob("*.py")
        if p.name != "clock.py" and any(b in p.read_text() for b in banned)
    ]
    assert offenders == []


def test_local_today_uses_business_timezone():
    clock = FixedClock(datetime(2026, 12, 5, 2, 30, tzinfo=UTC))  # 23:30 de 04/12 em SP
    assert local_today(clock) == date(2026, 12, 4)


def test_local_now_is_aware_in_business_timezone():
    clock = FixedClock(datetime(2026, 12, 5, 2, 30, tzinfo=UTC))
    assert local_now(clock).utcoffset() == BUSINESS_TZ.utcoffset(datetime(2026, 12, 4))


def test_system_clock_returns_utc_aware():
    assert SystemClock().now().utcoffset().total_seconds() == 0


def test_fixed_clock_advances():
    clock = FixedClock(datetime(2026, 12, 5, tzinfo=UTC))
    clock.advance(hours=2, minutes=30)
    assert clock.now() == datetime(2026, 12, 5, 2, 30, tzinfo=UTC)
