import re
from decimal import Decimal

_NUMBER = r"\d{1,3}(?:\.\d{3})+|\d+"
_AMOUNT = re.compile(
    rf"R\$\s*(?P<a>{_NUMBER})(?:,(?P<ac>\d{{1,2}}))?(?!\d)"
    rf"|(?P<b>{_NUMBER})(?:,(?P<bc>\d{{1,2}}))?\s*reais\b",
    re.IGNORECASE,
)
_PERCENT = re.compile(r"(\d+(?:[.,]\d+)?)\s*%")


def amounts_in(text: str) -> set[int]:
    found = set()
    for m in _AMOUNT.finditer(text):
        whole, cents = (m["a"], m["ac"]) if m["a"] else (m["b"], m["bc"])
        found.add(int(whole.replace(".", "")) * 100 + int((cents or "0").ljust(2, "0")))
    return found


def percents_in(text: str) -> set[Decimal]:
    return {Decimal(m.replace(",", ".")) for m in _PERCENT.findall(text)}


def check_reply(text: str, facts: dict[str, str], debtor_message: str) -> list[str]:
    source = " ".join([*facts.values(), debtor_message])
    return [f"amount_without_source:{c}" for c in sorted(amounts_in(text) - amounts_in(source))] + [
        f"percent_without_source:{p}" for p in sorted(percents_in(text) - percents_in(source))
    ]
