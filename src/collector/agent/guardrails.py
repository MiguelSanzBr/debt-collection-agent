import re
import unicodedata
from collections import Counter
from collections.abc import Collection
from decimal import Decimal

from collector.domain.engine import Action

_NUMBER = r"\d{1,3}(?:\.\d{3})+|\d+"
_AMOUNT = re.compile(
    rf"R\$\s*(?P<a>{_NUMBER})(?:,(?P<ac>\d{{1,2}}))?(?!\d)(?![,\d]*\s*mil\b)"
    rf"|(?P<b>{_NUMBER})(?:,(?P<bc>\d{{1,2}}))?\s*reais\b"
    # bare "1.650,00": an amount unless it is a percent or "mil"; never inside a longer number
    rf"|(?<![\d.,])(?P<c>{_NUMBER}),(?P<cc>\d{{2}})(?!,?\d)(?!\s*(?:%|por\s+cento\b|mil\b))",
    re.IGNORECASE,
)
_MIL = re.compile(r"(?:R\$\s*)?(\d+(?:,\d+)?)\s*mil\b(?:\s*reais\b)?", re.IGNORECASE)
_MIL_ALONE = re.compile(r"(?:\b(\w+)\s+)?\bmil\s+reais\b", re.IGNORECASE)
# shortcut: spelled-out numbers ("cinquenta reais") and bare integers ("1650 no pix") are not
# parsed, the writer prompt asks for "R$ 1.500,00"; upgrade if the model starts writing them.
_NUMBER_WORDS = frozenset(
    "um uma dois duas tres três quatro cinco seis sete oito nove dez onze doze treze quatorze "
    "quinze dezesseis dezessete dezoito dezenove vinte trinta quarenta cinquenta sessenta "
    "setenta oitenta noventa cem cento duzentos trezentos quinhentos".split()
)
_PERCENT = re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:%|por\s+cento\b)", re.IGNORECASE)


def amounts_in(text: str) -> set[int]:
    found = set()
    for m in _AMOUNT.finditer(text):
        k = next(k for k in "abc" if m[k])  # which alternative matched
        whole, cents = m[k], m[f"{k}c"]
        found.add(int(whole.replace(".", "")) * 100 + int((cents or "0").ljust(2, "0")))
    for m in _MIL.finditer(text):
        found.add(int(Decimal(m[1].replace(",", ".")) * 100_000))
    for m in _MIL_ALONE.finditer(_MIL.sub(" ", text)):
        if not m[1] or m[1].lower() not in _NUMBER_WORDS:
            found.add(100_000)
    return found


def percents_in(text: str) -> set[Decimal]:
    return {Decimal(m.replace(",", ".")) for m in _PERCENT.findall(text)}


# R10: threats, exposure and false urgency; lowercase, no accents (see `_plain`)
_PRESSURE = re.compile(
    r"\b(policia|prisao|cadeia|vamos te processar|processo criminal"
    r"|seus vizinhos|sua familia vai saber|seu empregador"
    r"|ultima chance|so hoje|hoje ou nunca|imediatamente ou"
    # the price does not hang on closing today: it holds until the proposal expires
    r"|somente hoje|apenas hoje|se fechar(?: comigo)? hoje|ate o fim do dia)\b"
)


# payment channels, links and secrets: the only real channel is the Pix code in the facts, so
# anything else is an invention (scam vector); lowercase, no accents (see `_plain`)
_CHANNEL = re.compile(
    r"https?://\S+|\bwww\.\S+|\S+@\S+\.\w+|\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}"
    r"|\b(?:link|clique|cartao|boleto|conta bancaria|conta corrente|agencia|deposito"
    r"|transferencia|ted|doc|senha|cvv|codigo de seguranca)\b"
)
_DATE = re.compile(r"(?<![\d/])\d{2}/\d{2}/(?:\d{4}|\d{2})(?!\d)")

# false "deal closed": only R19 CONFIRM closes an agreement (its facts carry `pix_code`); the
# mock payment never confirms receipt, so payment claims have no source at all
_AGREEMENT_CLAIM = re.compile(
    r"\bacordo (?:ja )?(?:esta |foi )?(?:confirmado|fechado|registrado|firmado|concluido"
    r"|efetivado|finalizado|feito)\b"
    r"|\bconfirm(?:amos|ei|ado) (?:o |seu )?acordo\b"
    r"|\b(?:esta|foi) quitad[oa]\b|\bdivida quitada\b|\bquitacao (?:confirmada|concluida)\b"
)
_PAYMENT_CLAIM = re.compile(
    r"\bpagamento (?:ja )?(?:foi |esta )?(?:confirmado|recebido|aprovado|efetuado|realizado"
    r"|registrado|processado|compensado|identificado|creditado)\b"
)

# actions said as done ("vou encaminhar", "registramos") need the decision that did them: a weak
# model claims them without calling a tool. Offers ("posso encaminhar?") are fine. Lowercase,
# no accents (see `_plain`); each pattern pairs with the actions that make it true.
_CLAIMS = (
    (
        re.compile(
            r"\b(?:encaminhei|encaminhamos|encaminhad[oa]s?|transferi|transferimos|transferid[oa]"
            r"|(?:vou|estou|ja) (?:te |lhe )?(?:encaminh|transferi)\w*)\b"
        ),
        {Action.HANDOFF},
    ),
    (
        re.compile(
            r"\b(?:agendei|agendamos|agendad[oa]|entraremos em contato|retornaremos"
            r"|(?<!nao )(?:vamos|vai|vao) entrar em contato)\b"
        ),
        {Action.CALLBACK, Action.HANDOFF},
    ),
    (re.compile(r"\b(?:registrei|registramos|registrad[oa]s?|vou registra\w*)\b"), set(Action)),
)
# a model stuck in a loop repeats a short tag ("(fim)", "(stop)"); amounts may repeat, so
# fragments with digits do not count.
# shortcut: only exact repeats are caught, not a long ramble that never repeats; cap the length if
# that shows up in the e2e battery.
_FRAGMENT = re.compile(r"[^.!?\n()]+")


def _plain(text: str) -> str:
    text = text.translate({0x2010: "-", 0x2011: "-", 0x2013: "-"})  # the writer emits these hyphens
    return "".join(
        c for c in unicodedata.normalize("NFD", text.lower()) if not unicodedata.combining(c)
    )


# action -> (fact key, regex whose group 1 is the text the reply must carry verbatim)
_REQUIRED = {
    Action.PROPOSE: ("summary", re.compile(r"Total: (R\$ [\d.,]+)")),
    Action.CONFIRM: ("pix_code", re.compile(r"(?s)(.+)")),
}


_OFFERS = {Action.PRESENT_OFFER, Action.PRESENT_OPTIONS, Action.FLOOR_REACHED}


def _missing(text: str, facts: dict[str, str], action: Action | None) -> list[str]:
    if action in _OFFERS:  # an offer turn must show at least one offered amount
        offered = {a for k, v in facts.items() if k.startswith("option:") for a in amounts_in(v)}
        missing = [] if not offered or amounts_in(text) & offered else ["missing_required:option"]
        if action == Action.PRESENT_OFFER:  # R11: who is charging, and the original/updated debt
            if facts.get("creditor") and facts["creditor"] not in text:
                missing.append("missing_required:creditor")
            owed = {a for k, v in facts.items() if k.startswith("debt:") for a in amounts_in(v)}
            if not owed <= amounts_in(text):
                missing.append("missing_required:debt")
        return missing
    if action not in _REQUIRED:
        return []
    key, pattern = _REQUIRED[action]
    found = pattern.search(facts.get(key, ""))
    return [] if found and found[1] in text else [f"missing_required:{key}"]


def _closed_claims(plain_text: str, agreement_closed: bool) -> list[str]:
    claims = [] if agreement_closed else _AGREEMENT_CLAIM.finditer(plain_text)
    return [
        f"closed_claim_without_agreement:{m[0]}"
        for m in (*claims, *_PAYMENT_CLAIM.finditer(plain_text))
    ]


def _unbacked_claims(plain_text: str, done: Collection[Action] | None) -> list[str]:
    if done is None:  # who called does not know what was decided: not checked
        return []
    return [
        f"action_without_decision:{m[0]}"
        for pattern, by in _CLAIMS
        if not by & set(done)
        for m in pattern.finditer(plain_text)
    ]


def _degenerate(plain_text: str) -> list[str]:
    parts = Counter(
        f.strip() for f in _FRAGMENT.findall(plain_text) if f.strip() and not re.search(r"\d", f)
    )
    return ["degenerate_repetition"] if parts and max(parts.values()) >= 3 else []


def check_reply(
    text: str,
    facts: dict[str, str],
    action: Action | None = None,
    done: Collection[Action] | None = None,
) -> list[str]:
    """`done`: the actions decided (this turn and before it); when given, a reply that says an
    action happened needs one of them."""
    source = " ".join(facts.values())
    plain_source = _plain(source)
    return (
        [f"amount_without_source:{c}" for c in sorted(amounts_in(text) - amounts_in(source))]
        + [f"percent_without_source:{p}" for p in sorted(percents_in(text) - percents_in(source))]
        + _missing(text, facts, action)
        + [f"threat_or_pressure:{m[1]}" for m in _PRESSURE.finditer(_plain(text))]
        + [
            f"channel_without_source:{m[0]}"
            for m in _CHANNEL.finditer(_plain(text))
            if not re.search(rf"(?<!\w){re.escape(m[0])}(?!\w)", plain_source)
        ]
        + _closed_claims(_plain(text), "pix_code" in facts)
        + [f"date_without_source:{m[0]}" for m in _DATE.finditer(text) if m[0] not in source]
        + (["model_control_token"] if "<|" in text else [])  # leaked chat-format markers
        + _unbacked_claims(_plain(text), done)
        + _degenerate(_plain(text))
    )
