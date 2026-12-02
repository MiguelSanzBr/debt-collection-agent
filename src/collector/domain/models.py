from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Literal

from collector.domain.money import Money
from collector.domain.offers import Option
from collector.domain.phases import Phase


@dataclass
class Debtor:
    id: str
    name: str
    first_name: str
    cpf_prefix: str
    birth_date: date
    opted_out: bool
    locked_until: datetime | None


@dataclass
class Debt:
    id: str
    debtor_id: str
    creditor: str
    creditor_cnpj: str
    contract: str
    principal: Money
    due_date: date
    status: Literal["open", "in_agreement", "disputed", "paid"]


@dataclass
class Conversation:
    id: str
    debtor_id: str
    phase: Phase
    turn: int
    verification_attempts: int
    offer_step: int
    offer_step_turn: int
    presented_options: tuple[Option, ...]
    vulnerable: bool
    outcome: str | None
    created_at: datetime
    closed_at: datetime | None
    # identity pieces that already matched (R7); flags only, the values are never stored
    birth_confirmed: bool = False
    cpf_confirmed: bool = False


@dataclass(frozen=True)
class Message:
    conversation_id: str
    turn: int
    role: Literal["debtor", "agent"]
    content: str
    trace_id: str
    created_at: datetime
    raw: str | None


@dataclass
class Proposal:
    id: str
    conversation_id: str
    debt_ids: tuple[str, ...]
    option: Option
    first_due: date
    policy_version: str
    prompt_id: str
    created_turn: int
    expires_at: datetime
    status: Literal["open", "accepted", "rejected"]


@dataclass
class Agreement:
    id: str
    proposal_id: str
    status: Literal["awaiting_down_payment", "active", "paid", "broken"]
    pix_code: str
    down_payment_due: date
    created_at: datetime


@dataclass(frozen=True)
class AuditEvent:
    conversation_id: str
    trace_id: str
    turn: int
    kind: str
    payload: dict[str, Any]
    created_at: datetime


@dataclass(frozen=True)
class UsageRow:
    trace_id: str
    conversation_id: str
    turn: int
    component: str
    model_spec: str
    prompt_id: str
    policy_version: str
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    cost_micro_usd: int
    created_at: datetime


@dataclass(frozen=True)
class DecisionRow:
    conversation_id: str
    turn: int
    trace_id: str
    action: str
    rule_ids: tuple[str, ...]
    explanation: str
    inputs: dict[str, str]
    facts: dict[str, str]
    signals: dict[str, Any]
    interpreter_model: str
    router_note: str
    policy_version: str
    engine_version: str
    created_at: datetime
