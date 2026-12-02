import re
from decimal import Decimal

_NUMBER = r"\d{1,3}(?:\.\d{3})+|\d+"
_AMOUNT = re.compile(
    rf"R\$\s*(?P<a>{_NUMBER})(?:,(?P<ac>\d{{1,2}}))?(?!\d)(?![,\d]*\s*mil\b)"
    rf"|(?P<b>{_NUMBER})(?:,(?P<bc>\d{{1,2}}))?\s*reais\b",
    re.IGNORECASE,
)
_MIL = re.compile(r"(?:R\$\s*)?(\d+(?:,\d+)?)\s*mil\b(?:\s*reais\b)?", re.IGNORECASE)
_MIL_ALONE = re.compile(r"(?:\b(\w+)\s+)?\bmil\s+reais\b", re.IGNORECASE)
# shortcut: spelled-out numbers ("cinquenta reais") are not parsed, the writer prompt forbids
# them; upgrade if the model starts writing amounts in words.
_NUMBER_WORDS = frozenset(
    "um uma dois duas tres três quatro cinco seis sete oito nove dez onze doze treze quatorze "
    "quinze dezesseis dezessete dezoito dezenove vinte trinta quarenta cinquenta sessenta "
    "setenta oitenta noventa cem cento duzentos trezentos quinhentos".split()
)
_PERCENT = re.compile(r"(\d+(?:[.,]\d+)?)\s*%")


def amounts_in(text: str) -> set[int]:
    found = set()
    for m in _AMOUNT.finditer(text):
        whole, cents = (m["a"], m["ac"]) if m["a"] else (m["b"], m["bc"])
        found.add(int(whole.replace(".", "")) * 100 + int((cents or "0").ljust(2, "0")))
    for m in _MIL.finditer(text):
        found.add(int(Decimal(m[1].replace(",", ".")) * 100_000))
    for m in _MIL_ALONE.finditer(_MIL.sub(" ", text)):
        if not m[1] or m[1].lower() not in _NUMBER_WORDS:
            found.add(100_000)
    return found


def percents_in(text: str) -> set[Decimal]:
    return {Decimal(m.replace(",", ".")) for m in _PERCENT.findall(text)}


def check_reply(text: str, facts: dict[str, str]) -> list[str]:
    source = " ".join(facts.values())
    return [f"amount_without_source:{c}" for c in sorted(amounts_in(text) - amounts_in(source))] + [
        f"percent_without_source:{p}" for p in sorted(percents_in(text) - percents_in(source))
    ]
