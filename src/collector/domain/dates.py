from datetime import date, timedelta


def days_late(due: date, today: date) -> int:
    return (today - due).days


def add_years(d: date, n: int) -> date:
    try:
        return d.replace(year=d.year + n)
    except ValueError:  # 29/02 em ano não bissexto
        return d.replace(year=d.year + n, day=28)


def add_business_days(start: date, n: int, holidays: list[date]) -> date:
    d = start
    while n > 0:
        d += timedelta(days=1)
        if d.weekday() < 5 and d not in holidays:
            n -= 1
    return d
