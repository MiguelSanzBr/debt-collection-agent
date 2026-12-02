import copy
from datetime import UTC, date, datetime, timedelta

from collector.domain.models import (
    Agreement,
    AuditEvent,
    Conversation,
    Debt,
    Debtor,
    DecisionRow,
    Message,
    Proposal,
    UsageRow,
)
from collector.domain.money import Money


class FixedClock:
    def __init__(self, at: datetime) -> None:
        assert at.tzinfo is not None, "FixedClock exige datetime com fuso"
        self._at = at.astimezone(UTC)

    def now(self) -> datetime:
        return self._at

    def advance(self, **delta: float) -> None:
        self._at += timedelta(**delta)


# shortcut: fake sem chaves estrangeiras; a suíte de contrato salva os pais antes, e o SqlStore
# aplica FK
class InMemoryStore:
    def __init__(self) -> None:
        self.debtors: dict[str, Debtor] = {}
        self.debts: dict[str, Debt] = {}
        self.conversations: dict[str, Conversation] = {}
        self.messages: list[Message] = []
        self.events: list[AuditEvent] = []
        self.proposals: dict[str, Proposal] = {}
        self.agreements: dict[str, Agreement] = {}
        self.usage: list[UsageRow] = []
        self.decisions: list[DecisionRow] = []

    async def get_debtor(self, debtor_id: str) -> Debtor | None:
        return copy.deepcopy(self.debtors.get(debtor_id))

    async def save_debtor(self, debtor: Debtor) -> None:
        self.debtors[debtor.id] = copy.deepcopy(debtor)

    async def list_debts(self, debtor_id: str) -> list[Debt]:
        debts = [d for d in self.debts.values() if d.debtor_id == debtor_id]
        return copy.deepcopy(sorted(debts, key=lambda d: (d.due_date, d.id)))

    async def save_debt(self, debt: Debt) -> None:
        self.debts[debt.id] = copy.deepcopy(debt)

    async def get_conversation(self, conversation_id: str) -> Conversation | None:
        return copy.deepcopy(self.conversations.get(conversation_id))

    async def save_conversation(self, conversation: Conversation) -> None:
        self.conversations[conversation.id] = copy.deepcopy(conversation)

    async def add_message(self, message: Message) -> None:
        self.messages.append(copy.deepcopy(message))

    async def list_messages(self, conversation_id: str) -> list[Message]:
        rows = [m for m in self.messages if m.conversation_id == conversation_id]
        return copy.deepcopy(sorted(rows, key=lambda m: (m.turn, m.created_at, m.role != "debtor")))

    async def add_event(self, event: AuditEvent) -> None:
        self.events.append(copy.deepcopy(event))

    async def list_events(
        self, conversation_id: str | None = None, trace_id: str | None = None
    ) -> list[AuditEvent]:
        return _filter(self.events, conversation_id, trace_id)

    async def save_proposal(self, proposal: Proposal) -> None:
        self.proposals[proposal.id] = copy.deepcopy(proposal)

    async def get_proposal(self, proposal_id: str) -> Proposal | None:
        return copy.deepcopy(self.proposals.get(proposal_id))

    async def open_proposal(self, conversation_id: str) -> Proposal | None:
        open_ = [
            p
            for p in self.proposals.values()
            if p.conversation_id == conversation_id and p.status == "open"
        ]
        return copy.deepcopy(max(reversed(open_), key=lambda p: p.created_turn, default=None))

    async def create_agreement(self, agreement: Agreement) -> Agreement:
        for existing in self.agreements.values():
            if existing.proposal_id == agreement.proposal_id:
                return copy.deepcopy(existing)
        if agreement.id in self.agreements:
            raise ValueError(f"agreement {agreement.id} belongs to another proposal")
        self.agreements[agreement.id] = copy.deepcopy(agreement)
        return agreement

    async def get_agreement(self, agreement_id: str) -> Agreement | None:
        return copy.deepcopy(self.agreements.get(agreement_id))

    async def save_agreement(self, agreement: Agreement) -> None:
        self.agreements[agreement.id] = copy.deepcopy(agreement)

    async def add_usage(self, usage: UsageRow) -> None:
        self.usage.append(copy.deepcopy(usage))

    async def list_usage(
        self, trace_id: str | None = None, conversation_id: str | None = None
    ) -> list[UsageRow]:
        return _filter(self.usage, conversation_id, trace_id)

    async def add_decision(self, decision: DecisionRow) -> None:
        self.decisions.append(copy.deepcopy(decision))

    async def list_decisions(
        self, conversation_id: str | None = None, trace_id: str | None = None
    ) -> list[DecisionRow]:
        return _filter(self.decisions, conversation_id, trace_id)

    async def commit(self) -> None:
        pass


def _filter[T: AuditEvent | UsageRow | DecisionRow](
    rows: list[T], conversation_id: str | None, trace_id: str | None
) -> list[T]:
    return [
        copy.deepcopy(r)
        for r in rows
        if (conversation_id is None or r.conversation_id == conversation_id)
        and (trace_id is None or r.trace_id == trace_id)
    ]


class FakePayment:
    async def create_charge(self, agreement_id: str, amount: Money, due: date) -> str:
        return f"PIX-{agreement_id}"
