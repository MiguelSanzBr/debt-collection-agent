import dataclasses
import os
from collections.abc import AsyncIterator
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
from collector.infra.sql_store import (
    UtcDateTime,
    init_db,
    make_engine,
    metadata,
    store_factory,
)
from tests.fakes import FakePayment, InMemoryStore

NOW = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)


POSTGRES_URL = os.environ.get("TEST_POSTGRES_URL")


@pytest.fixture(
    params=[
        "memory",
        "sql",
        pytest.param(
            "postgres",
            marks=[
                pytest.mark.postgres,
                pytest.mark.skipif(not POSTGRES_URL, reason="TEST_POSTGRES_URL ausente"),
            ],
        ),
    ]
)
async def store(request, tmp_path) -> AsyncIterator[Store]:
    if request.param == "memory":
        yield InMemoryStore()
        return
    if request.param == "postgres":
        engine = make_engine(POSTGRES_URL)
        async with engine.begin() as conn:
            await conn.run_sync(metadata.drop_all)
    else:
        engine = make_engine(f"sqlite+aiosqlite:///{tmp_path / 'test.db'}")
    await init_db(engine)
    async with store_factory(engine)() as sql_store:
        yield sql_store
    await engine.dispose()


def make_debtor(id="d1"):
    return Debtor(id, "Maria Silva", "Maria", "123", date(1985, 3, 12), False, NOW)


def make_debt(id="x1", debtor_id="d1", due=date(2026, 1, 10)):
    return Debt(id, debtor_id, "Banco X", "00.000.000/0001-00", "C-1", Money(100_00),
                due, "open")  # fmt: skip


def make_option():
    return Option("inst:0:2", "installments", 0, Decimal("0.1"), Money(90_00), Money(20_00),
                  (Money(35_00), Money(35_00)))  # fmt: skip


def make_conversation(id="c1", debtor_id="d1"):
    # closed: many per debtor are allowed; the SQL stores keep one active conversation per debtor
    return Conversation(id, debtor_id, Phase.CLOSED, 2, 1, 1, 1, (make_option(),),
                        True, "agreement", NOW, NOW + timedelta(hours=1),
                        birth_confirmed=True)  # fmt: skip


def make_message(turn, role, at=NOW, conversation_id="c1"):
    return Message(conversation_id, turn, role, f"{role}{turn}", "t1", at, '{"raw": 1}')


def make_proposal(id, conversation_id="c1", turn=1, status="open"):
    return Proposal(id, conversation_id, ("x1",), make_option(), date(2026, 12, 10), "0001",
                    "negotiation/0001", turn, NOW + timedelta(days=1), status)  # fmt: skip


def make_agreement(id="a1", proposal_id="p1"):
    return Agreement(id, proposal_id, "awaiting_down_payment", "pix1", date(2026, 12, 10), NOW)


def make_event(trace_id, conversation_id="c1", turn=1):
    payload = {"k": 1, "nested": {"list": [1, "a", {"b": None}]}}
    return AuditEvent(conversation_id, trace_id, turn, "tool_call", payload, NOW)


def make_usage(trace_id, conversation_id):
    return UsageRow(trace_id, conversation_id, 1, "negotiator", "m", "p", "0001",
                    10, 5, 3, 2, 123, NOW)  # fmt: skip


def make_decision(trace_id, conversation_id="c1", turn=1):
    return DecisionRow(conversation_id, turn, trace_id, "offer", ("r1", "r2"), "why",
                       {"a": "1"}, {"b": "2"}, {"s": {"deep": [1, 2]}}, "m", "note", "0001",
                       "e1", NOW)  # fmt: skip


async def seed(store, *conversations):
    # os pais vêm antes dos filhos: o SqlStore aplica chaves estrangeiras
    await store.save_debtor(make_debtor())
    for conversation_id in conversations:
        await store.save_conversation(make_conversation(conversation_id))


async def test_roundtrip_debtor_and_debts(store):
    assert await store.get_debtor("d1") is None
    await store.save_debtor(make_debtor("d2"))
    await store.save_debtor(make_debtor())
    await store.save_debt(make_debt("x1"))
    await store.save_debt(make_debt("x2", "d2"))
    assert await store.get_debtor("d1") == make_debtor()
    assert await store.list_debts("d1") == [make_debt("x1")]
    await store.commit()


async def test_list_debts_ordered_by_due_date_then_id(store):
    await seed(store)
    for id, due in [("b", date(2026, 2, 1)), ("c", date(2026, 1, 1)), ("a", date(2026, 2, 1))]:
        await store.save_debt(make_debt(id, due=due))
    assert [d.id for d in await store.list_debts("d1")] == ["c", "a", "b"]


async def test_list_conversations_filters_by_outcome_and_orders(store):
    await seed(store)
    for id, outcome, at in [("b", "x", NOW), ("a", "x", NOW), ("c", "y", NOW - timedelta(days=1))]:
        await store.save_conversation(
            dataclasses.replace(make_conversation(id), outcome=outcome, created_at=at)
        )
    assert [c.id for c in await store.list_conversations()] == ["c", "a", "b"]
    assert [c.id for c in await store.list_conversations(outcome="x")] == ["a", "b"]
    assert await store.list_conversations(outcome="z") == []


async def test_roundtrip_conversation_and_messages(store):
    await seed(store)
    conversation = make_conversation()
    await store.save_conversation(conversation)
    assert await store.get_conversation("c1") == conversation
    assert (await store.get_conversation("c1")).presented_options == (make_option(),)
    assert await store.get_conversation("nope") is None
    message = make_message(1, "debtor")
    await store.add_message(message)
    assert await store.list_messages("c1") == [message]
    assert await store.list_messages("other") == []


async def test_list_messages_ordered_by_turn_then_time_debtor_first(store):
    await seed(store, "c1")
    later = NOW + timedelta(seconds=5)
    for turn, role, at in [
        (2, "debtor", NOW),
        (1, "agent", NOW),
        (1, "debtor", NOW),
        (3, "agent", later),
        (3, "debtor", later),
        (3, "agent", NOW),
    ]:
        await store.add_message(make_message(turn, role, at))
    got = [(m.turn, m.role, m.created_at) for m in await store.list_messages("c1")]
    assert got == [
        (1, "debtor", NOW),
        (1, "agent", NOW),
        (2, "debtor", NOW),
        (3, "agent", NOW),
        (3, "debtor", later),
        (3, "agent", later),
    ]


async def test_debtor_and_conversation_are_not_aliased(store):
    await seed(store)
    debtor = await store.get_debtor("d1")
    debtor.opted_out = True
    assert await store.get_debtor("d1") == make_debtor()
    await store.save_debtor(debtor)
    assert (await store.get_debtor("d1")).opted_out is True

    await store.save_conversation(make_conversation())
    conversation = await store.get_conversation("c1")
    conversation.phase = Phase.HUMAN_HANDOFF
    assert await store.get_conversation("c1") == make_conversation()
    await store.save_conversation(conversation)
    assert (await store.get_conversation("c1")).phase is Phase.HUMAN_HANDOFF


async def test_debt_proposal_agreement_are_not_aliased(store):
    await seed(store, "c1")
    await store.save_debt(make_debt())
    (debt,) = await store.list_debts("d1")
    debt.status = "paid"
    assert (await store.list_debts("d1"))[0].status == "open"
    await store.save_debt(debt)
    assert (await store.list_debts("d1"))[0].status == "paid"

    await store.save_proposal(make_proposal("p1"))
    proposal = await store.get_proposal("p1")
    proposal.status = "accepted"
    assert (await store.get_proposal("p1")).status == "open"
    await store.save_proposal(proposal)
    assert (await store.get_proposal("p1")).status == "accepted"

    await store.create_agreement(make_agreement())
    agreement = await store.get_agreement("a1")
    agreement.status = "active"
    assert (await store.get_agreement("a1")).status == "awaiting_down_payment"
    await store.save_agreement(agreement)
    assert (await store.get_agreement("a1")).status == "active"


async def test_create_agreement_is_idempotent(store):
    await seed(store, "c1")
    await store.save_proposal(make_proposal("p1"))
    first = make_agreement("a1", "p1")
    again = make_agreement("a2", "p1")
    assert await store.create_agreement(first) == first
    assert await store.create_agreement(again) == first
    assert await store.get_agreement("a2") is None
    assert await store.get_agreement("nope") is None


async def test_create_agreement_rejects_id_of_other_proposal(store):
    await seed(store, "c1")
    await store.save_proposal(make_proposal("p1"))
    await store.save_proposal(make_proposal("p2", turn=2))
    await store.create_agreement(make_agreement("a1", "p1"))
    with pytest.raises(ValueError):
        await store.create_agreement(make_agreement("a1", "p2"))


async def test_open_proposal_returns_the_open_one_ignoring_expiry(store):
    await seed(store, "c1", "c2")
    assert await store.open_proposal("c1") is None
    await store.save_proposal(make_proposal("p1", turn=1, status="rejected"))
    await store.save_proposal(make_proposal("p3", turn=5, status="accepted"))
    await store.save_proposal(make_proposal("p4", conversation_id="c2", turn=9))
    assert await store.open_proposal("c1") is None
    expired = make_proposal("p2", turn=3)
    expired.expires_at = NOW - timedelta(days=30)
    await store.save_proposal(expired)
    assert (await store.open_proposal("c1")).id == "p2"
    assert (await store.get_proposal("p3")).status == "accepted"
    assert await store.get_proposal("nope") is None


async def test_open_proposal_with_broken_invariant_returns_highest_turn(store):
    await seed(store, "c1")
    await store.save_proposal(make_proposal("p2", turn=3))
    await store.save_proposal(make_proposal("p1", turn=1))
    await store.save_proposal(make_proposal("p3", turn=2))
    assert (await store.open_proposal("c1")).id == "p2"


async def test_events_filter_by_trace_in_insertion_order(store):
    await seed(store, "c1", "c2")
    await store.add_event(make_event("t2"))
    await store.add_event(make_event("t1"))
    await store.add_event(make_event("t3", conversation_id="c2"))
    await store.add_event(make_event("t1", turn=2))
    assert [e.turn for e in await store.list_events(trace_id="t1")] == [1, 2]
    assert [e.trace_id for e in await store.list_events(conversation_id="c1")] == [
        "t2",
        "t1",
        "t1",
    ]
    assert [e.trace_id for e in await store.list_events()] == ["t2", "t1", "t3", "t1"]
    assert await store.list_events(conversation_id="c1", trace_id="t3") == []
    assert (await store.list_events(trace_id="t3"))[0].payload == make_event("t3").payload


async def test_usage_filter_by_conversation(store):
    await seed(store, "c1", "c2")
    await store.add_usage(make_usage("t2", "c2"))
    await store.add_usage(make_usage("t1", "c1"))
    await store.add_usage(make_usage("t3", "c2"))
    assert [u.trace_id for u in await store.list_usage(conversation_id="c2")] == ["t2", "t3"]
    assert [u.trace_id for u in await store.list_usage(trace_id="t1")] == ["t1"]
    assert [u.trace_id for u in await store.list_usage()] == ["t2", "t1", "t3"]
    assert (await store.list_usage(trace_id="t1"))[0] == make_usage("t1", "c1")


async def test_decisions_roundtrip_and_filters(store):
    await seed(store, "c1", "c2")
    await store.add_decision(make_decision("t2"))
    await store.add_decision(make_decision("t1", "c2"))
    await store.add_decision(make_decision("t3", turn=2))
    assert await store.list_decisions(trace_id="t1") == [make_decision("t1", "c2")]
    assert await store.list_decisions(trace_id="t9") == []
    assert [d.trace_id for d in await store.list_decisions(conversation_id="c1")] == ["t2", "t3"]
    assert [d.trace_id for d in await store.list_decisions()] == ["t2", "t1", "t3"]


async def test_fake_payment_returns_stable_code():
    payment: PaymentPort = FakePayment()
    code = await payment.create_charge("a1", Money(10_00), date(2026, 12, 10))
    assert code == await payment.create_charge("a1", Money(10_00), date(2026, 12, 10))
    assert code != await payment.create_charge("a2", Money(10_00), date(2026, 12, 10))


async def test_rows_are_copied_on_write_and_on_read(store):
    await seed(store, "c1")
    event, decision = make_event("t1"), make_decision("t1")
    await store.add_event(event)
    await store.add_decision(decision)
    event.payload["k"] = 99
    decision.signals["s"] = 99
    (stored,) = await store.list_events(trace_id="t1")
    stored.payload["k"] = 42
    (stored_decision,) = await store.list_decisions(trace_id="t1")
    stored_decision.signals["s"] = 42
    assert (await store.list_events(trace_id="t1"))[0].payload == make_event("t1").payload
    assert (await store.list_decisions(trace_id="t1"))[0] == make_decision("t1")


async def test_sql_enforces_foreign_keys_and_roundtrips_utc(tmp_path):
    from sqlalchemy.exc import IntegrityError

    engine = make_engine(f"sqlite+aiosqlite:///{tmp_path / 'fk.db'}")
    await init_db(engine)
    async with store_factory(engine)() as sql_store:
        with pytest.raises(IntegrityError):
            await sql_store.save_debt(make_debt())
            await sql_store.commit()
    async with store_factory(engine)() as sql_store:
        await sql_store.save_debtor(make_debtor())
        await sql_store.commit()
    async with store_factory(engine)() as other:
        assert (await other.get_debtor("d1")).locked_until == NOW
    await engine.dispose()


async def test_ties_fall_back_to_insertion_order(store):
    await seed(store, "c1")
    first = make_message(1, "agent")
    second = Message("c1", 1, "agent", "second", "t1", NOW, None)
    await store.add_message(first)
    await store.add_message(second)
    assert await store.list_messages("c1") == [first, second]
    await store.save_proposal(make_proposal("p1", turn=2))
    await store.save_proposal(make_proposal("p2", turn=2))
    assert (await store.open_proposal("c1")).id == "p2"


async def test_sql_naive_datetime_is_rejected():
    with pytest.raises(ValueError):
        UtcDateTime().process_bind_param(datetime(2026, 12, 1, 15, 0), None)


async def test_sql_concurrent_create_agreement_returns_the_winner(tmp_path):
    engine = make_engine(f"sqlite+aiosqlite:///{tmp_path / 'race.db'}")
    await init_db(engine)
    open_store = store_factory(engine)
    async with open_store() as a, open_store() as b:
        await seed(a, "c1")
        await a.save_proposal(make_proposal("p1"))
        await a.commit()
        lookups = []
        real_many = b._many

        async def stale_first_lookup(cls, stmt):
            lookups.append(cls)
            return [] if len(lookups) == 1 else await real_many(cls, stmt)

        b._many = stale_first_lookup  # B looked before A inserted
        winner = make_agreement("a1", "p1")
        await a.create_agreement(winner)
        await a.commit()
        assert await b.create_agreement(make_agreement("a2", "p1")) == winner
        await b.save_debtor(make_debtor("d2"))
        await b.commit()
    async with open_store() as c:
        assert await c.get_debtor("d2") is not None
        assert await c.get_agreement("a2") is None
    await engine.dispose()


async def test_rollback_discards_uncommitted_writes_only(store):
    await seed(store, "c1")
    await store.commit()
    await store.save_debtor(make_debtor("d2"))
    await store.add_event(make_event("t1"))
    await store.rollback()
    assert await store.get_debtor("d2") is None
    assert await store.list_events() == []
    assert await store.get_debtor("d1") == make_debtor()
    await store.save_debtor(make_debtor("d3"))
    await store.commit()
    await store.rollback()
    assert await store.get_debtor("d3") == make_debtor("d3")


async def test_json_payloads_come_back_normalized(store):
    await seed(store, "c1")
    event = AuditEvent("c1", "t1", 1, "k", {"t": (1, 2), 1: "x"}, NOW)
    await store.add_event(event)
    assert (await store.list_events())[0].payload == {"t": [1, 2], "1": "x"}
    decision = make_decision("t1")
    decision = DecisionRow(**{**decision.__dict__, "signals": {"s": (1,), 2: None}})
    await store.add_decision(decision)
    assert (await store.list_decisions())[0].signals == {"s": [1], "2": None}


async def test_naive_datetimes_are_rejected(store):
    await seed(store, "c1")
    naive = datetime(2026, 12, 1, 15, 0)
    with pytest.raises(ValueError):
        await store.add_event(AuditEvent("c1", "t1", 1, "k", {}, naive))
    with pytest.raises(ValueError):
        await store.add_message(make_message(1, "debtor", naive))


async def test_sql_first_write_savepoint_does_not_commit(tmp_path):
    engine = make_engine(f"sqlite+aiosqlite:///{tmp_path / 'begin.db'}")
    await init_db(engine)
    open_store = store_factory(engine)
    async with open_store() as a:
        await seed(a, "c1")
        await a.save_proposal(make_proposal("p1"))
        await a.commit()
    async with open_store() as writer, open_store() as reader:
        await writer.create_agreement(make_agreement())
        assert await reader.get_agreement("a1") is None
        await writer.commit()
        await reader.rollback()  # end the reader's snapshot
        assert await reader.get_agreement("a1") == make_agreement()
    await engine.dispose()


async def test_sql_sessions_see_only_committed_writes(tmp_path):
    engine = make_engine(f"sqlite+aiosqlite:///{tmp_path / 'iso.db'}")
    await init_db(engine)
    open_store = store_factory(engine)
    async with open_store() as writer, open_store() as reader:
        await writer.save_debtor(make_debtor())
        assert await reader.get_debtor("d1") is None
        await writer.commit()
        await reader.rollback()  # end the reader's snapshot
        assert await reader.get_debtor("d1") == make_debtor()
    await engine.dispose()


async def test_agreement_for_proposal(store):
    await seed(store, "c1")
    await store.save_proposal(make_proposal("p1"))
    await store.save_proposal(make_proposal("p2", turn=2))
    await store.create_agreement(make_agreement("a1", "p1"))
    assert (await store.agreement_for_proposal("p1")).id == "a1"
    assert await store.agreement_for_proposal("p2") is None


async def test_sql_keeps_one_active_conversation_per_debtor(store):
    from sqlalchemy.exc import IntegrityError

    if isinstance(store, InMemoryStore):
        pytest.skip("guarda do banco (índice único parcial); o fake não tem")
    await seed(store, "c1", "c2")  # closed ones never conflict
    await store.save_debtor(make_debtor("d2"))
    active = dataclasses.replace(
        make_conversation("a1"), phase=Phase.NEGOTIATION, outcome=None, closed_at=None
    )
    await store.save_conversation(active)
    await store.save_conversation(dataclasses.replace(active, turn=3))  # same row updates
    await store.save_conversation(dataclasses.replace(active, id="b1", debtor_id="d2"))
    with pytest.raises(IntegrityError):
        await store.save_conversation(dataclasses.replace(active, id="a2"))


async def test_list_debts_for_update_reads_the_same_rows(store):
    await seed(store)
    await store.save_debt(make_debt("x1"))
    await store.save_debt(make_debt("x2", due=date(2026, 2, 1)))
    assert await store.list_debts("d1", for_update=True) == await store.list_debts("d1")
