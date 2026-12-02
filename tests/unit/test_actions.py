from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from collector.application.actions import TurnContext, apply, build_state
from collector.domain.engine import ENGINE_VERSION, Action, Decision
from collector.domain.models import Conversation, Proposal
from collector.domain.money import Money
from collector.domain.offers import Option
from collector.domain.phases import Phase, Trigger
from collector.domain.policy import load_policy
from collector.domain.signals import Intent, Signals
from collector.infra.seed import seed
from tests.fakes import FakePayment, FixedClock, InMemoryStore

POLICY = load_policy(Path(__file__).parents[2] / "policies" / "retail" / "0001.yaml")
NOW = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)
TODAY = date(2026, 12, 1)
OPTION = Option(
    "inst:0:2", "installments", 0, Decimal("0.1"), Money(90_00), Money(20_00), (Money(35_00),) * 2
)
CASH = Option("cash:0", "cash", 0, Decimal("0.2"), Money(80_00), Money(80_00), ())


class RecordingPayment(FakePayment):
    def __init__(self) -> None:
        self.charges: list[tuple[str, Money, date]] = []

    async def create_charge(self, agreement_id, amount, due):
        self.charges.append((agreement_id, amount, due))
        return await super().create_charge(agreement_id, amount, due)


def conversation(phase=Phase.NEGOTIATION, debtor_id="d1", turn=2):
    return Conversation(
        f"c-{debtor_id}", debtor_id, phase, turn, 0, 0, 0, (), False, None, NOW, None
    )


async def setup(debtor_id="d1", phase=Phase.NEGOTIATION, signals=None):
    store = InMemoryStore()
    await seed(store, TODAY)
    conv = conversation(phase, debtor_id)
    await store.save_conversation(conv)
    await store.commit()
    ctx = TurnContext(
        store,
        FixedClock(NOW),
        RecordingPayment(),
        POLICY,
        conv,
        await store.get_debtor(debtor_id),
        "t1",
        signals or Signals(intent=Intent.OTHER),
        "model-x",
        "note",
    )
    return store, ctx


def decision(action, trigger=None, **kw):
    inputs = kw.pop("inputs", {"phase": "negotiation", "open_proposal_id": "none"})
    return Decision(action, ("R0",), trigger, "R0: porque", inputs, kw.pop("facts", {}), **kw)


async def open_proposal(store, ctx, turn=1, id="p1"):
    p = Proposal(id, ctx.conversation.id, ("d1-1",), OPTION, date(2026, 12, 3), "0001", "e",
                 turn, NOW + timedelta(hours=24), "open")  # fmt: skip
    await store.save_proposal(p)
    return p


async def test_build_state_filters_ineligible_debts():
    store, ctx = await setup("d10")
    debts = await store.list_debts("d10")
    state = build_state(ctx.conversation, ctx.debtor, debts, None, POLICY, TODAY, "oi")
    assert [q.debt_id for q in state.quotes] == ["d10-2"]
    (quote,) = state.quotes
    assert (quote.principal, quote.days_late) == (Money(1000_00), 800)
    assert quote.balance > quote.principal
    assert (state.creditor, state.birth_date, state.cpf_prefix) == (
        "Loja Exemplo",
        date(1980, 8, 19),
        "123",
    )
    assert state.open_proposal is None and state.last_debtor_message == "oi"


async def test_build_state_maps_open_proposal_and_rejects_two_creditors():
    store, ctx = await setup()
    p = await open_proposal(store, ctx)
    debts = await store.list_debts("d1")
    state = build_state(ctx.conversation, ctx.debtor, debts, p, POLICY, TODAY, "")
    assert (state.open_proposal.id, state.open_proposal.option) == ("p1", OPTION)
    assert state.open_proposal.created_turn == 1
    other = replace(debts[0], id="z", creditor="Outro")
    with pytest.raises(ValueError, match="creditor"):
        build_state(ctx.conversation, ctx.debtor, [*debts, other], None, POLICY, TODAY, "")


async def test_apply_propose_rejects_previous_open_proposal():
    store, ctx = await setup(phase=Phase.AWAITING_CONFIRMATION)
    old = await open_proposal(store, ctx)
    d = decision(Action.PROPOSE, Trigger.PROPOSAL_PREPARED, proposal_option=CASH,
                 first_due=date(2026, 12, 4), expires_at=NOW + timedelta(hours=24))  # fmt: skip
    extra = await apply(d, ctx)
    assert (await store.get_proposal(old.id)).status == "rejected"
    new = await store.open_proposal(ctx.conversation.id)
    assert (new.id, new.option, new.first_due) == (extra["proposal_id"], CASH, date(2026, 12, 4))
    assert (new.debt_ids, new.created_turn, new.policy_version) == (("d1-1",), 2, POLICY.version)
    assert ctx.conversation.phase == Phase.AWAITING_CONFIRMATION


@pytest.mark.parametrize(
    "action, trigger",
    [
        (Action.CALLBACK, Trigger.CALLBACK),
        (Action.HANDOFF, Trigger.DISPUTED),
        (Action.HANDOFF, Trigger.HUMAN_REQUESTED),
        (Action.OPT_OUT, Trigger.OPTED_OUT),
        (Action.CLOSE_THIRD_PARTY, Trigger.THIRD_PARTY),
        (Action.PRESENT_OPTIONS, Trigger.PROPOSAL_REJECTED),
    ],
)
async def test_apply_exit_from_awaiting_rejects_open_proposal(action, trigger):
    store, ctx = await setup(phase=Phase.AWAITING_CONFIRMATION)
    p = await open_proposal(store, ctx)
    await apply(decision(action, trigger), ctx)
    assert (await store.get_proposal(p.id)).status == "rejected"


async def test_apply_confirm_is_idempotent():
    store, ctx = await setup(phase=Phase.AWAITING_CONFIRMATION)
    p = await open_proposal(store, ctx)
    d = decision(Action.CONFIRM, Trigger.AGREEMENT_CONFIRMED,
                 inputs={"phase": "awaiting_confirmation", "open_proposal_id": p.id})  # fmt: skip
    first = await apply(d, ctx)
    ctx.conversation.phase = Phase.AWAITING_CONFIRMATION  # replay of the same turn
    second = await apply(d, ctx)
    assert first == second and first["pix_code"].startswith("PIX-")
    assert len(store.agreements) == 1 and len(ctx.payment.charges) == 1
    (agreement,) = store.agreements.values()
    assert agreement.pix_code == first["pix_code"] and agreement.proposal_id == p.id
    assert (await store.get_proposal(p.id)).status == "accepted"
    assert (await store.list_debts("d1"))[0].status == "in_agreement"
    assert ctx.conversation.phase == Phase.AGREEMENT_CLOSED


async def test_apply_confirm_creates_charge_on_first_due():
    store, ctx = await setup(phase=Phase.AWAITING_CONFIRMATION)
    p = await open_proposal(store, ctx)
    d = decision(Action.CONFIRM, Trigger.AGREEMENT_CONFIRMED,
                 inputs={"phase": "awaiting_confirmation", "open_proposal_id": p.id})  # fmt: skip
    await apply(d, ctx)
    (agreement,) = store.agreements.values()
    assert ctx.payment.charges == [(agreement.id, Money(20_00), date(2026, 12, 3))]
    assert agreement.down_payment_due == date(2026, 12, 3)


async def test_apply_locked_sets_locked_until():
    store, ctx = await setup(phase=Phase.IDENTIFICATION)
    d = decision(Action.IDENTITY_LOCKED, Trigger.VERIFICATION_LOCKED)
    await apply(d, ctx)
    assert ctx.conversation.phase == Phase.CLOSED and ctx.conversation.verification_attempts == 1
    locked = (await store.get_debtor("d1")).locked_until
    assert locked == NOW + timedelta(hours=POLICY.verification_lock_hours)
    assert (await store.get_conversation("c-d1")).verification_attempts == 1


async def test_apply_identity_failed_counts_attempt_without_lock_or_phase_change():
    store, ctx = await setup(phase=Phase.IDENTIFICATION)
    await apply(decision(Action.IDENTITY_FAILED), ctx)
    assert ctx.conversation.verification_attempts == 1 and ctx.debtor.locked_until is None
    assert [e.kind for e in await store.list_events()] == ["decision"]
    await apply(decision(Action.ASK_IDENTITY), ctx)
    assert ctx.conversation.verification_attempts == 1


async def test_apply_present_stores_options_and_step_only_when_present():
    store, ctx = await setup(phase=Phase.IDENTIFICATION)
    shown = decision(Action.PRESENT_OFFER, Trigger.IDENTITY_VERIFIED, options=(CASH, OPTION),
                     new_offer_step=0, present=True)  # fmt: skip
    await apply(shown, ctx)
    saved = await store.get_conversation("c-d1")
    assert saved.presented_options == (CASH, OPTION) and saved.phase == Phase.NEGOTIATION
    assert (saved.offer_step, saved.offer_step_turn) == (0, 2)
    await apply(decision(Action.INFO, options=(CASH,)), ctx)  # info repeats, never replaces
    assert (await store.get_conversation("c-d1")).presented_options == (CASH, OPTION)
    ctx.conversation.turn = 4
    await apply(decision(Action.PRESENT_OPTIONS, options=(CASH,), new_offer_step=1,
                         present=True), ctx)  # fmt: skip
    saved = await store.get_conversation("c-d1")
    assert (saved.offer_step, saved.offer_step_turn, saved.presented_options) == (1, 4, (CASH,))


async def test_apply_dispute_marks_debts():
    store, ctx = await setup("d2")
    await apply(decision(Action.HANDOFF, Trigger.DISPUTED), ctx)
    assert {d.status for d in await store.list_debts("d2")} == {"disputed"}
    assert ctx.conversation.phase == Phase.HUMAN_HANDOFF


async def test_apply_opt_out_callback_and_vulnerability():
    store, ctx = await setup()
    await apply(decision(Action.INFO, mark_vulnerable=True), ctx)
    assert (await store.get_conversation("c-d1")).vulnerable
    await apply(decision(Action.CALLBACK, Trigger.CALLBACK, callback_on=date(2026, 12, 9)), ctx)
    assert (await store.get_conversation("c-d1")).outcome == "callback:2026-12-09"
    store, ctx = await setup()
    await apply(decision(Action.OPT_OUT, Trigger.OPTED_OUT), ctx)
    assert (await store.get_debtor("d1")).opted_out


async def test_every_apply_writes_decision_row_with_rule_ids():
    store, ctx = await setup(phase=Phase.AWAITING_CONFIRMATION)
    ctx.signals = Signals(intent=Intent.REJECT, installments=3)
    d = decision(Action.PRESENT_OPTIONS, Trigger.PROPOSAL_REJECTED, facts={"k": "v"},
                 options=(CASH,), present=True)  # fmt: skip
    await apply(d, ctx)
    (row,) = await store.list_decisions(trace_id="t1")
    assert (row.action, row.rule_ids, row.explanation) == ("present_options", ("R0",), "R0: porque")
    assert (row.inputs, row.facts) == (d.inputs, {"k": "v"})
    assert row.signals["intent"] == "reject" and row.signals["installments"] == 3
    assert (row.interpreter_model, row.router_note) == ("model-x", "note")
    assert (row.policy_version, row.engine_version, row.created_at) == (
        POLICY.version,
        ENGINE_VERSION,
        NOW,
    )
    events = await store.list_events(trace_id="t1")
    assert [e.kind for e in events] == ["decision", "phase_changed"]
    assert events[0].payload == {
        "action": "present_options",
        "rule_ids": ["R0"],
        "explanation": "R0: porque",
        "inputs": d.inputs,
    }
    assert events[1].payload == {"from": "awaiting_confirmation", "to": "negotiation"}


async def test_apply_leaves_everything_to_one_commit_or_rollback():
    store, ctx = await setup(phase=Phase.AWAITING_CONFIRMATION)
    p = await open_proposal(store, ctx)
    await store.commit()
    d = decision(Action.CONFIRM, Trigger.AGREEMENT_CONFIRMED,
                 inputs={"phase": "awaiting_confirmation", "open_proposal_id": p.id})  # fmt: skip
    await apply(d, ctx)
    await store.rollback()
    assert not store.agreements and not store.decisions and not store.events
    assert (await store.get_proposal(p.id)).status == "open"
    assert (await store.list_debts("d1"))[0].status == "open"
    assert (await store.get_conversation("c-d1")).phase == Phase.AWAITING_CONFIRMATION
