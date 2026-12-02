from datetime import UTC, datetime, timedelta


class FixedClock:
    def __init__(self, at: datetime) -> None:
        assert at.tzinfo is not None, "FixedClock exige datetime com fuso"
        self._at = at.astimezone(UTC)

    def now(self) -> datetime:
        return self._at

    def advance(self, **delta: float) -> None:
        self._at += timedelta(**delta)
