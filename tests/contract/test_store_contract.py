from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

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
from collector.domain.offers import Option
from collector.domain.phases import Phase
from collector.domain.ports import PaymentPort, Store
from tests.fakes import FakePayment, InMemoryStore

NOW = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)


@pytest.fixture(params=["memory"])
def store(request) -> Store:
    # a implementação SQL entra aqui como mais um parâmetro, sem mudar os testes
    return InMemoryStore()


def make_debtor(id="d1"):
    return Debtor(id, "Maria Silva", "Maria", "123", date(1985, 3, 12), False, None)


def make_debt(id="x1", debtor_id="d1"):
    return Debt(id, debtor_id, "Banco X", "00.000.000/0001-00", "C-1", Money(100_00),
                date(2026, 1, 10), "open")  # fmt: skip


def make_conversation(id="c1", debtor_id="d1"):
    return Conversation(id, debtor_id, Phase.OPENING, 0, 0, 0, 0, (), False, None, NOW, None)


def make_proposal(id, conversation_id="c1", turn=1, status="open"):
    option = Option("cash:0", "cash", 0, Decimal("0.1"), Money(90_00), Money(90_00), ())
    return Proposal(id, conversation_id, ("x1",), option, date(2026, 12, 10), "0001",
                    "negotiation/0001", turn, NOW + timedelta(days=1), status)  # fmt: skip


def make_event(trace_id, conversation_id="c1", turn=1):
    return AuditEvent(conversation_id, trace_id, turn, "tool_call", {"k": 1}, NOW)


def make_usage(trace_id, conversation_id):
    return UsageRow(trace_id, conversation_id, 1, "negotiator", "m", "p", "0001",
                    10, 5, 0, 0, 123, NOW)  # fmt: skip


async def test_roundtrip_debtor_and_debts(store):
    assert await store.get_debtor("d1") is None
    await store.save_debtor(make_debtor())
    await store.save_debt(make_debt("x1"))
    await store.save_debt(make_debt("x2", "other"))
    assert await store.get_debtor("d1") == make_debtor()
    assert await store.list_debts("d1") == [make_debt("x1")]
    conversation = make_conversation()
    await store.save_conversation(conversation)
    assert await store.get_conversation("c1") == conversation
    assert await store.get_conversation("nope") is None
    message = Message("c1", 1, "debtor", "oi", "t1", NOW, None)
    await store.add_message(message)
    assert await store.list_messages("c1") == [message]
    assert await store.list_messages("other") == []
    await store.commit()


async def test_create_agreement_is_idempotent(store):
    first = Agreement("a1", "p1", "awaiting_down_payment", "pix1", date(2026, 12, 10), NOW)
    again = Agreement("a2", "p1", "awaiting_down_payment", "pix2", date(2026, 12, 10), NOW)
    assert await store.create_agreement(first) == first
    assert await store.create_agreement(again) == first
    assert await store.get_agreement("a2") is None
    assert await store.get_agreement("a1") == first
    first.status = "active"
    await store.save_agreement(first)
    assert (await store.get_agreement("a1")).status == "active"


async def test_open_proposal_returns_latest_open(store):
    assert await store.open_proposal("c1") is None
    await store.save_proposal(make_proposal("p1", turn=1))
    await store.save_proposal(make_proposal("p2", turn=3))
    await store.save_proposal(make_proposal("p3", turn=5, status="rejected"))
    await store.save_proposal(make_proposal("p4", conversation_id="other", turn=9))
    assert (await store.open_proposal("c1")).id == "p2"
    assert (await store.get_proposal("p3")).status == "rejected"
    assert await store.get_proposal("nope") is None


async def test_events_filter_by_trace(store):
    await store.add_event(make_event("t1"))
    await store.add_event(make_event("t2"))
    await store.add_event(make_event("t3", conversation_id="c2"))
    assert [e.trace_id for e in await store.list_events(trace_id="t2")] == ["t2"]
    assert [e.trace_id for e in await store.list_events(conversation_id="c1")] == ["t1", "t2"]
    assert len(await store.list_events()) == 3
    decision = DecisionRow("c1", 1, "t1", "offer", ("r1",), "why", {"a": "1"}, {"b": "2"}, {},
                           "m", "note", "0001", "e1", NOW)  # fmt: skip
    await store.add_decision(decision)
    assert await store.list_decisions(trace_id="t1") == [decision]
    assert await store.list_decisions(trace_id="t9") == []
    assert await store.list_decisions(conversation_id="c1") == [decision]
    assert await store.list_decisions() == [decision]


async def test_usage_filter_by_conversation(store):
    await store.add_usage(make_usage("t1", "c1"))
    await store.add_usage(make_usage("t2", "c2"))
    assert [u.trace_id for u in await store.list_usage(conversation_id="c2")] == ["t2"]
    assert [u.trace_id for u in await store.list_usage(trace_id="t1")] == ["t1"]
    assert len(await store.list_usage()) == 2


async def test_fake_payment_returns_stable_code():
    payment: PaymentPort = FakePayment()
    code = await payment.create_charge("a1", Money(10_00), date(2026, 12, 10))
    assert code == await payment.create_charge("a1", Money(10_00), date(2026, 12, 10))
    assert code != await payment.create_charge("a2", Money(10_00), date(2026, 12, 10))
