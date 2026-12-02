import copy
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from collector.application.actions import TurnContext, apply, build_state
from collector.domain.engine import ENGINE_VERSION, Action, Decision
from collector.domain.models import Conversation, Proposal
from collector.domain.money import Money
from collector.domain.offers import DebtQuote, build_options
from collector.domain.phases import Phase, Trigger
from collector.domain.policy import load_policy
from collector.domain.signals import Intent, Signals
from collector.infra.seed import seed
from tests.fakes import FakePayment, FixedClock, InMemoryStore

P = load_policy(Path(__file__).parents[2] / "policies" / "retail" / "0001.yaml")
NOW = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)
TODAY = date(2026, 12, 1)
FIRST_DUE = date(2026, 12, 4)
OPTS = tuple(build_options([DebtQuote("d1-1", Money.of("1000"), Money.of("1400"), 400)], 0, P)[0])
OPTION = OPTS[1]


class CountingPayment(FakePayment):
    def __init__(self):
        self.calls = []

    async def create_charge(self, agreement_id, amount, due):
        self.calls.append((agreement_id, amount, due))
        return await super().create_charge(agreement_id, amount, due)


def conversation(phase=Phase.NEGOTIATION, debtor_id="d1"):
    return Conversation(
        "c1", debtor_id, phase, 4, 0, 0, 1, OPTS, False, None, NOW - timedelta(hours=1), None
    )


def proposal(status="open", debt_ids=("d1-1",)):
    return Proposal(
        "p1", "c1", debt_ids, OPTION, FIRST_DUE, P.version, "prompt@1", 3,
        NOW + timedelta(hours=10), status,
    )  # fmt: skip


def decision(action, trigger=None, **kw):
    return Decision(action, ("RX",), trigger, "RX: porque", {"phase": "x"}, {"k": "v"}, **kw)


async def make(phase=Phase.NEGOTIATION, debtor_id="d1", open_proposal=None):
    store = InMemoryStore()
    await seed(store, TODAY)
    conv = conversation(phase, debtor_id)
    await store.save_conversation(conv)
    if open_proposal:
        await store.save_proposal(open_proposal)
    await store.commit()
    ctx = TurnContext(
        store=store,
        clock=FixedClock(NOW),
        payment=CountingPayment(),
        policy=P,
        conversation=conv,
        debtor=await store.get_debtor(debtor_id),
        open_proposal=open_proposal,
        trace_id="t1",
        prompt_id="prompt@1",
        signals=Signals(intent=Intent.OTHER),
        interpreter_model="test-model",
        router_note="nota",
    )
    return store, ctx


async def test_build_state_filters_ineligible_debts():
    store, ctx = await make(debtor_id="d10")
    debts = await store.list_debts("d10")
    state = build_state(ctx.conversation, ctx.debtor, debts, None, P, TODAY, "oi")
    assert [q.debt_id for q in state.quotes] == ["d10-2"]
    q = state.quotes[0]
    assert (q.principal, q.days_late) == (Money.of("1000"), 800)
    assert q.balance > q.principal
    assert (state.creditor, state.creditor_cnpj) == ("Loja Exemplo", "12.345.678/0001-90")
    assert (state.phase, state.turn, state.cpf_prefix) == (Phase.NEGOTIATION, 4, "123")
    assert state.presented_options == OPTS and state.open_proposal is None
    assert state.last_debtor_message == "oi"


async def test_build_state_maps_open_proposal_and_skips_closed_debts():
    store, ctx = await make(open_proposal=proposal())
    debts = await store.list_debts("d2")
    next(d for d in debts if d.id == "d2-2").status = "paid"
    state = build_state(ctx.conversation, ctx.debtor, debts, proposal(), P, TODAY, "")
    assert [q.debt_id for q in state.quotes] == ["d2-1"]
    op = state.open_proposal
    assert (op.id, op.option, op.first_due, op.created_turn) == ("p1", OPTION, FIRST_DUE, 3)
    assert op.expires_at == NOW + timedelta(hours=10)


async def test_build_state_rejects_two_creditors():
    store, ctx = await make()
    debts = await store.list_debts("d2")
    debts[1].creditor = "Outra Loja"
    with pytest.raises(ValueError, match="creditor"):
        build_state(ctx.conversation, ctx.debtor, debts, None, P, TODAY, "")


async def test_apply_propose_rejects_previous_open_proposal():
    store, ctx = await make(open_proposal=proposal())
    d = decision(
        Action.PROPOSE,
        Trigger.PROPOSAL_PREPARED,
        proposal_option=OPTS[0],
        first_due=FIRST_DUE,
        expires_at=NOW + timedelta(hours=48),
    )
    facts = await apply(d, ctx)
    old = await store.get_proposal("p1")
    new = await store.get_proposal(facts["proposal_id"])
    assert old.status == "rejected"
    assert (new.status, new.option, new.first_due) == ("open", OPTS[0], FIRST_DUE)
    assert (new.expires_at, new.created_turn) == (NOW + timedelta(hours=48), 4)
    assert (new.policy_version, new.prompt_id, new.debt_ids) == (P.version, "prompt@1", ("d1-1",))
    assert (await store.open_proposal("c1")).id == new.id
    assert (await store.get_conversation("c1")).phase == Phase.AWAITING_CONFIRMATION


def _confirm():
    return decision(Action.CONFIRM, Trigger.AGREEMENT_CONFIRMED)


async def test_apply_confirm_creates_charge_on_first_due():
    store, ctx = await make(Phase.AWAITING_CONFIRMATION, open_proposal=proposal())
    facts = await apply(_confirm(), ctx)
    (agreement,) = store.agreements.values()
    assert ctx.payment.calls == [(agreement.id, OPTION.down_payment, FIRST_DUE)]
    assert facts["pix_code"] == agreement.pix_code == f"PIX-{agreement.id}"
    assert (agreement.proposal_id, agreement.down_payment_due) == ("p1", FIRST_DUE)
    assert agreement.status == "awaiting_down_payment"
    assert (await store.get_proposal("p1")).status == "accepted"
    assert [d.status for d in await store.list_debts("d1")] == ["in_agreement"]
    assert (await store.get_conversation("c1")).phase == Phase.AGREEMENT_CLOSED


async def test_apply_confirm_is_idempotent():
    store, ctx = await make(Phase.AWAITING_CONFIRMATION, open_proposal=proposal())
    first = await apply(_confirm(), ctx)
    # retry of the same confirmation (e.g. double click) from the pre-confirm state
    retry = replace(ctx, conversation=conversation(Phase.AWAITING_CONFIRMATION))
    second = await apply(_confirm(), retry)
    assert len(store.agreements) == 1 and len(ctx.payment.calls) == 1
    assert second["pix_code"] == first["pix_code"]


async def test_confirm_with_a_debt_no_longer_open_raises():
    store, ctx = await make(Phase.AWAITING_CONFIRMATION, open_proposal=proposal())
    (debt,) = await store.list_debts("d1")
    await store.save_debt(replace(debt, status="in_agreement"))  # closed by another conversation
    with pytest.raises(ValueError, match="no longer open"):
        await apply(_confirm(), ctx)
    assert ctx.payment.calls == []
    _, ctx = await make(Phase.AWAITING_CONFIRMATION, open_proposal=proposal(debt_ids=("gone",)))
    with pytest.raises(ValueError, match="no longer open"):
        await apply(_confirm(), ctx)


async def test_confirm_locks_the_debts_it_checks():
    store, ctx = await make(Phase.AWAITING_CONFIRMATION, open_proposal=proposal())
    locked: list[bool] = []
    real = store.list_debts

    async def spy(debtor_id, for_update=False):
        locked.append(for_update)
        return await real(debtor_id)

    store.list_debts = spy  # type: ignore[method-assign]
    await apply(_confirm(), ctx)
    assert locked[-1] is True  # the read that decides "still open" holds the row lock


async def test_apply_locked_sets_locked_until():
    store, ctx = await make(Phase.IDENTIFICATION)
    await apply(decision(Action.IDENTITY_LOCKED, Trigger.VERIFICATION_LOCKED), ctx)
    debtor = await store.get_debtor("d1")
    conv = await store.get_conversation("c1")
    assert debtor.locked_until == NOW + timedelta(hours=P.verification_lock_hours)
    assert conv.verification_attempts == 1 and conv.phase == Phase.CLOSED


async def test_apply_remembers_which_identity_pieces_matched():
    store, ctx = await make(Phase.IDENTIFICATION)
    await apply(decision(Action.ASK_IDENTITY, identity_known=(False, True)), ctx)
    conv = await store.get_conversation("c1")
    assert (conv.birth_confirmed, conv.cpf_confirmed) == (False, True)


async def test_apply_identity_failed_counts_attempt_and_keeps_phase():
    store, ctx = await make(Phase.IDENTIFICATION)
    await apply(decision(Action.IDENTITY_FAILED), ctx)
    conv = await store.get_conversation("c1")
    assert (conv.verification_attempts, conv.phase) == (1, Phase.IDENTIFICATION)
    assert [e.kind for e in store.events] == ["decision"]  # no phase change, no extra event


async def test_every_apply_writes_decision_row_with_rule_ids():
    store, ctx = await make(Phase.IDENTIFICATION)
    ctx = replace(ctx, signals=Signals(intent=Intent.PROVIDE_IDENTITY, cpf_prefix="012"))
    await apply(decision(Action.ASK_IDENTITY), ctx)
    (row,) = store.decisions
    assert (row.action, row.rule_ids, row.explanation) == ("ask_identity", ("RX",), "RX: porque")
    assert row.signals["intent"] == "provide_identity" and row.signals["cpf_prefix"] == "***"
    assert (row.facts, row.inputs) == ({"k": "v"}, {"phase": "x"})
    assert (row.engine_version, row.policy_version) == (ENGINE_VERSION, P.version)
    assert (row.interpreter_model, row.router_note) == ("test-model", "nota")
    assert (row.conversation_id, row.turn, row.trace_id, row.created_at) == ("c1", 4, "t1", NOW)
    (event,) = store.events
    assert event.kind == "decision" and event.created_at == NOW
    assert event.payload == {
        "action": "ask_identity",
        "rule_ids": ["RX"],
        "explanation": "RX: porque",
        "inputs": {"phase": "x"},
    }


async def test_decision_row_includes_extra_facts():
    store, ctx = await make(Phase.AWAITING_CONFIRMATION, open_proposal=proposal())
    await apply(_confirm(), ctx)
    assert store.decisions[0].facts["pix_code"].startswith("PIX-")


async def test_phase_change_writes_audit_event():
    store, ctx = await make(Phase.IDENTIFICATION)
    await apply(decision(Action.PRESENT_OFFER, Trigger.IDENTITY_VERIFIED, present=True), ctx)
    changed = [e for e in store.events if e.kind == "phase_changed"]
    assert [e.payload for e in changed] == [{"from": "identification", "to": "negotiation"}]


async def test_apply_dispute_marks_debts():
    store, ctx = await make(debtor_id="d10", open_proposal=None)
    await apply(decision(Action.HANDOFF, Trigger.DISPUTED), ctx)
    by_id = {d.id: d.status for d in await store.list_debts("d10")}
    assert by_id == {"d10-1": "open", "d10-2": "disputed"}  # prescribed debt untouched
    assert (await store.get_conversation("c1")).phase == Phase.HUMAN_HANDOFF


async def test_opt_out_marks_debtor_and_closes():
    store, ctx = await make()
    await apply(decision(Action.OPT_OUT, Trigger.OPTED_OUT), ctx)
    assert (await store.get_debtor("d1")).opted_out is True


async def test_present_offer_sets_step_and_presented_options():
    store, ctx = await make(Phase.IDENTIFICATION)
    await apply(decision(Action.PRESENT_OFFER, Trigger.IDENTITY_VERIFIED, options=OPTS[:1],
                         present=True), ctx)  # fmt: skip
    conv = await store.get_conversation("c1")
    assert (conv.offer_step, conv.offer_step_turn) == (0, 4)
    assert conv.presented_options == OPTS[:1]


async def test_new_offer_step_is_stored_with_turn():
    store, ctx = await make()
    await apply(decision(Action.PRESENT_OPTIONS, new_offer_step=2, options=OPTS, present=True), ctx)
    conv = await store.get_conversation("c1")
    assert (conv.offer_step, conv.offer_step_turn) == (2, 4)


async def test_present_false_keeps_presented_options():
    store, ctx = await make()
    await apply(decision(Action.INFO, options=OPTS[:1], present=False), ctx)
    assert (await store.get_conversation("c1")).presented_options == OPTS


async def test_apply_then_rollback_leaves_nothing():
    store, ctx = await make(Phase.AWAITING_CONFIRMATION, open_proposal=proposal())
    before = copy.deepcopy(vars(store))
    await apply(_confirm(), ctx)
    assert store.agreements
    await store.rollback()
    assert {k: v for k, v in vars(store).items() if k != "_saved"} == {
        k: v for k, v in before.items() if k != "_saved"
    }


@pytest.mark.parametrize(
    "trigger",
    [
        Trigger.CALLBACK,
        Trigger.DISPUTED,
        Trigger.HUMAN_REQUESTED,
        Trigger.OPTED_OUT,
        Trigger.THIRD_PARTY,
        Trigger.PROPOSAL_REJECTED,
    ],
)
async def test_exit_from_awaiting_rejects_open_proposal(trigger):
    store, ctx = await make(Phase.AWAITING_CONFIRMATION, open_proposal=proposal())
    await apply(decision(Action.INFO, trigger, callback_on=date(2026, 12, 10)), ctx)
    assert (await store.get_proposal("p1")).status == "rejected"
    assert await store.open_proposal("c1") is None


async def test_proposal_survives_when_staying_in_awaiting():
    store, ctx = await make(Phase.AWAITING_CONFIRMATION, open_proposal=proposal())
    await apply(decision(Action.CLARIFY), ctx)
    assert (await store.get_proposal("p1")).status == "open"


async def test_terminal_phase_sets_closed_at_and_outcome():
    store, ctx = await make()
    await apply(decision(Action.HANDOFF, Trigger.HUMAN_REQUESTED), ctx)
    conv = await store.get_conversation("c1")
    assert (conv.closed_at, conv.outcome, conv.phase) == (NOW, "handoff", Phase.HUMAN_HANDOFF)


async def test_callback_outcome_carries_date():
    store, ctx = await make()
    await apply(decision(Action.CALLBACK, Trigger.CALLBACK, callback_on=date(2026, 12, 10)), ctx)
    assert (await store.get_conversation("c1")).outcome == "callback:2026-12-10"


async def test_non_terminal_leaves_conversation_open():
    store, ctx = await make()
    await apply(decision(Action.INFO), ctx)
    conv = await store.get_conversation("c1")
    assert (conv.closed_at, conv.outcome) == (None, None)


async def test_mark_vulnerable_in_identification():
    store, ctx = await make(Phase.IDENTIFICATION)
    await apply(decision(Action.ASK_IDENTITY, mark_vulnerable=True), ctx)
    assert (await store.get_conversation("c1")).vulnerable is True


async def test_audit_never_stores_identity_data():
    store, ctx = await make(Phase.IDENTIFICATION)
    sig = Signals(intent=Intent.PROVIDE_IDENTITY, birth_date="12/03/1985", cpf_prefix="012")
    await apply(decision(Action.ASK_IDENTITY), replace(ctx, signals=sig))
    (row,) = store.decisions
    assert row.signals["birth_date"] == "***" and row.signals["cpf_prefix"] == "***"
    dump = repr((store.decisions, store.events))
    assert "12/03/1985" not in dump and "'012'" not in dump


async def test_audit_keeps_absent_identity_fields_empty():
    store, ctx = await make(Phase.IDENTIFICATION)
    await apply(decision(Action.ASK_IDENTITY), ctx)
    assert store.decisions[0].signals["birth_date"] is None


async def test_propose_without_option_raises():
    _, ctx = await make()
    with pytest.raises(ValueError, match="PROPOSE"):
        await apply(decision(Action.PROPOSE, Trigger.PROPOSAL_PREPARED), ctx)


async def test_confirm_without_open_proposal_raises():
    _, ctx = await make(Phase.AWAITING_CONFIRMATION)
    with pytest.raises(ValueError, match="CONFIRM"):
        await apply(_confirm(), ctx)


async def test_already_closed_conversation_keeps_closed_at_and_outcome():
    store, ctx = await make(Phase.CLOSED)
    ctx.conversation.closed_at = NOW - timedelta(days=1)
    ctx.conversation.outcome = "opt_out"
    await apply(decision(Action.INFO), ctx)
    conv = await store.get_conversation("c1")
    assert (conv.closed_at, conv.outcome) == (NOW - timedelta(days=1), "opt_out")


async def test_audit_stores_empty_identity_fields_as_none():
    store, ctx = await make(Phase.IDENTIFICATION)
    sig = Signals(intent=Intent.OTHER, birth_date="", cpf_prefix="")
    await apply(decision(Action.ASK_IDENTITY), replace(ctx, signals=sig))
    (row,) = store.decisions
    assert row.signals["birth_date"] is None and row.signals["cpf_prefix"] is None


async def test_audit_drops_free_text_signals_from_identification():
    leak = "informou nascimento 12/03/1985 e CPF 999.888.777-66"
    sig = Signals(intent=Intent.PROVIDE_IDENTITY, reason=leak, confirmation_quote=leak)
    store, ctx = await make(Phase.IDENTIFICATION)
    verified = decision(Action.PRESENT_OFFER, Trigger.IDENTITY_VERIFIED, present=True)
    await apply(verified, replace(ctx, signals=sig))  # the phase at decision time counts
    (row,) = store.decisions
    assert row.signals["reason"] is None and row.signals["confirmation_quote"] is None
    assert "999.888" not in repr((store.decisions, store.events))
    store, ctx = await make()
    await apply(decision(Action.INFO), replace(ctx, signals=sig))
    assert store.decisions[0].signals["reason"] == leak
    assert store.decisions[0].signals["confirmation_quote"] == leak
