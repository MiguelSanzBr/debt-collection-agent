from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from typing import Any, Literal
from uuid import uuid4

from collector.domain.clock import BUSINESS_TZ, Clock
from collector.domain.dates import days_late
from collector.domain.eligibility import debt_reasons, updated_balance
from collector.domain.engine import (
    ENGINE_VERSION,
    Action,
    Decision,
    EngineState,
    OpenProposal,
)
from collector.domain.models import (
    Agreement,
    AuditEvent,
    Conversation,
    Debt,
    Debtor,
    DecisionRow,
    Proposal,
)
from collector.domain.offers import DebtQuote
from collector.domain.phases import TERMINAL, Phase, Trigger, transition
from collector.domain.policy import Policy
from collector.domain.ports import PaymentPort, Store
from collector.domain.signals import Signals

# triggers that leave AWAITING_CONFIRMATION without accepting the open proposal
_REJECTING = {
    Trigger.CALLBACK,
    Trigger.DISPUTED,
    Trigger.HUMAN_REQUESTED,
    Trigger.OPTED_OUT,
    Trigger.THIRD_PARTY,
    Trigger.PROPOSAL_REJECTED,
}


@dataclass
class TurnContext:
    store: Store
    clock: Clock
    payment: PaymentPort
    policy: Policy
    conversation: Conversation
    debtor: Debtor
    open_proposal: Proposal | None
    trace_id: str
    prompt_id: str
    signals: Signals
    interpreter_model: str
    router_note: str


def _eligible(debts: list[Debt], today: date, policy: Policy) -> list[Debt]:
    return [d for d in debts if d.status == "open" and not debt_reasons(d.due_date, today, policy)]


def build_state(
    conversation: Conversation,
    debtor: Debtor,
    debts: list[Debt],
    open_proposal: Proposal | None,
    policy: Policy,
    today: date,
    last_message: str,
) -> EngineState:
    eligible = _eligible(debts, today, policy)
    # shortcut: one creditor per conversation, split the conversation when that stops holding
    if len({(d.creditor, d.creditor_cnpj) for d in eligible}) > 1:
        raise ValueError("more than one creditor in the conversation")
    quotes = tuple(
        DebtQuote(
            d.id,
            d.principal,
            updated_balance(d.principal, days_late(d.due_date, today), policy),
            days_late(d.due_date, today),
        )
        for d in eligible
    )
    p = open_proposal
    return EngineState(
        phase=conversation.phase,
        turn=conversation.turn,
        verification_attempts=conversation.verification_attempts,
        offer_step=conversation.offer_step,
        offer_step_turn=conversation.offer_step_turn,
        vulnerable=conversation.vulnerable,
        birth_date=debtor.birth_date,
        cpf_prefix=debtor.cpf_prefix,
        quotes=quotes,
        creditor=eligible[0].creditor if eligible else "",
        creditor_cnpj=eligible[0].creditor_cnpj if eligible else "",
        presented_options=conversation.presented_options,
        open_proposal=(
            OpenProposal(p.id, p.option, p.first_due, p.created_turn, p.expires_at) if p else None
        ),
        last_debtor_message=last_message,
        identity_known=(conversation.birth_confirmed, conversation.cpf_confirmed),
    )


async def _set_status(
    store: Store, debts: list[Debt], status: Literal["open", "disputed", "in_agreement"]
) -> None:
    for d in debts:
        await store.save_debt(replace(d, status=status))


async def _reject(store: Store, proposal: Proposal | None) -> None:
    if proposal:
        await store.save_proposal(replace(proposal, status="rejected"))


async def apply(decision: Decision, ctx: TurnContext) -> dict[str, str]:
    store, conv, debtor = ctx.store, ctx.conversation, ctx.debtor
    now = ctx.clock.now()
    extra: dict[str, str] = {}
    eligible = _eligible(
        await store.list_debts(debtor.id), now.astimezone(BUSINESS_TZ).date(), ctx.policy
    )
    open_proposal = ctx.open_proposal
    old_phase = conv.phase
    trigger = decision.trigger

    if trigger:
        conv.phase = transition(old_phase, trigger)
    if decision.present:
        conv.presented_options = decision.options
    if decision.action == Action.PRESENT_OFFER or decision.new_offer_step is not None:
        conv.offer_step = decision.new_offer_step or 0
        conv.offer_step_turn = conv.turn
    if decision.action in (Action.IDENTITY_FAILED, Action.IDENTITY_LOCKED):
        conv.verification_attempts += 1
    if decision.identity_known is not None:
        conv.birth_confirmed, conv.cpf_confirmed = decision.identity_known
    if decision.action == Action.IDENTITY_LOCKED:
        debtor.locked_until = now + timedelta(hours=ctx.policy.verification_lock_hours)
    if decision.mark_vulnerable:
        conv.vulnerable = True
    if trigger == Trigger.OPTED_OUT:
        debtor.opted_out = True
    if trigger == Trigger.DEBTOR_RESUMED:  # open again: no longer closed, no outcome yet
        conv.closed_at, conv.outcome = None, None
    if old_phase != conv.phase and conv.phase in TERMINAL:
        conv.closed_at = now
        conv.outcome = (
            f"callback:{decision.callback_on.isoformat()}"  # shortcut: no callback column
            if decision.action == Action.CALLBACK and decision.callback_on
            else decision.action.value
        )

    await store.save_debtor(debtor)
    await store.save_conversation(conv)  # parent before proposal and agreement

    if old_phase != conv.phase:
        payload = {"from": old_phase.value, "to": conv.phase.value}
        await _event(ctx, now, "phase_changed", payload)
    if decision.action == Action.PROPOSE:
        await _reject(store, open_proposal)
        if not (decision.proposal_option and decision.first_due and decision.expires_at):
            raise ValueError("PROPOSE without option, first_due or expires_at")
        new = Proposal(
            uuid4().hex,
            conv.id,
            tuple(d.id for d in eligible),
            decision.proposal_option,
            decision.first_due,
            ctx.policy.version,
            ctx.prompt_id,
            conv.turn,
            decision.expires_at,
            "open",
        )
        await store.save_proposal(new)
        extra["proposal_id"] = new.id
    elif old_phase == Phase.AWAITING_CONFIRMATION and trigger in _REJECTING:
        await _reject(store, open_proposal)
    if trigger == Trigger.DISPUTED:
        await _set_status(store, eligible, "disputed")
    if trigger == Trigger.DEBTOR_RESUMED:  # the debtor withdrew the dispute by coming back (R29)
        # shortcut: reopens every disputed debt of the debtor; link a dispute to its debts if
        # one debtor ever disputes in two conversations
        debts = await store.list_debts(debtor.id)
        await _set_status(store, [d for d in debts if d.status == "disputed"], "open")
    if decision.action == Action.CONFIRM:
        if open_proposal is None:
            raise ValueError("CONFIRM without an open proposal")
        extra["pix_code"] = await _confirm(ctx, open_proposal, now)

    await store.add_decision(
        DecisionRow(
            conv.id,
            conv.turn,
            ctx.trace_id,
            decision.action.value,
            decision.rule_ids,
            decision.explanation,
            decision.inputs,
            {**decision.facts, **extra},
            _redacted(ctx.signals, old_phase),
            ctx.interpreter_model,
            ctx.router_note,
            ctx.policy.version,
            ENGINE_VERSION,
            now,
        )
    )
    await _event(
        ctx,
        now,
        "decision",
        {
            "action": decision.action.value,
            "rule_ids": list(decision.rule_ids),
            "explanation": decision.explanation,
            "inputs": decision.inputs,
        },
    )
    return extra


async def _confirm(ctx: TurnContext, proposal: Proposal, now: datetime) -> str:
    store = ctx.store
    mine = Agreement(
        uuid4().hex,
        proposal.id,
        "awaiting_down_payment",
        "",
        proposal.first_due,
        now,
    )
    agreement = await store.create_agreement(mine)
    # locked: a concurrent CONFIRM on the same debts waits here, then sees them taken
    debts = {d.id: d for d in await store.list_debts(ctx.debtor.id, for_update=True)}
    if agreement.id == mine.id:  # new: the charge is created once per proposal
        if any(i not in debts or debts[i].status != "open" for i in proposal.debt_ids):
            raise ValueError("CONFIRM with a debt no longer open")  # the turn rolls back
        pix = await ctx.payment.create_charge(
            agreement.id, proposal.option.down_payment, proposal.first_due
        )
        agreement = replace(agreement, pix_code=pix)
        await store.save_agreement(agreement)
    await store.save_proposal(replace(proposal, status="accepted"))
    await _set_status(store, [debts[i] for i in proposal.debt_ids if i in debts], "in_agreement")
    return agreement.pix_code


async def _event(ctx: TurnContext, now: datetime, kind: str, payload: dict[str, Any]) -> None:
    c = ctx.conversation
    await ctx.store.add_event(AuditEvent(c.id, ctx.trace_id, c.turn, kind, payload, now))


def _redacted(signals: Signals, phase: Phase) -> dict[str, Any]:
    out = signals.model_dump(mode="json")
    for key in ("birth_date", "cpf_prefix"):  # LGPD: keep the key, never the value
        out[key] = "***" if out[key] else None  # "" means the debtor sent nothing
    if phase == Phase.IDENTIFICATION:  # R9: free text may quote the identity data
        out["reason"] = out["confirmation_quote"] = None
    return out
