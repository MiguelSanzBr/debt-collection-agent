import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from enum import StrEnum

from collector.domain.clock import BUSINESS_TZ
from collector.domain.dates import add_business_days
from collector.domain.money import Money
from collector.domain.offers import DebtQuote, Option, build_options, next_step, summary
from collector.domain.phases import Phase, Trigger
from collector.domain.policy import Policy
from collector.domain.signals import Intent, Signals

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
    CLARIFY = "clarify"
    INFO = "info"
    HANDOFF = "handoff"
    CALLBACK = "callback"
    OPT_OUT = "opt_out"


@dataclass(frozen=True)
class OpenProposal:
    id: str
    option_id: str
    created_turn: int
    expires_at: datetime
    first_due: date | None = None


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
    presented_option_ids: tuple[str, ...]
    open_proposal: OpenProposal | None
    last_debtor_message: str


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
    proposal_option_id: str | None = None
    first_due: date | None = None
    mark_vulnerable: bool = False


_BR_DATE = re.compile(r"\s*(\d{1,2})([/.-])(\d{1,2})\2(\d{2}|\d{4})\s*")
_ISO_DATE = re.compile(r"\s*(\d{4})-(\d{2})-(\d{2})\s*")


def normalize_birth_date(text: str, today: date) -> date | None:
    if m := _ISO_DATE.fullmatch(text):
        year, month, day = (int(g) for g in m.groups())
    elif m := _BR_DATE.fullmatch(text):
        day, month, year = int(m[1]), int(m[3]), int(m[4])
        if len(m[4]) == 2:
            # shortcut: 2-digit years never mean 19xx for people under 20 nor 20xx past
            # the current year; centenarians read wrong, ask for 4 digits if that matters.
            year += 1900 if year > today.year % 100 else 2000
    else:
        return None
    try:
        return date(year, month, day)
    except ValueError:
        return None


def normalize_cpf_prefix(text: str) -> str | None:
    digits = re.sub(r"\D", "", text)
    return digits[:3] if len(digits) >= 3 else None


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
    proposal_option_id: str | None = None,
    first_due: date | None = None,
    mark_vulnerable: bool = False,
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
        },
        facts or {},
        options,
        new_offer_step,
        proposal_option_id,
        first_due,
        mark_vulnerable,
    )


def _installments_text(o: Option) -> str:
    first, last, n = o.installments[0], o.installments[-1], len(o.installments)
    if first == last:
        return f"{n}x de {first}"
    return f"{n}x ({n - 1} de {first} e a última de {last})"  # split puts the remainder last


def _option_facts(options: tuple[Option, ...]) -> dict[str, str]:
    facts = {}
    for o in options:
        if o.kind == "cash":
            facts[f"option:{o.id}"] = f"à vista por {o.total}"
        else:
            facts[f"option:{o.id}"] = (
                f"entrada de {o.down_payment} + {_installments_text(o)}, total {o.total}"
            )
    return facts


def _present_offer(state: EngineState, signals: Signals, policy: Policy) -> Decision:
    options, _ = build_options(list(state.quotes), 0, policy)
    shown = tuple(options[:2])  # cash + first default installment count that fits the minimum
    facts = {"creditor": state.creditor, "creditor_cnpj": state.creditor_cnpj}
    for q in state.quotes:
        facts[f"debt:{q.debt_id}"] = f"valor original {q.principal}; valor atualizado {q.balance}"
    facts |= _option_facts(shown)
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
    )


def _identify(state: EngineState, signals: Signals, policy: Policy, today: date) -> Decision:
    left = policy.max_verification_attempts - state.verification_attempts
    if signals.intent == Intent.THIRD_PARTY:
        return _decision(
            Action.CLOSE_THIRD_PARTY,
            "R8",
            "quem respondeu não é o devedor; encerra sem revelar dados",
            state,
            signals,
            trigger=Trigger.THIRD_PARTY,
        )
    birth = (signals.birth_date or "").strip()
    cpf = (signals.cpf_prefix or "").strip()  # LLMs often emit "" for a missing field
    provided = (
        (birth, normalize_birth_date(birth, today)),
        (cpf, normalize_cpf_prefix(cpf)),
    )
    expected = (state.birth_date, state.cpf_prefix)
    wrong = any(
        raw and value != want for (raw, value), want in zip(provided, expected, strict=True)
    )
    both_right = all(value == want for (_, value), want in zip(provided, expected, strict=True))
    if signals.intent == Intent.PROVIDE_IDENTITY and both_right:
        return _present_offer(state, signals, policy)
    if signals.intent != Intent.PROVIDE_IDENTITY or not wrong:
        return _decision(
            Action.ASK_IDENTITY,
            "R6",
            "sem identidade confirmada não há valores; pede data de nascimento e CPF",
            state,
            signals,
            facts={"attempts_left": str(left)},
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
        facts={"attempts_left": str(left - 1)},
    )


def _fmt_local(moment: datetime) -> str:
    return f"{moment.astimezone(BUSINESS_TZ):%d/%m/%Y %H:%M}"


def _normalize_text(text: str) -> str:
    return re.sub(r"^\W+|\W+$", "", " ".join(text.casefold().split()))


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


def _find_option(state: EngineState, policy: Policy, option_id: str | None) -> Option | None:
    if option_id is None:
        return None
    m = re.fullmatch(r"inst:\d+:(\d+)", option_id)
    built, _ = _options_at(state, policy, state.offer_step, installments=int(m[1]) if m else None)
    return next((o for o in built if o.id == option_id), None)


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
        facts=_option_facts(options) | (extra or {}),
        options=options,
        new_offer_step=new_offer_step,
        mark_vulnerable=mark_vulnerable,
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
        step, action, new, extra = nxt, Action.PRESENT_OPTIONS, nxt, {}
        why = "objeção ao valor; avança um degrau de desconto"
    options, _ = _options_at(state, policy, step)
    return _offers(
        state, signals, action, "R14", why, tuple(options), extra=extra, new_offer_step=new
    )


def _present(state: EngineState, signals: Signals, policy: Policy) -> Decision:
    step = state.offer_step
    if signals.intent == Intent.VULNERABILITY:
        options, _ = _options_at(state, policy, step, extended=True)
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
    options, missing = _options_at(
        state,
        policy,
        step,
        installments=signals.installments,
        monthly_amount=signals.monthly_amount,
        down_payment=signals.down_payment,
    )
    extra = {"missing": ",".join(missing)} | _EXITS if missing else {}
    return _offers(
        state,
        signals,
        Action.PRESENT_OPTIONS,
        "R15",
        "ajusta as opções ao valor mensal, entrada ou parcelas do devedor, dentro da política",
        tuple(options),
        extra=extra,
    )


def _callback(state: EngineState, signals: Signals, today: date) -> Decision:
    when = normalize_birth_date((signals.callback_date or "").strip(), today)
    if when is None or when < today:
        return _decision(
            Action.CLARIFY,
            "R21",
            "data de retorno ausente, inválida ou no passado; pede uma data futura",
            state,
            signals,
        )
    return _decision(
        Action.CALLBACK,
        "R21",
        "o devedor pediu retorno em outra data; agenda",
        state,
        signals,
        trigger=Trigger.CALLBACK,
        facts={"callback_date": f"{when:%d/%m/%Y}"},
    )


def _default_first_due(policy: Policy, today: date) -> date:
    return add_business_days(today, policy.down_payment_due_business_days, policy.holidays)


def _accept(
    state: EngineState, signals: Signals, policy: Policy, now: datetime, today: date
) -> Decision:
    if state.phase == Phase.AWAITING_CONFIRMATION:
        return _confirm(state, signals, policy, now, today)
    ids = state.presented_option_ids
    option_id: str | None = None
    if signals.installments is not None:
        option_id = f"inst:{state.offer_step}:{signals.installments}"
    elif len(ids) == 1:
        option_id = ids[0]
    option = _find_option(state, policy, option_id)
    if option is None:
        options, _ = _options_at(state, policy, state.offer_step)
        return _decision(
            Action.CLARIFY,
            "R16",
            "não há uma opção única e válida para aceitar; pergunta qual",
            state,
            signals,
            facts=_option_facts(tuple(options)),
        )
    raw_due = (signals.first_due_date or "").strip()
    first_due = (
        normalize_birth_date(raw_due, today) if raw_due else _default_first_due(policy, today)
    )
    limit = today + timedelta(days=policy.max_first_due_days)
    if first_due is None or not today <= first_due <= limit:
        return _decision(
            Action.CLARIFY,
            "R20",
            "primeiro vencimento fora da janela permitida; pede outra data",
            state,
            signals,
            facts={"first_due_out_of_range": f"até {policy.max_first_due_days} dias de hoje"},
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
        proposal_option_id=option.id,
        first_due=first_due,
    )


def _open_proposal(
    state: EngineState, policy: Policy, today: date
) -> tuple[OpenProposal, Option, date] | None:
    p = state.open_proposal
    option = _find_option(state, policy, p.option_id if p else None)
    if p is None or option is None:
        return None
    return p, option, p.first_due or _default_first_due(policy, today)


def _confirm(
    state: EngineState, signals: Signals, policy: Policy, now: datetime, today: date
) -> Decision:
    p = state.open_proposal
    if p is not None and now >= p.expires_at:
        options, _ = _options_at(state, policy, state.offer_step)
        return _offers(
            state,
            signals,
            Action.PRESENT_OPTIONS,
            "R19",
            "proposta vencida; apresenta as opções novamente",
            tuple(options),
        )
    quote = _normalize_text(signals.confirmation_quote or "")
    view = _open_proposal(state, policy, today)
    if (
        view is None
        or view[0].created_turn >= state.turn
        or len(quote) < 3
        or quote not in _normalize_text(state.last_debtor_message)
    ):
        return _decision(
            Action.CLARIFY,
            "R19",
            "sem confirmação literal de uma proposta de turno anterior; pede um sim explícito",
            state,
            signals,
        )
    _, option, first_due = view
    return _decision(
        Action.CONFIRM,
        "R19",
        "confirmação literal da proposta aberta e dentro da validade; fecha o acordo",
        state,
        signals,
        trigger=Trigger.AGREEMENT_CONFIRMED,
        facts={"down_payment": str(option.down_payment), "first_due": f"{first_due:%d/%m/%Y}"},
    )


def _info(state: EngineState, signals: Signals, policy: Policy, today: date) -> Decision:
    view = _open_proposal(state, policy, today)
    if view is not None:
        p, option, first_due = view
        return _decision(
            Action.INFO,
            "R13",
            "pedido de informação; repete a proposta aberta",
            state,
            signals,
            facts={"summary": summary(option, list(state.quotes), first_due, p.expires_at)},
            options=(option,),
        )
    options, _ = _options_at(state, policy, state.offer_step)
    return _decision(
        Action.INFO,
        "R13",
        "pedido de informação; repete as opções atuais",
        state,
        signals,
        facts=_option_facts(tuple(options)),
        options=tuple(options),
    )


def _negotiate(state: EngineState, signals: Signals, policy: Policy, now: datetime) -> Decision:
    today = now.astimezone(BUSINESS_TZ).date()
    match signals.intent:
        case Intent.REJECT | Intent.PRICE_OBJECTION:
            return _concede(state, signals, policy)
        case (
            Intent.MONTHLY_AMOUNT
            | Intent.PREFER_INSTALLMENTS
            | Intent.PREFER_CASH
            | Intent.VULNERABILITY
        ):
            return _present(state, signals, policy)
        case Intent.CALLBACK:
            return _callback(state, signals, today)
        case Intent.ACCEPT:
            return _accept(state, signals, policy, now, today)
        case _:
            return _info(state, signals, policy, today)


def decide(state: EngineState, signals: Signals, policy: Policy, now: datetime) -> Decision:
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
    if state.phase == Phase.IDENTIFICATION:
        return _identify(state, signals, policy, today)
    if state.phase not in (Phase.NEGOTIATION, Phase.AWAITING_CONFIRMATION):
        raise ValueError(f"decide does not handle phase {state.phase}")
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
