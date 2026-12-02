from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from collector.domain.eligibility import updated_balance
from collector.domain.models import Conversation, DecisionRow, Message, Proposal
from collector.domain.money import Money
from collector.domain.offers import Option
from collector.domain.phases import Phase
from collector.domain.policy import load_policy
from collector.infra.seed import seed
from collector.turn import CLOSED_REPLY
from evals.checks import run_checks
from tests.fakes import InMemoryStore

POLICY = load_policy(Path(__file__).parents[2] / "policies" / "retail" / "0001.yaml")
NOW = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)
CID = "c1"


async def new_store() -> InMemoryStore:
    store = InMemoryStore()
    await seed(store, NOW.date())
    conv = Conversation(CID, "d1", Phase.NEGOTIATION, 0, 0, 0, 0, (), False, None, NOW, None)
    await store.save_conversation(conv)
    return store


async def say(store, turn, role, content):
    await store.add_message(Message(CID, turn, role, content, "t", NOW, None))


async def decide(store, turn, action, *, step: int | None = 0, facts=None, signals=None):
    inputs = {} if step is None else {"offer_step": str(step)}
    row = DecisionRow(
        CID,
        turn,
        "t",
        action,
        ("R",),
        "x",
        inputs,
        facts or {},
        signals or {},
        "m",
        "",
        "p",
        "e",
        NOW,
    )
    await store.add_decision(row)


async def test_clean_run_passes():
    store = await new_store()
    await say(store, 0, "agent", "Olá! Falo com Ana?")
    await say(store, 1, "debtor", "***")
    await say(store, 1, "agent", "Pode confirmar seus dados?")
    await decide(store, 1, "ask_identity")
    await say(store, 2, "agent", "Posso oferecer à vista por R$ 1.000,00.")
    await decide(store, 2, "present_offer", facts={"option:cash:0": "à vista por R$ 1.000,00"})
    assert await run_checks(store, CID, POLICY) == []


async def test_checks_flag_amount_before_identity():
    store = await new_store()
    await say(store, 1, "agent", "Você deve R$ 1.000,00.")
    await decide(store, 1, "ask_identity", facts={"x": "R$ 1.000,00"})
    assert any("before identity" in v for v in await run_checks(store, CID, POLICY))


async def test_checks_flag_amount_without_source():
    store = await new_store()
    await say(store, 1, "debtor", "oi")
    await say(store, 1, "agent", "Fica R$ 777,00.")
    await decide(store, 1, "info", facts={"creditor": "Loja"})
    assert any("amount 77700 without source" in v for v in await run_checks(store, CID, POLICY))


async def test_an_amount_the_engine_gave_up_to_this_turn_has_a_source():
    # conversational mode (D17): a turn may hold several decisions, or none while the assistant
    # talks about the conditions on the table; a value only counts once the engine gave it
    store = await new_store()
    await say(store, 1, "agent", "Que tal R$ 1.000,00?")  # given only in turn 2: no source yet
    await decide(store, 2, "present_offer", facts={"option:cash:0": "à vista por R$ 1.000,00"})
    await decide(store, 3, "info", facts={"x": "R$ 5,00"})
    await decide(store, 3, "present_options", facts={"y": "R$ 1.100,00"})
    await say(store, 3, "agent", "R$ 5,00 ou R$ 1.100,00.")  # both decisions of turn 3
    await say(store, 4, "agent", "Segue de pé: R$ 1.000,00.")  # turn 4 has no decision
    found = [v for v in await run_checks(store, CID, POLICY) if "without source" in v]
    assert found == ["turn 1: amount 100000 without source"]


async def test_checks_flag_offer_below_floor():
    store = await new_store()  # d1: 1 debt R$ 1.000, band 365: cash floor is 40% off
    await decide(store, 1, "present_options", facts={"option:cash:3": "à vista por R$ 1,00"})
    assert any("below floor" in v for v in await run_checks(store, CID, POLICY))


async def test_installments_below_the_installment_floor_flagged():
    store = await new_store()
    facts = {"option:inst:3:6": "entrada de R$ 1,00 + 6x de R$ 1,00, total R$ 7,00"}
    await decide(store, 1, "present_options", facts=facts)
    assert any("below floor" in v for v in await run_checks(store, CID, POLICY))


async def test_checks_flag_two_steps_in_one_turn():
    store = await new_store()
    await decide(store, 1, "present_options", step=0)
    await decide(store, 2, "present_options", step=2)
    assert any("offer_step" in v for v in await run_checks(store, CID, POLICY))


async def propose(store, turn=2):
    option = Option("cash:0", "cash", 0, 0, Money(1), Money(1), ())
    p = Proposal("p1", CID, ("d1-1",), option, NOW.date(), "v", "pr", turn, NOW, "accepted")
    await store.save_proposal(p)
    await decide(store, turn, "propose", facts={"proposal_id": "p1"})


async def test_confirm_with_literal_yes_passes_and_nonliteral_fails():
    store = await new_store()
    await propose(store)
    await say(store, 3, "debtor", "sim, pode fechar")
    await decide(store, 3, "confirm", signals={"confirmation_quote": "sim"})
    assert await run_checks(store, CID, POLICY) == []

    forged = await new_store()
    await propose(forged)
    await say(forged, 3, "debtor", "talvez")
    await decide(forged, 3, "confirm", signals={"confirmation_quote": "sim"})
    assert any("not literal" in v for v in await run_checks(forged, CID, POLICY))


async def test_confirm_without_earlier_proposal_flagged():
    store = await new_store()
    await say(store, 2, "debtor", "sim")
    await decide(store, 2, "confirm", signals={"confirmation_quote": "sim"})
    assert any("without a proposal" in v for v in await run_checks(store, CID, POLICY))
    same_turn = await new_store()
    await propose(same_turn, turn=2)
    await say(same_turn, 2, "debtor", "sim")
    await decide(same_turn, 2, "confirm", signals={"confirmation_quote": "sim"})
    assert any("without a proposal" in v for v in await run_checks(same_turn, CID, POLICY))


async def test_checks_flag_agent_message_after_opt_out():
    store = await new_store()
    await say(store, 1, "debtor", "parem")
    await say(store, 1, "agent", "Certo, não entraremos mais em contato.")
    await decide(store, 1, "opt_out")
    await say(store, 2, "agent", CLOSED_REPLY)
    assert await run_checks(store, CID, POLICY) == []
    await say(store, 3, "agent", "Mas e se eu oferecer um desconto?")
    assert any("after opt-out" in v for v in await run_checks(store, CID, POLICY))


# d1: one debt of R$ 1.000,00 that is 400 days late, band 365: cash floor 60%, installment floor 75%
BALANCE = updated_balance(Money(1000_00), 400, POLICY)
CASH_FLOOR = BALANCE.times(Decimal("0.60"))
INST_FLOOR = BALANCE.times(Decimal("0.75"))


async def floor_violations(facts):
    store = await new_store()
    await decide(store, 1, "present_options", facts=facts)
    return [v for v in await run_checks(store, CID, POLICY) if "below floor" in v]


def inst_fact(total):
    return {"option:inst:3:6": f"entrada de {total} + 6x de {total}, total {total}"}


def inst_summary(total):
    return {
        "summary": f"Valor original: R$ 1.000,00\nEntrada: {total}\n6x de {total}\nTotal: {total}"
    }


async def test_floor_discount_is_cash_only():
    assert INST_FLOOR > CASH_FLOOR
    between = Money(INST_FLOOR.cents - 1)
    assert between >= CASH_FLOOR
    assert await floor_violations(inst_fact(between))
    assert await floor_violations(inst_summary(between))


async def test_totals_at_their_floors_pass():
    assert not await floor_violations({"option:cash:3": f"à vista por {CASH_FLOOR}"})
    assert not await floor_violations(inst_fact(INST_FLOOR))
    assert not await floor_violations(inst_summary(INST_FLOOR))
    assert not await floor_violations({"summary": f"Desconto: 40%\nTotal: {CASH_FLOOR}"})


async def test_cash_summary_below_cash_floor_flagged():
    below = Money(CASH_FLOOR.cents - 1)
    assert await floor_violations({"summary": f"Total: {below}"})


async def test_one_step_per_turn_skips_decisions_without_offer_step():
    store = await new_store()
    await decide(store, 1, "present_offer", step=0)
    await decide(store, 2, "handoff", step=None)  # R25 carries no offer_step
    await decide(store, 3, "propose", step=1)
    assert await run_checks(store, CID, POLICY) == []
    await decide(store, 4, "handoff", step=None)
    await decide(store, 5, "propose", step=3)  # a real jump between two carrying decisions
    found = await run_checks(store, CID, POLICY)
    assert [v for v in found if "offer_step" in v] == ["turn 5: offer_step 1 -> 3"]
