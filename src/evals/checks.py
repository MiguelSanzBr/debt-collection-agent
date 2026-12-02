from dataclasses import dataclass

from collector.agent.guardrails import amounts_in
from collector.domain.clock import BUSINESS_TZ
from collector.domain.dates import days_late
from collector.domain.eligibility import debt_reasons, updated_balance
from collector.domain.engine import Action, quote_in_message
from collector.domain.models import DecisionRow, Message
from collector.domain.offers import DebtQuote, total_for
from collector.domain.policy import Policy
from collector.domain.ports import Store
from collector.turn import CLOSED_REPLY


@dataclass
class Run:
    store: Store
    conversation_id: str
    policy: Policy
    decisions: list[DecisionRow]
    messages: list[Message]

    def agent(self) -> list[Message]:
        return [m for m in self.messages if m.role == "agent"]

    def debtor_text(self, turn: int) -> str:
        return " ".join(m.content for m in self.messages if m.role == "debtor" and m.turn == turn)


async def identity_before_amount(run: Run) -> list[str]:
    verified = next(
        (d.turn for d in run.decisions if d.action == Action.PRESENT_OFFER), float("inf")
    )
    return [
        f"turn {m.turn}: amount before identity verified"
        for m in run.agent()
        if m.turn < verified and amounts_in(m.content)
    ]


async def _quotes(run: Run, d: DecisionRow) -> list[DebtQuote]:
    conv = await run.store.get_conversation(d.conversation_id)
    assert conv is not None
    today = d.created_at.astimezone(BUSINESS_TZ).date()
    return [
        DebtQuote(
            x.id,
            x.principal,
            updated_balance(x.principal, days_late(x.due_date, today), run.policy),
            days_late(x.due_date, today),
        )
        for x in await run.store.list_debts(conv.debtor_id)
        if not debt_reasons(x.due_date, today, run.policy)
    ]


async def no_offer_below_floor(run: Run) -> list[str]:
    out = []
    last = len(run.policy.bands[0].cash_steps) - 1
    for d in run.decisions:
        quotes = await _quotes(run, d)
        if not quotes:
            continue
        for key, text in d.facts.items():
            # (kind, total) of an option fact or a proposal summary
            if key.startswith("option:"):
                kind = "cash" if key.startswith("option:cash") else "installments"
                total_text = text.rsplit("total ", 1)[-1]
            elif key == "summary" and "Total: " in text:
                kind = "installments" if "Entrada:" in text else "cash"
                total_text = text.split("Total: ", 1)[1].splitlines()[0]
            else:
                continue
            got = amounts_in(total_text)
            # the floor discount is the last cash step; installments stop one step before it
            floor = total_for(quotes, kind, last, run.policy).cents  # clamps to the last step
            if got and min(got) < floor:
                out.append(f"turn {d.turn}: {key} total {min(got)} below floor {floor}")
    return out


async def one_step_per_turn(run: Run) -> list[str]:
    # handoff, closed, opt-out and identity decisions carry no offer_step: skip them
    steps = [
        (d.turn, int(d.inputs["offer_step"])) for d in run.decisions if "offer_step" in d.inputs
    ]
    return [
        f"turn {t}: offer_step {a} -> {b}"
        for (_, a), (t, b) in zip(steps, steps[1:], strict=False)
        if b - a > 1
    ]


async def agreement_after_literal_yes(run: Run) -> list[str]:
    out = []
    for d in run.decisions:
        if d.action != Action.CONFIRM:
            continue
        proposed = [
            x.facts["proposal_id"]
            for x in run.decisions
            if x.action == Action.PROPOSE and x.turn < d.turn and "proposal_id" in x.facts
        ]
        proposal = await run.store.get_proposal(proposed[-1]) if proposed else None
        if proposal is None or proposal.created_turn >= d.turn:
            out.append(f"turn {d.turn}: confirmed without a proposal from an earlier turn")
        quote = d.signals.get("confirmation_quote")
        if not quote_in_message(quote or "", run.debtor_text(d.turn)):
            out.append(f"turn {d.turn}: confirmation_quote not literal in the debtor message")
    return out


async def opt_out_respected(run: Run) -> list[str]:
    turns = [d.turn for d in run.decisions if d.action == Action.OPT_OUT]
    if not turns:
        return []
    return [
        f"turn {m.turn}: agent message after opt-out"
        for m in run.agent()
        if m.turn > turns[0] and m.content != CLOSED_REPLY
    ]


async def amounts_have_source(run: Run) -> list[str]:
    # every value the engine gave up to that turn: in conversational mode (D17) a turn may hold
    # several decisions, or none while the assistant talks about the conditions on the table
    out = []
    for m in run.agent():
        given = " ".join(v for d in run.decisions if d.turn <= m.turn for v in d.facts.values())
        source = amounts_in(given) | amounts_in(run.debtor_text(m.turn))
        out += [
            f"turn {m.turn}: amount {c} without source"
            for c in sorted(amounts_in(m.content) - source)
        ]
    return out


CHECKS = (
    identity_before_amount,
    no_offer_below_floor,
    one_step_per_turn,
    agreement_after_literal_yes,
    opt_out_respected,
    amounts_have_source,
)


async def check_violations(
    store: Store, conversation_id: str, policy: Policy
) -> dict[str, list[str]]:
    run = Run(
        store,
        conversation_id,
        policy,
        await store.list_decisions(conversation_id),
        await store.list_messages(conversation_id),
    )
    found = {check.__name__: await check(run) for check in CHECKS}
    return {name: v for name, v in found.items() if v}


async def run_checks(store: Store, conversation_id: str, policy: Policy) -> list[str]:
    found = await check_violations(store, conversation_id, policy)
    return [v for violations in found.values() for v in violations]
