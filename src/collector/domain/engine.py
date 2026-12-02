import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from enum import StrEnum

from collector.domain.clock import BUSINESS_TZ
from collector.domain.dates import add_business_days
from collector.domain.money import Money
from collector.domain.offers import (
    DebtQuote,
    Option,
    build_options,
    discount_pct,
    installments_text,
    next_step,
    summary,
    validate,
)
from collector.domain.phases import PAUSED, Phase, Trigger
from collector.domain.policy import Policy
from collector.domain.signals import Intent, Signals

# Fact keys by action (all money is str(Money), e.g. "R$ 1.234,56"; dates dd/mm/aaaa)
#   PRESENT_OFFER   creditor, creditor_cnpj; debt:<id> "valor original X; valor atualizado Y"
#                   option:<id> (cash "à vista por X"; installments "entrada X + Nx de Y")
#   PRESENT_OPTIONS option:<id> as above; missing (comma-separated build_options reasons) and
#                   offer_human/offer_callback "sim" (when nothing fits, R12, floor);
#                   debtor_monthly_amount / debtor_down_payment (str(Money)) when the debtor's
#                   own number drove the options (MONTHLY_AMOUNT / PREFER_INSTALLMENTS)
#   FLOOR_REACHED   option:<id> of the current (last) step only; offer_human, offer_callback
#   PROPOSE         summary (multi-line proposal text, R18); expires_at "dd/mm/aaaa HH:MM"
#   CONFIRM         down_payment, first_due, payment "à vista" | "parcelado", summary (without
#                   the proposal's "Válida até")
#   INFO            creditor, creditor_cnpj, debt:<id> (as PRESENT_OFFER) plus summary (open
#                   proposal) or option:<id> (presented options); with R12 in
#                   AWAITING_CONFIRMATION also offer_human, offer_callback
#   CALLBACK        callback_date
#   CLARIFY         reason in ambiguous_option | no_explicit_yes | first_due_out_of_range |
#                   callback_date_invalid | installments_differ; option:<id> (ambiguous_option),
#                   summary (installments_differ), first_due_out_of_range "até N dias de hoje"
#   ASK_IDENTITY    attempts_left, pedir; faltou (what is still missing, once the debtor sent
#                   part of it, now or in an earlier turn); IDENTITY_FAILED attempts_left, pedir;
#                   IDENTITY_LOCKED lock_hours
#   COUNTEROFFER    counteroffer (the debtor's terms in words), counteroffer_down_payment,
#                   counteroffer_monthly_amount, counteroffer_installments, counteroffer_total
#                   (each when said); saved for the team, the conversation goes on (R28)
#   CLOSE_THIRD_PARTY, OPT_OUT, HANDOFF: no facts
# Decision.present is True only for PRESENT_OFFER, PRESENT_OPTIONS and FLOOR_REACHED: only then
# the caller stores `options` as the presented options.

ENGINE_VERSION = "engine@1"


class Action(StrEnum):
    ASK_IDENTITY = "ask_identity"
    IDENTITY_FAILED = "identity_failed"
    IDENTITY_LOCKED = "identity_locked"
    CLOSE_THIRD_PARTY = "close_third_party"
    PRESENT_OFFER = "present_offer"
    PRESENT_OPTIONS = "present_options"
    FLOOR_REACHED = "floor_reached"
    PROPOSE = "propose"
    CONFIRM = "confirm"
    COUNTEROFFER = "counteroffer"
    CLARIFY = "clarify"
    INFO = "info"
    HANDOFF = "handoff"
    CALLBACK = "callback"
    OPT_OUT = "opt_out"
    RESUME = "resume"


@dataclass(frozen=True)
class OpenProposal:
    id: str
    option: Option
    first_due: date
    created_turn: int
    expires_at: datetime


@dataclass(frozen=True)
class EngineState:
    phase: Phase
    turn: int
    verification_attempts: int
    offer_step: int
    offer_step_turn: int
    vulnerable: bool
    birth_date: date
    cpf_prefix: str
    quotes: tuple[DebtQuote, ...]
    creditor: str
    creditor_cnpj: str
    presented_options: tuple[Option, ...]
    open_proposal: OpenProposal | None
    last_debtor_message: str
    # which identity pieces (birth date, CPF prefix) matched in an earlier turn: flags, never values
    identity_known: tuple[bool, bool] = (False, False)


@dataclass(frozen=True)
class Decision:
    action: Action
    rule_ids: tuple[str, ...]
    trigger: Trigger | None
    explanation: str
    inputs: dict[str, str]
    facts: dict[str, str]
    options: tuple[Option, ...] = ()
    new_offer_step: int | None = None
    proposal_option: Option | None = None
    first_due: date | None = None
    mark_vulnerable: bool = False
    expires_at: datetime | None = None
    callback_on: date | None = None
    present: bool = False
    identity_known: tuple[bool, bool] | None = None  # set: the caller stores the flags


_ISO_DATE = re.compile(r"\s*(\d{4})-(\d{2})-(\d{2})\s*")
MONTHS = {
    name: number
    for number, name in enumerate(
        "janeiro fevereiro março abril maio junho julho agosto setembro outubro novembro "
        "dezembro".split(),
        1,
    )
} | {"marco": 3}


def _month_number(word: re.Match[str]) -> str:
    return f" {MONTHS.get(word[0].lower(), '')} "  # other words drop out


def _parse_date(text: str, two_digit_year: Callable[[int], int]) -> date | None:
    if m := _ISO_DATE.fullmatch(text):
        year, month, day = (int(g) for g in m.groups())
    else:
        # written many ways: "12/03/1985", "12 03 e 1985", "12 de março de 85", "12031985"
        groups = re.findall(r"\d+", re.sub(r"[^\W\d_]+", _month_number, text))
        if len(groups) == 1 and len(groups[0]) == 8:
            groups = [groups[0][:2], groups[0][2:4], groups[0][4:]]
        if len(groups) != 3 or max(map(len, groups[:2])) > 2 or len(groups[2]) not in (2, 4):
            return None
        day, month, year = (int(g) for g in groups)
        if len(groups[2]) == 2:
            year = two_digit_year(year)
    try:
        return date(year, month, day)
    except ValueError:
        return None


def normalize_birth_date(text: str, today: date) -> date | None:
    # shortcut: 2-digit years never mean 19xx for people under 20 nor 20xx past the
    # current year; centenarians read wrong, ask for 4 digits if that matters.
    return _parse_date(text, lambda y: y + (1900 if y > today.year % 100 else 2000))


def normalize_future_date(text: str, today: date) -> date | None:
    def parse(t: str) -> date | None:
        return _parse_date(t, lambda y: 2000 + y)

    if (when := parse(text)) is not None:
        return when
    # no year ("10/12", "dia 10 de dezembro"): the next time that day comes
    if (this_year := parse(f"{text} {today.year}")) is not None:
        return this_year if this_year >= today else parse(f"{text} {today.year + 1}")
    # a day alone ("dia 30", "30 deste mês"): this month, or the next one if it has passed
    this_month = parse(f"{text} {today.month} {today.year}")
    if this_month is None or this_month >= today:
        return this_month
    after = today.replace(day=1) + timedelta(days=32)
    return parse(f"{text} {after.month} {after.year}")


def normalize_cpf_prefix(text: str) -> str | None:
    digits = re.sub(r"\D", "", text)
    return digits[:3] if len(digits) >= 3 else None


ASK_FOR = "data de nascimento e os 3 primeiros dígitos do CPF"  # LGPD: minimum data, never full CPF
MISSING = ("a data de nascimento completa (dia, mês e ano)", "os 3 primeiros dígitos do CPF")
_PIECES = ("birth_date", "cpf_prefix")


def _decision(
    action: Action,
    rule: str,
    explanation: str,
    state: EngineState,
    signals: Signals,
    *,
    trigger: Trigger | None = None,
    facts: dict[str, str] | None = None,
    options: tuple[Option, ...] = (),
    new_offer_step: int | None = None,
    proposal_option: Option | None = None,
    first_due: date | None = None,
    mark_vulnerable: bool = False,
    expires_at: datetime | None = None,
    callback_on: date | None = None,
    present: bool = False,
    identity_known: tuple[bool, bool] | None = None,
) -> Decision:
    return Decision(
        action,
        (rule,),
        trigger,
        f"{rule}: {explanation}",
        {
            "phase": state.phase,
            "intent": signals.intent,
            "turn": str(state.turn),
            "verification_attempts": str(state.verification_attempts),
            "offer_step": str(state.offer_step),
            "vulnerable": str(state.vulnerable),
            "open_proposal_id": state.open_proposal.id if state.open_proposal else "none",
            "identity_known": ",".join(
                name for name, known in zip(_PIECES, state.identity_known, strict=True) if known
            )
            or "none",
        },
        facts or {},
        options,
        new_offer_step,
        proposal_option,
        first_due,
        mark_vulnerable,
        expires_at,
        callback_on,
        present,
        identity_known,
    )


def option_facts(options: tuple[Option, ...]) -> dict[str, str]:
    facts = {}
    for o in options:
        if o.kind == "cash":
            facts[f"option:{o.id}"] = f"à vista por {o.total}"
        else:
            facts[f"option:{o.id}"] = (
                f"entrada de {o.down_payment} + {installments_text(o)}, total {o.total}"
            )
        if o.discount > 0:  # a real argument for the assistant to sell with
            facts[f"desconto:{o.id}"] = f"{discount_pct(o)}%"  # over the updated balance
    return facts


def debt_facts(state: EngineState) -> dict[str, str]:
    facts = {"creditor": state.creditor, "creditor_cnpj": state.creditor_cnpj}
    for q in state.quotes:
        facts[f"debt:{q.debt_id}"] = f"valor original {q.principal}; valor atualizado {q.balance}"
    return facts


def _present_offer(state: EngineState, signals: Signals, policy: Policy) -> Decision:
    options, _ = build_options(list(state.quotes), 0, policy)
    shown = tuple(options[:2])  # cash + first default installment count that fits the minimum
    facts = debt_facts(state) | option_facts(shown)
    return _decision(
        Action.PRESENT_OFFER,
        "R7",
        "identidade confirmada; apresenta as condições iniciais da dívida",
        state,
        signals,
        trigger=Trigger.IDENTITY_VERIFIED,
        facts=facts,
        options=shown,
        new_offer_step=0,
        present=True,
    )


def _no_open_debt(state: EngineState, signals: Signals) -> Decision:
    return _decision(
        Action.HANDOFF,
        "R5",
        "dívida não está mais em aberto; transfere para um atendente",
        state,
        signals,
        trigger=Trigger.HUMAN_REQUESTED,
    )


def _identify(state: EngineState, signals: Signals, policy: Policy, today: date) -> Decision:
    left = policy.max_verification_attempts - state.verification_attempts
    birth = (signals.birth_date or "").strip()
    cpf = (signals.cpf_prefix or "").strip()  # LLMs often emit "" for a missing field
    values = (normalize_birth_date(birth, today), normalize_cpf_prefix(cpf))
    expected = (state.birth_date, state.cpf_prefix)
    identifying = signals.intent == Intent.PROVIDE_IDENTITY
    # an unreadable piece ("1985", "12") is missing, not wrong: it never burns an attempt
    wrong = identifying and any(
        value is not None and value != want for value, want in zip(values, expected, strict=True)
    )
    # debtors answer in parts: a piece that matched in an earlier turn still counts
    known = (
        state.identity_known[0] or (identifying and values[0] == expected[0]),
        state.identity_known[1] or (identifying and values[1] == expected[1]),
    )
    if identifying and not wrong and all(known):
        if not state.quotes:
            return _no_open_debt(state, signals)
        return _present_offer(state, signals, policy)
    if not wrong:
        facts = {"attempts_left": str(left), "pedir": ASK_FOR}
        if identifying or any(known):
            facts["faltou"] = " e ".join(
                text for ok, text in zip(known, MISSING, strict=True) if not ok
            )
        return _decision(
            Action.ASK_IDENTITY,
            "R6",
            "sem identidade confirmada não há valores; pede data de nascimento e CPF",
            state,
            signals,
            facts=facts,
            identity_known=known,
        )
    if left <= 1:
        return _decision(
            Action.IDENTITY_LOCKED,
            "R7",
            "última tentativa de verificação errada; bloqueia a conversa",
            state,
            signals,
            trigger=Trigger.VERIFICATION_LOCKED,
            facts={"lock_hours": str(policy.verification_lock_hours)},
        )
    return _decision(
        Action.IDENTITY_FAILED,
        "R7",
        "dado de verificação incorreto; consome uma tentativa",
        state,
        signals,
        facts={"attempts_left": str(left - 1), "pedir": ASK_FOR},
        identity_known=known,
    )


def _fmt_local(moment: datetime) -> str:
    return f"{moment.astimezone(BUSINESS_TZ):%d/%m/%Y %H:%M}"


def _normalize_text(text: str) -> str:
    return re.sub(r"^\W+|\W+$", "", " ".join(text.casefold().split()))


def quote_in_message(quote: str, message: str) -> bool:
    q = _normalize_text(quote)
    return len(q) >= 3 and bool(
        re.search(rf"(?<!\w){re.escape(q)}(?!\w)", _normalize_text(message))
    )


def _options_at(
    state: EngineState,
    policy: Policy,
    step: int,
    *,
    extended: bool | None = None,
    installments: int | None = None,
    monthly_amount: Decimal | None = None,
    down_payment: Decimal | None = None,
) -> tuple[list[Option], list[str]]:
    return build_options(
        list(state.quotes),
        step,
        policy,
        monthly_amount=None if monthly_amount is None else Money.of(monthly_amount),
        down_payment=None if down_payment is None else Money.of(down_payment),
        installments=installments,
        extended=state.vulnerable if extended is None else extended,
    )


def _offers(
    state: EngineState,
    signals: Signals,
    action: Action,
    rule: str,
    why: str,
    options: tuple[Option, ...],
    *,
    extra: dict[str, str] | None = None,
    new_offer_step: int | None = None,
    mark_vulnerable: bool = False,
) -> Decision:
    rejected = Trigger.PROPOSAL_REJECTED if state.phase == Phase.AWAITING_CONFIRMATION else None
    return _decision(
        action,
        rule,
        why,
        state,
        signals,
        trigger=rejected,
        facts=option_facts(options) | (extra or {}),
        options=options,
        new_offer_step=new_offer_step,
        mark_vulnerable=mark_vulnerable,
        present=True,
    )


_EXITS = {"offer_human": "sim", "offer_callback": "sim"}


def _concede(state: EngineState, signals: Signals, policy: Policy) -> Decision:
    nxt = next_step(state.offer_step, policy)
    if state.offer_step_turn == state.turn:
        step, action, new, extra = state.offer_step, Action.PRESENT_OPTIONS, None, {}
        why = "um degrau por turno; mantém as condições atuais"
    elif nxt is None:
        step, action, new, extra = state.offer_step, Action.FLOOR_REACHED, None, _EXITS
        why = "última condição já apresentada; só repete as opções e oferece retorno ou humano"
    else:
        step, action, new, extra = nxt, Action.PRESENT_OPTIONS, nxt, {"improved": "sim"}
        why = "objeção ao valor; avança um degrau de desconto"
    options, _ = _options_at(state, policy, step)
    return _offers(
        state, signals, action, "R14", why, tuple(options), extra=extra, new_offer_step=new
    )


def _present(
    state: EngineState, signals: Signals, policy: Policy, expired: bool, vulnerable: bool
) -> Decision:
    step = state.offer_step
    p = state.open_proposal
    if vulnerable and state.phase == Phase.AWAITING_CONFIRMATION and p and not expired:
        return _decision(
            Action.INFO,
            "R12",
            "sinal de vulnerabilidade; mantém a proposta aberta e oferece atendimento humano",
            state,
            signals,
            facts={"summary": summary(p.option, list(state.quotes), p.first_due, p.expires_at)}
            | _EXITS,
            options=(p.option,),
            mark_vulnerable=True,
        )
    if vulnerable:
        options, _ = _options_at(state, policy, step, extended=True)
        longest, _ = _options_at(
            state, policy, step, extended=True, installments=policy.extended_max_installments
        )
        # the longest plan, when it respects the minimum installment, makes the turn visible
        options += [o for o in longest if o.kind == "installments" and o not in options]
        return _offers(
            state,
            signals,
            Action.PRESENT_OPTIONS,
            "R12",
            "sinal de vulnerabilidade; faixa estendida de parcelas e oferta de atendimento humano",
            tuple(options),
            extra=_EXITS,
            mark_vulnerable=True,
        )
    if signals.intent == Intent.PREFER_CASH:
        options, _ = _options_at(state, policy, step)
        return _offers(
            state,
            signals,
            Action.PRESENT_OPTIONS,
            "R15",
            "o devedor prefere pagar à vista; só a opção à vista",
            tuple(options[:1]),
        )
    down = signals.down_payment
    if down is None and signals.monthly_amount is not None:
        # "tenho 700 de entrada", then "pode ser 200 por mês": the entrada on the table still holds
        on_table = {o.down_payment for o in state.presented_options if o.kind == "installments"}
        if len(on_table) == 1:
            down = Decimal(on_table.pop().cents) / 100
    options, missing = _options_at(
        state,
        policy,
        step,
        installments=signals.installments,
        monthly_amount=signals.monthly_amount,
        down_payment=down,
    )
    if signals.installments is not None:  # the debtor named a plan: present just that one
        options = [
            o
            for o in options
            if o.kind == "installments" and len(o.installments) == signals.installments
        ] or options
    # the debtor asked to split: the plans that fit, not the cash option again ("1 or 2?")
    options = [o for o in options if o.kind == "installments"] or options
    extra = {"missing": ",".join(missing)} | _EXITS if missing else {}
    if signals.monthly_amount is not None:
        extra["debtor_monthly_amount"] = str(Money.of(signals.monthly_amount))
    if signals.down_payment is not None:
        extra["debtor_down_payment"] = str(Money.of(signals.down_payment))
    return _offers(
        state,
        signals,
        Action.PRESENT_OPTIONS,
        "R15",
        "ajusta as opções ao valor mensal, entrada ou parcelas do devedor, dentro da política",
        tuple(options),
        extra=extra,
    )


def _callback(state: EngineState, signals: Signals, today: date, max_days: int) -> Decision:
    when = normalize_future_date((signals.callback_date or "").strip(), today)
    if when is None or not today < when <= today + timedelta(days=max_days):
        return _decision(
            Action.CLARIFY,
            "R27",
            "data de retorno ausente, inválida ou fora do prazo; pede outra data",
            state,
            signals,
            facts={"reason": "callback_date_invalid"},
        )
    return _decision(
        Action.CALLBACK,
        "R27",
        "retorno agendado a pedido do devedor",
        state,
        signals,
        trigger=Trigger.CALLBACK,
        facts={"callback_date": f"{when:%d/%m/%Y}"},
        callback_on=when,
    )


def _default_first_due(policy: Policy, today: date) -> date:
    return add_business_days(today, policy.down_payment_due_business_days, policy.holidays)


def _pick(state: EngineState, signals: Signals) -> Option | None:
    shown = state.presented_options
    if (n := signals.option_number) is not None:
        shown = shown[n - 1 : n] if 1 <= n <= len(shown) else ()
    if signals.installments is not None:
        shown = tuple(
            o
            for o in shown
            if o.kind == "installments" and len(o.installments) == signals.installments
        )
    return shown[0] if len(shown) == 1 else None


def _accept(
    state: EngineState, signals: Signals, policy: Policy, now: datetime, today: date
) -> Decision:
    option = _pick(state, signals)
    p = state.open_proposal
    if state.phase == Phase.AWAITING_CONFIRMATION:
        n = signals.installments
        own = p is not None and p.option.kind == "installments" and len(p.option.installments) == n
        other = signals.option_number is not None and (p is None or option != p.option)
        if (n is None or own) and not other:
            return _confirm(state, signals)
        # "sim, 7x" / "sim, opção 2" must not confirm a different open proposal
        if (option is None or other) and p is not None:
            return _decision(
                Action.CLARIFY,
                "R19",
                "as parcelas citadas não são as da proposta aberta; repete a proposta",
                state,
                signals,
                facts={
                    "reason": "installments_differ",
                    "summary": summary(p.option, list(state.quotes), p.first_due, p.expires_at),
                },
                options=(p.option,),
            )
    if option is None or option.step > state.offer_step:
        return _decision(
            Action.CLARIFY,
            "R16",
            "não há uma opção única e válida para aceitar; pergunta qual",
            state,
            signals,
            facts=option_facts(state.presented_options) | {"reason": "ambiguous_option"},
            options=state.presented_options,
        )
    if validate(option, list(state.quotes), policy, state.vulnerable):  # priced on another day
        return _reoffer(
            state,
            signals,
            policy,
            "R16",
            "condições recalculadas; apresenta as opções válidas agora",
        )
    raw_due = (signals.first_due_date or "").strip()
    first_due = (
        normalize_future_date(raw_due, today) if raw_due else _default_first_due(policy, today)
    )
    limit = today + timedelta(days=policy.max_first_due_days)
    if first_due is None or not today <= first_due <= limit:
        return _decision(
            Action.CLARIFY,
            "R20",
            "primeiro vencimento fora da janela permitida; pede outra data",
            state,
            signals,
            facts={
                "reason": "first_due_out_of_range",
                "first_due_out_of_range": f"até {policy.max_first_due_days} dias de hoje",
            },
        )
    expires_at = now + timedelta(hours=policy.proposal_ttl_hours)
    return _decision(
        Action.PROPOSE,
        "R18",
        "opção escolhida entre as válidas do degrau atual; prepara a proposta para confirmação",
        state,
        signals,
        trigger=Trigger.PROPOSAL_PREPARED,
        facts={
            "summary": summary(option, list(state.quotes), first_due, expires_at),
            "expires_at": _fmt_local(expires_at),
        },
        options=(option,),
        proposal_option=option,
        first_due=first_due,
        expires_at=expires_at,
    )


def _reoffer(
    state: EngineState,
    signals: Signals,
    policy: Policy,
    rule: str = "R19",
    why: str = "proposta vencida",
) -> Decision:
    options, _ = _options_at(state, policy, state.offer_step)
    return _offers(
        state,
        signals,
        Action.PRESENT_OPTIONS,
        rule,
        f"{why}; apresenta as opções novamente",
        tuple(options),
    )


def _confirm(state: EngineState, signals: Signals) -> Decision:
    p = state.open_proposal
    quote = signals.confirmation_quote or ""
    if (
        p is None
        or p.created_turn >= state.turn
        or not quote_in_message(quote, state.last_debtor_message)
    ):
        return _decision(
            Action.CLARIFY,
            "R19",
            "sem confirmação literal de uma proposta de turno anterior; pede um sim explícito",
            state,
            signals,
            facts={"reason": "no_explicit_yes"},
        )
    return _decision(
        Action.CONFIRM,
        "R19",
        "confirmação literal da proposta aberta e dentro da validade; fecha o acordo",
        state,
        signals,
        trigger=Trigger.AGREEMENT_CONFIRMED,
        facts={
            "down_payment": str(p.option.down_payment),
            "first_due": f"{p.first_due:%d/%m/%Y}",
            "payment": "à vista" if p.option.kind == "cash" else "parcelado",
            "summary": summary(
                p.option, list(state.quotes), p.first_due, p.expires_at, with_validity=False
            ),
        },
    )


def _info(state: EngineState, signals: Signals) -> Decision:
    p = state.open_proposal
    if p is not None:
        return _decision(
            Action.INFO,
            "R11",
            "pedido de informação; repete a proposta aberta",
            state,
            signals,
            facts=debt_facts(state)
            | {"summary": summary(p.option, list(state.quotes), p.first_due, p.expires_at)},
            options=(p.option,),
        )
    return _decision(
        Action.INFO,
        "R11",
        "mensagem sem pedido reconhecido; repete as opções"
        if signals.intent == Intent.OTHER
        else "pedido de informação; repete as opções apresentadas",
        state,
        signals,
        facts=debt_facts(state) | option_facts(state.presented_options),
        options=state.presented_options,
    )


def _counteroffer(state: EngineState, signals: Signals, policy: Policy, expired: bool) -> Decision:
    # R28: terms that fit the policy are offered at once; the rest is saved for a person
    if (
        signals.counteroffer_total is not None
        and signals.down_payment is None
        and (signals.monthly_amount is not None or signals.installments is not None)
    ):  # "pago 500 e o resto em parcelas de 50": the 500 is the entrada, not the price
        signals = signals.model_copy(
            update={"down_payment": signals.counteroffer_total, "counteroffer_total": None}
        )
    terms = (signals.down_payment, signals.monthly_amount, signals.installments)
    total = signals.counteroffer_total
    if total is None and terms != (None, None, None):
        offered = _present(state, signals, policy, expired, False)
        closest = [
            o
            for o in offered.options
            if o.kind == "installments" and o not in state.presented_options
        ]
        if "missing" not in offered.facts or closest:  # it fits, or a new plan to talk about
            return offered
    if total is not None and terms == (None, None, None):
        said = {"counteroffer_total": str(Money.of(total))}
        cash = _options_at(state, policy, state.offer_step)[0][0]
        if Money.of(total) >= cash.total:  # enough to pay in full: that is the cash option
            cash_only = signals.model_copy(
                update={"intent": Intent.PREFER_CASH, "counteroffer_total": None}
            )
            return _present(state, cash_only, policy, expired, False)
        on_table = {o.down_payment for o in state.presented_options if o.kind == "installments"}
        if Money.of(total) not in on_table:  # first, the amount as entrada and the rest in parts
            as_down = signals.model_copy(
                update={
                    "intent": Intent.PREFER_INSTALLMENTS,
                    "down_payment": total,
                    "counteroffer_total": None,
                }
            )
            offered = _present(state, as_down, policy, expired, False)
            if "missing" not in offered.facts:
                return replace(offered, facts=offered.facts | said)
    amounts = {
        "counteroffer_down_payment": signals.down_payment,
        "counteroffer_monthly_amount": signals.monthly_amount,
        "counteroffer_total": signals.counteroffer_total,
    }
    facts = {k: str(Money.of(v)) for k, v in amounts.items() if v is not None}
    if signals.installments is not None:
        facts["counteroffer_installments"] = str(signals.installments)
    facts["counteroffer"] = signals.reason or "proposta do devedor fora das condições disponíveis"
    return _decision(
        Action.COUNTEROFFER,
        "R28",
        "proposta do devedor fora da política; registra para a equipe e segue a conversa",
        state,
        signals,
        facts=facts,
    )


def _negotiate(state: EngineState, signals: Signals, policy: Policy, now: datetime) -> Decision:
    today = now.astimezone(BUSINESS_TZ).date()
    p = state.open_proposal
    expired = state.phase == Phase.AWAITING_CONFIRMATION and p is not None and now >= p.expires_at
    # R12 follows the signal, not the intent label (a debtor can object and mention illness)
    vulnerable = signals.intent == Intent.VULNERABILITY or (
        signals.vulnerability is not None
        and not state.vulnerable
        and signals.intent != Intent.CALLBACK
    )
    match signals.intent:
        case _ if vulnerable:
            return _present(state, signals, policy, expired, True)
        case Intent.REJECT | Intent.PRICE_OBJECTION:
            return _concede(state, signals, policy)
        case Intent.MONTHLY_AMOUNT | Intent.PREFER_INSTALLMENTS | Intent.PREFER_CASH:
            return _present(state, signals, policy, expired, False)
        case Intent.COUNTEROFFER:
            return _counteroffer(state, signals, policy, expired)
        case Intent.CALLBACK:
            return _callback(state, signals, today, policy.max_callback_days)
        case _ if expired:
            return _reoffer(state, signals, policy)
        case Intent.ACCEPT:
            return _accept(state, signals, policy, now, today)
        case _:
            return _info(state, signals)


def _resume(state: EngineState, signals: Signals) -> Decision:
    # the debtor's own words, as for the "sim" (R19): a model guessing never undoes a handoff
    if not quote_in_message(signals.confirmation_quote or "", state.last_debtor_message):
        return _decision(
            Action.CLARIFY,
            "R29",
            "retomada sem as palavras do devedor na mensagem; mantém a pausa",
            state,
            signals,
            facts={"reason": "resume_unclear"},
        )
    return _decision(
        Action.RESUME,
        "R29",
        "o devedor pediu para voltar a negociar; retoma a negociação",
        state,
        signals,
        trigger=Trigger.DEBTOR_RESUMED,
    )


def decide(state: EngineState, signals: Signals, policy: Policy, now: datetime) -> Decision:
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    today = now.astimezone(BUSINESS_TZ).date()
    if signals.intent == Intent.OPT_OUT:
        return _decision(
            Action.OPT_OUT,
            "R4",
            "o devedor pediu para não ser mais contatado; encerra",
            state,
            signals,
            trigger=Trigger.OPTED_OUT,
        )
    if signals.intent == Intent.HUMAN:
        return _decision(
            Action.HANDOFF,
            "R23",
            "o devedor pediu atendimento humano; transfere",
            state,
            signals,
            trigger=Trigger.HUMAN_REQUESTED,
        )
    if signals.intent == Intent.RESUME and state.phase in PAUSED:
        return _resume(state, signals)
    if state.phase not in (Phase.IDENTIFICATION, Phase.NEGOTIATION, Phase.AWAITING_CONFIRMATION):
        raise ValueError(f"decide does not handle phase {state.phase}")
    if signals.intent == Intent.THIRD_PARTY:
        return _decision(
            Action.CLOSE_THIRD_PARTY,
            "R8",
            "quem respondeu não é o devedor; encerra sem revelar dados",
            state,
            signals,
            trigger=Trigger.THIRD_PARTY,
        )
    if state.phase == Phase.IDENTIFICATION:
        decision = _identify(state, signals, policy, today)
        if signals.vulnerability is not None or signals.intent == Intent.VULNERABILITY:
            decision = replace(decision, mark_vulnerable=True)  # marks only; reveals nothing
        return decision
    if not state.quotes:  # another conversation closed an agreement on the debt
        return _no_open_debt(state, signals)
    if signals.intent in (Intent.DISPUTE, Intent.ALREADY_PAID):
        return _decision(
            Action.HANDOFF,
            "R22",
            "o devedor contesta a dívida ou diz que já pagou; transfere para análise",
            state,
            signals,
            trigger=Trigger.DISPUTED,
        )
    return _negotiate(state, signals, policy, now)
