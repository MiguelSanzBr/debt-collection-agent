from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal


@dataclass(frozen=True, order=True)
class Money:
    cents: int

    @staticmethod
    def of(value: str | Decimal) -> "Money":
        return Money(int((Decimal(value) * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP)))

    def __add__(self, other: "Money") -> "Money":
        return Money(self.cents + other.cents)

    def __sub__(self, other: "Money") -> "Money":
        return Money(self.cents - other.cents)

    def times(self, factor: Decimal) -> "Money":
        return Money(int((self.cents * factor).quantize(Decimal(1), rounding=ROUND_HALF_UP)))

    def split(self, n: int) -> list["Money"]:
        base, rest = divmod(self.cents, n)
        return [Money(base)] * (n - 1) + [Money(base + rest)]

    def __str__(self) -> str:
        reais, cents = divmod(abs(self.cents), 100)
        sign = "-" if self.cents < 0 else ""
        return f"R$ {sign}{reais:,}".replace(",", ".") + f",{cents:02d}"
