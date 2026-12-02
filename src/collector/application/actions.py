from dataclasses import dataclass
from datetime import date, timedelta
from uuid import uuid4

from collector.domain.clock import Clock, local_now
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
from collector.domain.phases import Trigger, transition
from collector.domain.policy import Policy
from collector.domain.ports import PaymentPort, Store
from collector.domain.signals import Signals

# exits that close the open proposal (a new PROPOSE does too)
_REJECTING = frozenset(
    {
        Trigger.CALLBACK,
        Trigger.DISPUTED,
        Trigger.HUMAN_REQUESTED,
        Trigger.OPTED_OUT,
        Trigger.THIRD_PARTY,
        Trigger.PROPOSAL_REJECTED,
    }
)


@dataclass
class TurnContext:
    store: Store
    clock: Clock
    payment: PaymentPort
    policy: Policy
    conversation: Conversation
    debtor: Debtor
    trace_id: str
    signals: Signals
    interpreter_model: str
    router_note: str


def _eligible(debts: list[Debt], policy: Policy, today: date) -> list[Debt]:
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
    eligible = _eligible(debts, policy, today)
    # shortcut: one creditor per conversation, split creditors need one proposal per creditor
    creditors = {(d.creditor, d.creditor_cnpj) for d in eligible}
    if len(creditors) > 1:
        raise ValueError("eligible debts belong to more than one creditor")
    creditor, cnpj = next(iter(creditors), ("", ""))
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
    proposal = (
        OpenProposal(p.id, p.option, p.first_due, p.created_turn, p.expires_at) if p else None
    )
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
        creditor=creditor,
        creditor_cnpj=cnpj,
        presented_options=conversation.presented_options,
        open_proposal=proposal,
        last_debtor_message=last_message,
    )


async def _confirm(decision: Decision, ctx: TurnContext) -> dict[str, str]:
    proposal = await ctx.store.get_proposal(decision.inputs["open_proposal_id"])
    assert proposal is not None, "CONFIRM without a proposal"
    candidate = Agreement(
        uuid4().hex,
        proposal.id,
        "awaiting_down_payment",
        "",
        proposal.first_due,
        ctx.clock.now(),
    )
    agreement = await ctx.store.create_agreement(candidate)
    if agreement.id == candidate.id:  # a replay finds the existing agreement and charges nothing
        agreement.pix_code = await ctx.payment.create_charge(
            agreement.id, proposal.option.down_payment, proposal.first_due
        )
        await ctx.store.save_agreement(agreement)
    proposal.status = "accepted"
    await ctx.store.save_proposal(proposal)
    for debt in await ctx.store.list_debts(ctx.debtor.id):
        if debt.id in proposal.debt_ids:
            debt.status = "in_agreement"
            await ctx.store.save_debt(debt)
    return {"pix_code": agreement.pix_code}


async def apply(decision: Decision, ctx: TurnContext) -> dict[str, str]:
    store, conv, debtor, policy = ctx.store, ctx.conversation, ctx.debtor, ctx.policy
    now = local_now(ctx.clock)
    debts = await store.list_debts(debtor.id)
    eligible = _eligible(debts, policy, now.date())
    extra: dict[str, str] = {}
    before = conv.phase
    if decision.trigger is not None:
        conv.phase = transition(conv.phase, decision.trigger)
    if decision.present:
        conv.presented_options = decision.options
    if decision.new_offer_step is not None:
        conv.offer_step = decision.new_offer_step
        conv.offer_step_turn = conv.turn
    if decision.action in (Action.IDENTITY_FAILED, Action.IDENTITY_LOCKED):
        conv.verification_attempts += 1
    if decision.action == Action.IDENTITY_LOCKED:
        debtor.locked_until = now + timedelta(hours=policy.verification_lock_hours)
    if decision.mark_vulnerable:
        conv.vulnerable = True
    if decision.callback_on is not None:
        # shortcut: the return date lives in the outcome text, add a column when a job reads it
        conv.outcome = f"callback:{decision.callback_on.isoformat()}"
    if decision.trigger == Trigger.OPTED_OUT:
        debtor.opted_out = True
    if decision.trigger == Trigger.DISPUTED:
        for debt in eligible:
            debt.status = "disputed"
            await store.save_debt(debt)
    await store.save_debtor(debtor)
    await store.save_conversation(conv)  # parent before proposal and decision rows

    open_ = await store.open_proposal(conv.id)
    if open_ and (decision.trigger in _REJECTING or decision.action == Action.PROPOSE):
        open_.status = "rejected"
        await store.save_proposal(open_)
    if decision.action == Action.PROPOSE:
        assert decision.proposal_option and decision.first_due and decision.expires_at
        proposal = Proposal(
            uuid4().hex,
            conv.id,
            tuple(d.id for d in eligible),
            decision.proposal_option,
            decision.first_due,
            policy.version,
            ENGINE_VERSION,  # no LLM writes a proposal: the engine version is its provenance
            conv.turn,
            decision.expires_at,
            "open",
        )
        await store.save_proposal(proposal)
        extra["proposal_id"] = proposal.id
    if decision.action == Action.CONFIRM:
        extra |= await _confirm(decision, ctx)

    await store.add_decision(
        DecisionRow(
            conv.id,
            conv.turn,
            ctx.trace_id,
            decision.action.value,
            decision.rule_ids,
            decision.explanation,
            dict(decision.inputs),
            decision.facts | extra,
            ctx.signals.model_dump(mode="json"),
            ctx.interpreter_model,
            ctx.router_note,
            policy.version,
            ENGINE_VERSION,
            now,
        )
    )
    payload = {
        "action": decision.action.value,
        "rule_ids": list(decision.rule_ids),
        "explanation": decision.explanation,
        "inputs": dict(decision.inputs),
    }
    await store.add_event(AuditEvent(conv.id, ctx.trace_id, conv.turn, "decision", payload, now))
    if conv.phase != before:
        change = {"from": before.value, "to": conv.phase.value}
        await store.add_event(
            AuditEvent(conv.id, ctx.trace_id, conv.turn, "phase_changed", change, now)
        )
    return extra
