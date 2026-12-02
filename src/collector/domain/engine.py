import re
from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum

from collector.domain.clock import BUSINESS_TZ
from collector.domain.offers import DebtQuote, Option, build_options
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


_BR_DATE = re.compile(r"\s*(\d{1,2})/(\d{1,2})/(\d{2}|\d{4})\s*")
_ISO_DATE = re.compile(r"\s*(\d{4})-(\d{2})-(\d{2})\s*")


def normalize_birth_date(text: str, today: date) -> date | None:
    if m := _ISO_DATE.fullmatch(text):
        year, month, day = (int(g) for g in m.groups())
    elif m := _BR_DATE.fullmatch(text):
        day, month, year = int(m[1]), int(m[2]), int(m[3])
        if len(m[3]) == 2:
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
    **extra: object,
) -> Decision:
    return Decision(
        action,
        (rule,),
        trigger,
        f"{rule}: {explanation}",
        {"phase": state.phase, "intent": signals.intent, "turn": str(state.turn)},
        facts or {},
        **extra,  # type: ignore[arg-type]
    )


def _present_offer(state: EngineState, signals: Signals, policy: Policy) -> Decision:
    options, _ = build_options(list(state.quotes), 0, policy)
    shown = tuple(options[:2])  # cash + first default installment count that fits the minimum
    facts = {"creditor": state.creditor, "creditor_cnpj": state.creditor_cnpj}
    for q in state.quotes:
        facts[f"debt:{q.debt_id}"] = f"valor original {q.principal}; valor atualizado {q.balance}"
    for o in shown:
        if o.kind == "cash":
            facts[f"option:{o.id}"] = f"à vista por {o.total}"
        else:
            facts[f"option:{o.id}"] = (
                f"entrada de {o.down_payment} + {len(o.installments)}x de "
                f"{max(o.installments)}, total {o.total}"
            )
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
    provided = (
        (signals.birth_date, normalize_birth_date(signals.birth_date or "", today)),
        (signals.cpf_prefix, normalize_cpf_prefix(signals.cpf_prefix or "")),
    )
    expected = (state.birth_date, state.cpf_prefix)
    wrong = any(
        raw is not None and value != want
        for (raw, value), want in zip(provided, expected, strict=True)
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
    if state.phase in (Phase.NEGOTIATION, Phase.AWAITING_CONFIRMATION) and signals.intent in (
        Intent.DISPUTE,
        Intent.ALREADY_PAID,
    ):
        return _decision(
            Action.HANDOFF,
            "R22",
            "o devedor contesta a dívida ou diz que já pagou; transfere para análise",
            state,
            signals,
            trigger=Trigger.DISPUTED,
        )
    raise NotImplementedError("negotiation rules arrive in task 2.4")
