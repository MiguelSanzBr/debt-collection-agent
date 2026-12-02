from datetime import date

from collector.domain.dates import add_business_days, add_years, days_late


def test_add_years_leap_day():
    assert add_years(date(2024, 2, 29), 1) == date(2025, 2, 28)
    assert add_years(date(2024, 2, 29), 4) == date(2028, 2, 29)
    assert add_years(date(2025, 12, 2), 1) == date(2026, 12, 2)


def test_days_late():
    assert days_late(date(2026, 1, 1), date(2026, 1, 31)) == 30


def test_add_business_days_skips_weekend_and_holiday():
    assert add_business_days(date(2026, 12, 23), 3, [date(2026, 12, 25)]) == date(2026, 12, 29)
