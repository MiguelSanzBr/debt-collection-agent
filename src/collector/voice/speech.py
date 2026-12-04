import re
from collections.abc import Callable
from datetime import date

_UNITS = (
    "zero um dois três quatro cinco seis sete oito nove dez onze doze treze catorze quinze "
    "dezesseis dezessete dezoito dezenove"
).split()
_TENS = "_ _ vinte trinta quarenta cinquenta sessenta setenta oitenta noventa".split()
_HUNDREDS = (
    "_ cento duzentos trezentos quatrocentos quinhentos seiscentos setecentos oitocentos novecentos"
).split()
_MONTHS = (
    "janeiro fevereiro março abril maio junho julho agosto setembro outubro novembro dezembro"
).split()
MAX_SPOKEN = 999_999_999
PIX_SPOKEN = "o código Pix foi enviado por mensagem"


def _below_1000(n: int) -> str:
    if n == 100:
        return "cem"
    parts = []
    if n >= 100:
        parts.append(_HUNDREDS[n // 100])
        n %= 100
    if n >= 20:
        parts.append(_TENS[n // 10])
        n %= 10
        if n:
            parts.append(_UNITS[n])
    elif n or not parts:
        parts.append(_UNITS[n])
    return " e ".join(parts)


def number_to_words(n: int) -> str:
    if not 0 <= n <= MAX_SPOKEN:
        raise ValueError(n)
    millions, rest = divmod(n, 1_000_000)
    thousands, units = divmod(rest, 1000)
    parts: list[tuple[int, str]] = []
    if millions:
        parts.append(
            (millions, "um milhão" if millions == 1 else f"{_below_1000(millions)} milhões")
        )
    if thousands:
        parts.append((thousands, "mil" if thousands == 1 else f"{_below_1000(thousands)} mil"))
    if units or not parts:
        parts.append((units, _below_1000(units)))
    out = parts[0][1]
    for value, text in parts[1:]:
        out += (" e " if value < 100 or value % 100 == 0 else " ") + text
    return out


_FEMININE = {"um": "uma", "dois": "duas"} | {h: h[:-2] + "as" for h in _HUNDREDS[2:]}
# Counted nouns that are feminine; a bare digit before them is read as masculine by the TTS.
_FEMININE_NOUNS = r"parcelas?|presta[çc](?:ão|ões)|tentativas?|horas?|vez(?:es)?"


def _feminine(words: str) -> str:
    """Every word agrees ("duzentas e uma"), except millions, which are nouns themselves."""
    tokens = words.split()
    start = max((i + 1 for i, t in enumerate(tokens) if t.startswith("milh")), default=0)
    return " ".join(t if i < start else _FEMININE.get(t, t) for i, t in enumerate(tokens))


def _int(s: str) -> int:
    return int(s.replace(".", ""))


def _safe(fn: Callable[[re.Match[str]], str]) -> Callable[[re.Match[str]], str]:
    def wrapped(m: re.Match[str]) -> str:
        try:
            return fn(m)
        except ValueError:  # number out of range: speak it as written
            return m[0]

    return wrapped


def _money(m: re.Match[str]) -> str:
    reais, cents = _int(m[1]), int(m[2] or 0)
    if reais > MAX_SPOKEN:
        return m[0]  # spoken as written rather than ending the call
    parts = []
    if reais:
        unit = "real" if reais == 1 else "de reais" if reais % 1_000_000 == 0 else "reais"
        parts.append(f"{number_to_words(reais)} {unit}")
    if cents:
        parts.append(f"{number_to_words(cents)} {'centavo' if cents == 1 else 'centavos'}")
    return " e ".join(parts) or "zero reais"


def _date(m: re.Match[str]) -> str:
    day, month, year = int(m[1]), int(m[2]), int(m[3])
    try:
        date(year, month, day)
    except ValueError:
        return m[0]
    d = "primeiro" if day == 1 else number_to_words(day)
    return f"{d} de {_MONTHS[month - 1]} de {number_to_words(year)}"


def _percent(m: re.Match[str]) -> str:
    out = number_to_words(int(m[1]))
    if m[2]:
        out += " vírgula " + " ".join(number_to_words(int(c)) for c in m[2])
    return out + " por cento"


def _installments(m: re.Match[str]) -> str:
    return f"{_feminine(number_to_words(int(m[1])))} {'vez' if m[1] == '1' else 'vezes'}"


def to_speech(text: str) -> str:
    """Rewrite agent text so a TTS engine reads it naturally in PT-BR."""
    text = re.sub(r"(?im)^.*\bpix\b[^\n:]*:\s*\S{15,}\s*$", PIX_SPOKEN, text)
    text = re.sub(r"\b000201\S{10,}", PIX_SPOKEN, text)  # EMV prefix of a Pix payload
    # Read aloud, a CNPJ is 14 numbers in a row; the creditor's name is enough in speech.
    text = re.sub(r"\s*[(,]?\s*CNPJ[:\s]*[\d./-]{14,18}(?<=\d)\)?", "", text)
    text = re.sub(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b", _safe(_date), text)
    text = re.sub(r"R\$\s*(\d{1,3}(?:\.\d{3})+|\d+)(?:,(\d{2}))?", _safe(_money), text)
    text = re.sub(r"(\d+)(?:,(\d+))?\s*%", _safe(_percent), text)
    text = re.sub(
        r"\b(\d+)\s*x\b",
        _safe(_installments),
        text,
    )
    text = re.sub(
        rf"(?<![\d.,])\b(\d+)(?=\s+(?:{_FEMININE_NOUNS})\b)",
        _safe(lambda m: _feminine(number_to_words(int(m[1])))),
        text,
    )
    return re.sub(
        r"\b(Op[çc][ãa]o)\s+(\d+)\b",
        _safe(lambda m: f"{m[1]} {number_to_words(int(m[2]))}"),
        text,
    )
