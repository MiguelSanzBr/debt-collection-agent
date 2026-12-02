import re
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from collector.agent.replies import template_reply
from collector.domain.engine import (
    Action,
    Decision,
    EngineState,
    OpenProposal,
    decide,
    normalize_future_date,
    option_facts,
)
from collector.domain.money import Money
from collector.domain.offers import DebtQuote, band_for, build_options, validate
from collector.domain.phases import InvalidTransition, Phase, Trigger, transition
from collector.domain.policy import load_policy
from collector.domain.signals import Intent, Signals

P = load_policy(Path(__file__).parents[2] / "policies" / "retail" / "0001.yaml")
NOW = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)  # terça-feira, 12:00 em Brasília
QUOTE = DebtQuote("d1", Money.of("1500"), Money.of("2000"), 400)


def _opts(step=0, **kw):
    return tuple(build_options([QUOTE], step, P, **kw)[0])


NEG = EngineState(
    phase=Phase.NEGOTIATION,
    turn=3,
    verification_attempts=0,
    offer_step=0,
    offer_step_turn=1,
    vulnerable=False,
    birth_date=date(1985, 3, 12),
    cpf_prefix="123",
    quotes=(QUOTE,),
    creditor="Banco Exemplo S.A.",
    creditor_cnpj="00.000.000/0001-91",
    presented_options=_opts()[:2],
    open_proposal=None,
    last_debtor_message="",
)
PROPOSAL = OpenProposal("p1", _opts()[1], date(2026, 12, 4), 2, NOW + timedelta(hours=10))
AWAIT = replace(NEG, phase=Phase.AWAITING_CONFIRMATION, open_proposal=PROPOSAL)


def run(intent: Intent, state: EngineState = NEG, now: datetime = NOW, **fields) -> Decision:
    return decide(state, Signals(intent=intent, **fields), P, now)


def facts_text(d: Decision) -> str:
    return " | ".join(d.facts.values())


@pytest.mark.parametrize("intent", [Intent.REJECT, Intent.PRICE_OBJECTION])
def test_r14_objection_moves_one_step(intent):
    d = run(intent)
    assert d.action == Action.PRESENT_OPTIONS and d.new_offer_step == 1 and d.trigger is None
    assert "R14" in d.rule_ids and {o.step for o in d.options} == {1}
    assert "R$ 1.600,00" in facts_text(d)  # à vista no degrau 1
    assert d.facts["improved"] == "sim"  # the assistant may say it got a better condition


def test_r14_holding_the_step_is_not_an_improvement():
    d = run(Intent.PRICE_OBJECTION, replace(NEG, offer_step=1, offer_step_turn=NEG.turn))
    assert "improved" not in d.facts


def test_r14_objection_after_proposal_rejects_it():
    d = run(Intent.REJECT, AWAIT)
    assert (d.action, d.trigger, d.new_offer_step) == (
        Action.PRESENT_OPTIONS,
        Trigger.PROPOSAL_REJECTED,
        1,
    )


def test_r14_one_step_per_turn():
    d = run(Intent.PRICE_OBJECTION, replace(NEG, offer_step=1, offer_step_turn=NEG.turn))
    assert d.action == Action.PRESENT_OPTIONS and d.new_offer_step is None
    assert {o.step for o in d.options} == {1}
    assert "um degrau por turno" in d.explanation


def test_r14_floor_reached_hides_value():
    d = run(Intent.REJECT, replace(NEG, offer_step=3, presented_options=_opts(3)[:1]))
    assert d.action == Action.FLOOR_REACHED and d.new_offer_step is None
    assert "R14" in d.rule_ids and d.facts["offer_human"] and d.facts["offer_callback"]
    assert {o.step for o in d.options} == {3}
    # só repete o degrau atual (o piso, já apresentado); nenhum valor novo
    assert "R$ 1.200,00" in facts_text(d) and "R$ 1.600,00" not in facts_text(d)


def test_r14_floor_after_proposal_rejects_it():
    d = run(Intent.REJECT, replace(AWAIT, offer_step=3))
    assert (d.action, d.trigger) == (Action.FLOOR_REACHED, Trigger.PROPOSAL_REJECTED)


def test_r15_monthly_amount_fit():
    d = run(Intent.MONTHLY_AMOUNT, monthly_amount=Decimal("200"), down_payment=Decimal("300"))
    assert d.action == Action.PRESENT_OPTIONS and "R15" in d.rule_ids and d.trigger is None
    inst = [o for o in d.options if o.kind == "installments"]
    assert len(d.options) == len(inst) == 1  # the plan that fits, not "option 1 or 2" again
    assert max(inst[0].installments) <= Money.of("200")
    assert inst[0].down_payment == Money.of("300")
    assert "missing" not in d.facts


def test_r15_debtor_numbers_become_facts():
    d = run(Intent.MONTHLY_AMOUNT, monthly_amount=Decimal("200"), down_payment=Decimal("300"))
    assert d.facts["debtor_monthly_amount"] == "R$ 200,00"
    assert d.facts["debtor_down_payment"] == "R$ 300,00"
    d = run(Intent.PREFER_INSTALLMENTS, installments=6)
    assert not {"debtor_monthly_amount", "debtor_down_payment"} & d.facts.keys()


def test_r15_too_low_offers_alternatives():
    d = run(Intent.MONTHLY_AMOUNT, monthly_amount=Decimal("10"))
    assert d.action == Action.PRESENT_OPTIONS
    assert d.facts["missing"] == "monthly_amount_too_low"
    assert d.facts["offer_human"] and d.facts["offer_callback"]
    # the closest plan (the smallest installment), not a cash-only dead end
    assert [o.id for o in d.options] == [f"inst:0:{P.max_installments}"]


def test_r15_prefer_installments_with_count_and_counteroffer_from_awaiting():
    d = run(Intent.PREFER_INSTALLMENTS, AWAIT, installments=12)
    assert d.action == Action.PRESENT_OPTIONS and d.trigger == Trigger.PROPOSAL_REJECTED
    assert [o.id for o in d.options] == ["inst:0:12"]


def test_r15_prefer_cash_only_cash():
    d = run(Intent.PREFER_CASH)
    assert [o.id for o in d.options] == ["cash:0"] and d.action == Action.PRESENT_OPTIONS


def test_awaiting_counteroffer_returns_to_negotiation():
    d = run(Intent.MONTHLY_AMOUNT, AWAIT, monthly_amount=Decimal("300"))
    assert d.trigger == Trigger.PROPOSAL_REJECTED
    assert transition(AWAIT.phase, d.trigger) == Phase.NEGOTIATION
    d = run(Intent.PREFER_CASH, AWAIT)
    assert d.trigger == Trigger.PROPOSAL_REJECTED


def test_r12_vulnerability_extends_and_offers_human():
    d = run(Intent.VULNERABILITY, vulnerability="illness", installments=None)
    assert d.mark_vulnerable and d.facts["offer_human"] and "R12" in d.rule_ids
    assert d.action == Action.PRESENT_OPTIONS
    d2 = run(Intent.PREFER_INSTALLMENTS, replace(NEG, vulnerable=True), installments=30)
    assert [o.id for o in d2.options] == ["inst:0:30"]
    d3 = run(Intent.PREFER_INSTALLMENTS, NEG, installments=30)
    assert d3.facts["missing"] == "installments_out_of_range"
    d4 = run(Intent.VULNERABILITY, vulnerability="illness", installments=None)
    assert d4.options == d.options


def test_r12_vulnerability_unlocks_long_installments_in_following_turn():
    d = run(Intent.MONTHLY_AMOUNT, replace(NEG, vulnerable=True), monthly_amount=Decimal("60"))
    assert int(d.options[-1].id.split(":")[2]) > P.max_installments


def test_r11_info_repeats_options_or_open_proposal():
    d = run(Intent.ASK_INFO)
    assert d.action == Action.INFO and d.trigger is None and d.rule_ids
    assert d.options == NEG.presented_options
    d = run(Intent.OTHER, AWAIT)
    assert d.action == Action.INFO and [o.id for o in d.options] == ["inst:0:6"]
    assert "04/12/2026" in d.facts["summary"] and "01/12/2026 22:00" in d.facts["summary"]
    assert d.rule_ids == ("R11",)


def test_r11_info_on_expired_proposal_reoffers():
    d = run(Intent.PROVIDE_IDENTITY, AWAIT, now=NOW + timedelta(days=5))
    assert (d.action, d.trigger) == (Action.PRESENT_OPTIONS, Trigger.PROPOSAL_REJECTED)
    assert "proposta vencida" in d.explanation and "summary" not in d.facts


def test_r18_accept_prepares_proposal_with_summary():
    d = run(Intent.ACCEPT, installments=6)
    assert (d.action, d.trigger) == (Action.PROPOSE, Trigger.PROPOSAL_PREPARED)
    assert "R18" in d.rule_ids and d.proposal_option.id == "inst:0:6"
    assert d.first_due == date(2026, 12, 4)  # 3 dias úteis depois de terça
    assert [o.id for o in d.options] == ["inst:0:6"]
    assert "Entrada: R$ 190,00" in d.facts["summary"]
    assert "Primeiro vencimento: 04/12/2026" in d.facts["summary"]
    assert d.facts["expires_at"] == "03/12/2026 12:00"
    assert "Válida até: 03/12/2026 12:00" in d.facts["summary"]


def test_r18_accept_single_presented_option_and_cash():
    d = run(Intent.ACCEPT, replace(NEG, presented_options=_opts()[:1]))
    assert d.action == Action.PROPOSE and d.proposal_option.id == "cash:0"


def test_r18_accept_ambiguous_clarifies():
    d = run(Intent.ACCEPT)
    assert d.action == Action.CLARIFY and "R16" in d.rule_ids and d.trigger is None
    assert d.proposal_option is None and d.facts["reason"] == "ambiguous_option"


def test_r16_accept_unknown_installments_clarifies():
    for n in (99, 0, -1):
        d = run(Intent.ACCEPT, installments=n)
        assert d.action == Action.CLARIFY and "R16" in d.rule_ids
    for bad in (_opts(1)[:1], _opts(1)[1:2]):  # step above the current one
        assert run(Intent.ACCEPT, replace(NEG, presented_options=bad)).action == Action.CLARIFY
    # a unique pick that fails validate is never proposed: fresh options instead
    forged = replace(_opts()[1], total=Money.of("100"), installments=(Money.of("90"),))
    stale = replace(NEG, presented_options=(forged,))  # fails validate (discount above policy)
    assert run(Intent.ACCEPT, stale).options == _opts()
    extended = _opts(extended=True, installments=30)[-1]  # 30x only valid for a vulnerable debtor
    d = run(Intent.ACCEPT, replace(NEG, presented_options=(extended,)))
    assert (d.action, d.options) == (Action.PRESENT_OPTIONS, _opts())


def test_r16_accept_binds_to_current_step_never_a_cheaper_one():
    state = replace(NEG, offer_step=1, presented_options=_opts(1))
    d = run(Intent.ACCEPT, state, installments=6)
    assert d.proposal_option.id == "inst:1:6"
    assert {o.step for o in d.options} == {1}
    older = replace(state, offer_step=2)  # shown earlier at step 1: still within the current step
    assert run(Intent.ACCEPT, older, installments=6).proposal_option.id == "inst:1:6"


def test_r20_first_due_in_range_and_out():
    ok = run(Intent.ACCEPT, installments=6, first_due_date="08/12/2026")
    assert ok.action == Action.PROPOSE and ok.first_due == date(2026, 12, 8)
    for raw in ("12/12/2026", "30/11/2026", "banana"):
        d = run(Intent.ACCEPT, installments=6, first_due_date=raw)
        assert d.action == Action.CLARIFY and "R20" in d.rule_ids
        assert "first_due_out_of_range" in d.facts
    today = run(Intent.ACCEPT, installments=6, first_due_date="01/12/2026")
    assert today.first_due == date(2026, 12, 1)
    blank = run(Intent.ACCEPT, installments=6, first_due_date=" ")
    assert blank.first_due == date(2026, 12, 4)


def test_r20_default_first_due_skips_weekend_and_holiday():
    friday = datetime(2026, 12, 18, 15, 0, tzinfo=UTC)
    d = run(Intent.ACCEPT, installments=6, now=friday)
    assert d.first_due == date(2026, 12, 23)
    eve = datetime(2026, 12, 22, 15, 0, tzinfo=UTC)
    assert run(Intent.ACCEPT, installments=6, now=eve).first_due == date(2026, 12, 28)


def test_r19_confirm_carries_the_summary_without_the_proposal_validity():
    d = run(Intent.ACCEPT, replace(AWAIT, last_debtor_message="sim"), confirmation_quote="sim")
    assert d.action == Action.CONFIRM
    assert "Válida até" not in d.facts["summary"] and "Total: R$" in d.facts["summary"]
    reply = template_reply(d, {"pix_code": "PIX-1"})
    assert "Válida até" not in reply and "PIX-1" in reply
    propose = run(Intent.ACCEPT, installments=6)
    assert "Válida até" in propose.facts["summary"]
    assert template_reply(propose, {}).count("Válida até") == 1  # só no resumo
    assert "vale até" not in template_reply(propose, {})
    assert "Total: R$" in template_reply(propose, {})


def test_r19_cash_confirmation_says_cash_not_down_payment():
    cash = OpenProposal("p0", _opts()[0], date(2026, 12, 4), 2, NOW + timedelta(hours=10))
    state = replace(AWAIT, open_proposal=cash, last_debtor_message="sim")
    d = run(Intent.ACCEPT, state, confirmation_quote="sim")
    assert d.action == Action.CONFIRM and d.facts["payment"] == "à vista"
    reply = template_reply(d, {"pix_code": "PIX-1"})
    assert f"Pagamento à vista de {_opts()[0].total}, com vencimento em 04/12/2026" in reply
    assert "Entrada" not in reply
    inst = run(Intent.ACCEPT, replace(AWAIT, last_debtor_message="sim"), confirmation_quote="sim")
    assert inst.facts["payment"] == "parcelado"
    assert "Entrada de R$ 190,00, com primeiro vencimento" in template_reply(inst, {})


def test_r19_confirm_requires_literal_quote():
    msg = "Sim, pode ser!  Fechado."
    state = replace(AWAIT, last_debtor_message=msg)
    for quote in ("pode ser", "  PODE   SER ", "Sim, pode ser!"):
        d = run(Intent.ACCEPT, state, confirmation_quote=quote)
        assert (d.action, d.trigger) == (Action.CONFIRM, Trigger.AGREEMENT_CONFIRMED)
        assert "R19" in d.rule_ids
        assert d.facts["down_payment"] == "R$ 190,00" and d.facts["first_due"] == "04/12/2026"
        assert "Primeiro vencimento: 04/12/2026" in d.facts["summary"]
    short = run(Intent.ACCEPT, replace(AWAIT, last_debtor_message="s"), confirmation_quote="s")
    assert short.action == Action.CLARIFY and short.trigger is None
    quoted = run(
        Intent.ACCEPT,
        replace(AWAIT, last_debtor_message="vou ver"),
        confirmation_quote="pode ser",
    )
    assert quoted.action == Action.CLARIFY and "R19" in quoted.rule_ids
    assert "sim" in quoted.explanation
    for missing in (None, "", " ! "):
        d = run(Intent.ACCEPT, state, confirmation_quote=missing)
        assert d.action == Action.CLARIFY


def test_accept_keeps_customized_down_payment():
    custom = _opts(monthly_amount=Money.of("300"), down_payment=Money.of("600"))
    shown = run(Intent.MONTHLY_AMOUNT, monthly_amount=Decimal("300"), down_payment=Decimal("600"))
    assert shown.options == custom[1:] and custom[1].down_payment == Money.of("600")
    state = replace(NEG, presented_options=shown.options)
    d = run(Intent.ACCEPT, state)  # one plan on the table: "sim" proposes it
    assert d.action == Action.PROPOSE and d.options == (custom[1],)
    assert "Entrada: R$ 600,00" in d.facts["summary"]
    state = replace(AWAIT, last_debtor_message="sim")
    prop = OpenProposal("p", custom[1], date(2026, 12, 4), 2, NOW + timedelta(hours=1))
    d = run(Intent.ACCEPT, replace(state, open_proposal=prop), confirmation_quote="sim")
    assert d.facts["down_payment"] == "R$ 600,00"


def test_r27_callback_transition_from_awaiting():
    d = run(Intent.CALLBACK, AWAIT, callback_date="10/12/2026")
    assert transition(AWAIT.phase, d.trigger) == Phase.CALLBACK_SCHEDULED


def test_clarify_lists_presented_options_no_trap():
    shown = run(Intent.PREFER_INSTALLMENTS)  # 6x, 12x and 24x
    state = replace(NEG, presented_options=shown.options)
    clarify = run(Intent.ACCEPT, state)
    assert clarify.action == Action.CLARIFY and clarify.options == shown.options
    assert all(f"option:{o.id}" in clarify.facts for o in shown.options)
    n = int(re.search(r"(\d+)x", clarify.facts[f"option:{shown.options[1].id}"])[1])
    d = run(Intent.ACCEPT, state, installments=n)
    assert d.action == Action.PROPOSE and d.options == (shown.options[1],)


def test_accept_installments_filter_among_several_presented():
    state = replace(NEG, presented_options=_opts())  # cash + 6x, 12x, 24x
    for n in (6, 12, 24):
        assert run(Intent.ACCEPT, state, installments=n).proposal_option.id == f"inst:0:{n}"
    assert run(Intent.ACCEPT, state, installments=7).action == Action.CLARIFY
    assert run(Intent.ACCEPT, state).action == Action.CLARIFY


def test_awaiting_accept_naming_other_presented_option_replaces_proposal():
    state = replace(AWAIT, presented_options=_opts(), last_debtor_message="sim")
    d = run(Intent.ACCEPT, state, installments=12, confirmation_quote="sim")
    assert (d.action, d.trigger) == (Action.PROPOSE, Trigger.PROPOSAL_PREPARED)
    assert d.proposal_option.id == "inst:0:12"
    assert transition(state.phase, d.trigger) == Phase.AWAITING_CONFIRMATION
    same = run(Intent.ACCEPT, state, installments=6, confirmation_quote="sim")
    assert same.action == Action.CONFIRM  # naming the open proposal's own option still confirms
    unknown = run(Intent.ACCEPT, state, installments=7, confirmation_quote="sim")
    assert unknown.action == Action.CLARIFY
    nobody = replace(state, open_proposal=None)
    assert run(Intent.ACCEPT, nobody, installments=12).action == Action.PROPOSE


def test_different_installment_count_does_not_confirm():
    state = replace(AWAIT, presented_options=_opts(), last_debtor_message="sim, 7x")
    d = run(Intent.ACCEPT, state, installments=7, confirmation_quote="sim")
    assert (d.action, d.trigger) == (Action.CLARIFY, None) and "R19" in d.rule_ids
    assert d.options == (PROPOSAL.option,) and "summary" in d.facts
    d = run(Intent.ACCEPT, state, installments=6, confirmation_quote="sim")
    assert d.action == Action.CONFIRM
    cash = replace(AWAIT, open_proposal=replace(PROPOSAL, option=_opts()[0]))
    d = run(Intent.ACCEPT, replace(cash, last_debtor_message="sim"), installments=7)
    assert d.action == Action.CLARIFY


def test_vulnerability_in_awaiting_keeps_open_proposal():
    d = run(Intent.VULNERABILITY, AWAIT, vulnerability="illness")
    assert d.trigger is None and d.mark_vulnerable and d.facts["offer_human"]
    assert d.options == (PROPOSAL.option,) and "summary" in d.facts and "R12" in d.rule_ids
    expired = run(Intent.VULNERABILITY, AWAIT, now=NOW + timedelta(days=5))
    assert expired.trigger == Trigger.PROPOSAL_REJECTED and expired.mark_vulnerable


def test_r19_quote_matches_on_word_boundaries():
    state = replace(AWAIT, last_debtor_message="assim não")
    assert run(Intent.ACCEPT, state, confirmation_quote="sim").action == Action.CLARIFY
    state = replace(AWAIT, last_debtor_message="assim não")
    assert run(Intent.ACCEPT, state, confirmation_quote="assim").action == Action.CONFIRM


def test_future_date_two_digit_year():
    today = NOW.date()
    assert normalize_future_date("15/01/27", today) == date(2027, 1, 15)
    assert normalize_future_date("15/01/2027", today) == date(2027, 1, 15)
    assert normalize_future_date("2027-01-15", today) == date(2027, 1, 15)
    assert normalize_future_date("31/02/27", today) is None
    d = run(Intent.CALLBACK, callback_date="05/12/26")
    assert d.action == Action.CALLBACK and d.rule_ids == ("R27",)
    assert d.facts["callback_date"] == "05/12/2026"


def test_a_date_without_a_year_is_the_next_time_that_day_comes():
    today = NOW.date()  # 01/12/2026
    assert normalize_future_date("10/12", today) == date(2026, 12, 10)
    assert normalize_future_date("dia 15/01", today) == date(2027, 1, 15)
    assert normalize_future_date("10 de dezembro", today) == date(2026, 12, 10)
    assert normalize_future_date("31/02", today) is None
    assert normalize_future_date("10", today) is None
    d = run(Intent.CALLBACK, callback_date="me chama dia 10/12")
    assert d.action == Action.CALLBACK and d.facts["callback_date"] == "10/12/2026"
    due = run(Intent.ACCEPT, installments=6, first_due_date="08/12")
    assert due.action == Action.PROPOSE


def test_a_day_alone_is_the_next_time_that_day_comes():
    today = NOW.date()  # 01/12/2026
    assert normalize_future_date("dia 30", today) == date(2026, 12, 30)
    assert normalize_future_date("30 deste mês", today) == date(2026, 12, 30)
    assert normalize_future_date("dia 1", date(2026, 12, 2)) == date(2027, 1, 1)  # passed
    assert normalize_future_date("dia 1", date(2026, 11, 2)) == date(2026, 12, 1)
    assert normalize_future_date("dia 31", date(2026, 11, 5)) is None  # no 31/11
    d = run(Intent.CALLBACK, callback_date="dia 30")
    assert d.action == Action.CALLBACK and d.facts["callback_date"] == "30/12/2026"


def test_r19_same_turn_proposal_not_confirmed():
    state = replace(
        AWAIT,
        last_debtor_message="sim",
        open_proposal=replace(PROPOSAL, created_turn=AWAIT.turn),
    )
    d = run(Intent.ACCEPT, state, confirmation_quote="sim")
    assert d.action == Action.CLARIFY and "R19" in d.rule_ids


def test_r19_without_open_proposal_clarifies():
    base = replace(AWAIT, last_debtor_message="sim")
    d = run(Intent.ACCEPT, replace(base, open_proposal=None), confirmation_quote="sim")
    assert d.action == Action.CLARIFY


def test_r19_expired_proposal_reoffers():
    state = replace(AWAIT, last_debtor_message="sim")
    for later in (PROPOSAL.expires_at, PROPOSAL.expires_at + timedelta(days=1)):
        d = run(Intent.ACCEPT, state, now=later, confirmation_quote="sim")
        assert (d.action, d.trigger) == (Action.PRESENT_OPTIONS, Trigger.PROPOSAL_REJECTED)
        assert "proposta vencida" in d.explanation and "R19" in d.rule_ids
        assert [o.id for o in d.options][0] == "cash:0"


def test_r27_callback_valid_and_invalid():
    d = run(Intent.CALLBACK, callback_date="10/12/2026")
    assert (d.action, d.trigger) == (Action.CALLBACK, Trigger.CALLBACK)
    assert d.facts["callback_date"] == "10/12/2026"
    assert run(Intent.CALLBACK, AWAIT, callback_date="2026-12-02").action == Action.CALLBACK
    assert d.explanation == "R27: retorno agendado a pedido do devedor"
    far = (NOW + timedelta(days=P.max_callback_days)).strftime("%d/%m/%Y")
    assert run(Intent.CALLBACK, callback_date=far).action == Action.CALLBACK
    too_far = (NOW + timedelta(days=P.max_callback_days + 1)).strftime("%d/%m/%Y")
    for raw in (None, "", "amanhã", "30/11/2026", "01/12/2026", too_far):
        d = run(Intent.CALLBACK, callback_date=raw)
        assert d.action == Action.CLARIFY and d.trigger is None


def test_other_phases_are_not_decided_here():
    with pytest.raises(ValueError, match="phase"):
        run(Intent.ACCEPT, replace(NEG, phase=Phase.CLOSED))


def test_r24_signals_have_no_discount_field():
    assert not any("discount" in f for f in Signals.model_fields)
    with pytest.raises(InvalidTransition):
        transition(Phase.NEGOTIATION, Trigger.AGREEMENT_CONFIRMED)


def test_every_negotiation_decision_has_rules_explanation_and_clean_inputs():
    for phase_state in (NEG, AWAIT):
        for intent in Intent:
            if intent in (Intent.PROVIDE_IDENTITY, Intent.THIRD_PARTY):
                continue
            d = run(intent, phase_state, monthly_amount=Decimal("200"), callback_date="10/12/2026")
            assert d.rule_ids and d.explanation.startswith(d.rule_ids[0] + ":")
            assert set(d.inputs) == {
                "phase",
                "identity_known",
                "intent",
                "turn",
                "verification_attempts",
                "offer_step",
                "vulnerable",
                "open_proposal_id",
            }


NONTERMINAL = [
    i
    for i in Intent
    if i not in (Intent.OPT_OUT, Intent.HUMAN, Intent.DISPUTE, Intent.ALREADY_PAID, Intent.CALLBACK)
]
STEP = st.tuples(
    st.builds(
        Signals,
        intent=st.sampled_from(NONTERMINAL * 6 + list(Intent)),
        monthly_amount=st.none() | st.decimals(0, 3000, places=2),
        down_payment=st.none() | st.decimals(0, 3000, places=2),
        installments=st.none() | st.integers(-1, 40),
        first_due_date=st.none() | st.sampled_from(["04/12/2026", "30/12/2026", "x"]),
        callback_date=st.none() | st.sampled_from(["10/12/2026", "x"]),
        confirmation_quote=st.none() | st.sampled_from(["sim", "pode ser", "s", "assim", "Sim!"]),
    ),
    st.sampled_from(["sim, pode ser", "assim não", "vou ver", "sim", "Pode ser!", ""]),
    st.integers(0, 30),
)


def _norm(text: str) -> str:
    return " ".join(text.casefold().split()).strip(" .,!?;:")


def _totals(step: int) -> set[str]:
    options, _ = build_options([QUOTE], step, P, extended=True)
    return {str(o.total) for o in options}


@settings(max_examples=300, deadline=None)
@given(st.lists(STEP, min_size=1, max_size=14), st.booleans())
def test_no_decision_offers_above_current_step(sequence, vulnerable):
    state = replace(NEG, vulnerable=vulnerable)
    now = NOW
    for signals, message, hours in sequence:
        now += timedelta(hours=hours)
        state = replace(state, last_debtor_message=message)
        d = decide(state, signals, P, now)
        assert d.new_offer_step in (None, state.offer_step + 1)
        step = state.offer_step if d.new_offer_step is None else d.new_offer_step
        cap = band_for(QUOTE.days_late, P).cash_steps[step]
        extended = state.vulnerable or d.mark_vulnerable
        for o in d.options:
            assert o.step <= step and o.discount <= cap
            assert validate(o, [QUOTE], P, extended) == []
        allowed = set().union(*(_totals(k) for k in range(step + 1)))
        # structural: only offered totals count; amounts the debtor supplied are not offers
        offered = {str(o.total) for o in d.options}
        offered |= {
            v.split("Total: ", 1)[1].splitlines()[0]
            for k, v in d.facts.items()
            if k == "summary" and "Total: " in v
        }
        assert offered <= allowed, (offered - allowed, step, d.action)
        p = state.open_proposal
        if d.action == Action.PROPOSE:
            assert d.options[0] in state.presented_options and d.first_due
        if d.action == Action.CONFIRM:
            quote = _norm(signals.confirmation_quote or "")
            assert p is not None and p.created_turn < state.turn and now < p.expires_at
            assert len(quote) >= 3 and quote in _norm(message)
        if d.trigger is not None:
            phase = transition(state.phase, d.trigger)
            if phase not in (Phase.NEGOTIATION, Phase.AWAITING_CONFIRMATION):
                break
            state = replace(state, phase=phase)
        if d.action == Action.PROPOSE:
            assert d.first_due
            p = OpenProposal("p", d.options[0], d.first_due, state.turn, now + timedelta(hours=48))
        elif d.trigger == Trigger.PROPOSAL_REJECTED:
            p = None
        shown = d.options if d.action in (Action.PRESENT_OPTIONS, Action.FLOOR_REACHED) else None
        state = replace(
            state,
            turn=state.turn + 1,
            offer_step=step,
            offer_step_turn=state.turn if d.new_offer_step is not None else state.offer_step_turn,
            vulnerable=extended,
            open_proposal=p,
            presented_options=state.presented_options if shown is None else shown,
        )


BIG = DebtQuote("d1", Money.of("3000"), Money.of("4000"), 400)


def _everything(d: Decision) -> str:
    return " ".join([*d.facts.values(), *d.inputs.values(), d.explanation])


@pytest.mark.parametrize("state", [NEG, AWAIT])
def test_r8_third_party_after_verification_closes_without_facts(state):
    d = run(Intent.THIRD_PARTY, state)
    assert (d.action, d.trigger) == (Action.CLOSE_THIRD_PARTY, Trigger.THIRD_PARTY)
    assert "R8" in d.rule_ids and d.facts == {} and d.options == ()
    text = _everything(d)
    for secret in ("Banco Exemplo", "00.000.000", "R$", "2.000", "1.500", "1.800"):
        assert secret not in text
    assert transition(state.phase, d.trigger) == Phase.CLOSED


def test_r12_vulnerability_signal_overrides_intent_label():
    state = replace(NEG, quotes=(BIG,), presented_options=())
    d = run(Intent.PRICE_OBJECTION, state, vulnerability="unemployment")
    assert d.action == Action.PRESENT_OPTIONS and d.new_offer_step is None
    assert d.mark_vulnerable and d.facts["offer_human"] and "R12" in d.rule_ids
    assert d.options[-1].id == f"inst:0:{P.extended_max_installments}"
    d = run(Intent.ACCEPT, state, vulnerability="illness", installments=6)
    assert d.action == Action.PRESENT_OPTIONS and d.mark_vulnerable
    small = run(Intent.VULNERABILITY, vulnerability="illness")  # 36x would break the minimum
    assert all(len(o.installments) <= P.max_installments for o in small.options)
    already = run(Intent.PRICE_OBJECTION, replace(state, vulnerable=True), vulnerability="other")
    assert already.new_offer_step == 1 and not already.mark_vulnerable
    cb = run(Intent.CALLBACK, state, vulnerability="other", callback_date="10/12/2026")
    assert cb.action == Action.CALLBACK and not cb.mark_vulnerable


def test_r12_vulnerability_during_identification_only_marks():
    ident = replace(NEG, phase=Phase.IDENTIFICATION)
    for intent in (Intent.OTHER, Intent.VULNERABILITY):
        d = run(intent, ident, vulnerability="illness")
        assert d.action == Action.ASK_IDENTITY and d.mark_vulnerable
        assert "R$" not in _everything(d) and d.options == ()
    assert not run(Intent.OTHER, ident).mark_vulnerable


def test_typed_outputs():
    d = run(Intent.ACCEPT, installments=6)
    assert d.expires_at == NOW + timedelta(hours=P.proposal_ttl_hours)
    assert d.expires_at.tzinfo is not None and not d.present
    assert d.proposal_option == _opts()[1]
    cb = run(Intent.CALLBACK, callback_date="10/12/2026")
    assert cb.callback_on == date(2026, 12, 10) and cb.expires_at is None
    assert run(Intent.REJECT).present and run(Intent.PREFER_CASH).present
    assert run(Intent.REJECT, replace(NEG, offer_step=3)).present  # FLOOR_REACHED
    ident = replace(NEG, phase=Phase.IDENTIFICATION)
    assert run(Intent.PROVIDE_IDENTITY, ident, birth_date="12/03/1985", cpf_prefix="123").present
    for d in (run(Intent.ASK_INFO), run(Intent.ACCEPT), run(Intent.CALLBACK), cb):
        assert not d.present


def test_every_clarify_carries_a_reason():
    reasons = {
        "ambiguous_option": run(Intent.ACCEPT),
        "first_due_out_of_range": run(Intent.ACCEPT, installments=6, first_due_date="x"),
        "callback_date_invalid": run(Intent.CALLBACK, callback_date="x"),
        "no_explicit_yes": run(Intent.ACCEPT, AWAIT, confirmation_quote="x"),
        "installments_differ": run(
            Intent.ACCEPT, replace(AWAIT, presented_options=_opts()), installments=7
        ),
    }
    for reason, d in reasons.items():
        assert d.action == Action.CLARIFY and d.facts["reason"] == reason


def test_naive_now_is_rejected():
    with pytest.raises(ValueError, match="timezone"):
        run(Intent.ACCEPT, now=datetime(2026, 12, 1, 12, 0))


@pytest.mark.parametrize("state", [NEG, AWAIT])
def test_r11_info_carries_creditor_and_debt_facts(state):
    d = run(Intent.ASK_INFO, state)
    assert d.facts["creditor"] == "Banco Exemplo S.A."
    assert d.facts["creditor_cnpj"] == "00.000.000/0001-91"
    assert all(f"debt:{q.debt_id}" in d.facts for q in state.quotes)


def test_prefer_installments_with_matching_count_presents_only_that_option():
    d = run(Intent.PREFER_INSTALLMENTS, installments=12)
    assert d.action == Action.PRESENT_OPTIONS and "R15" in d.rule_ids
    assert [o.id for o in d.options] == ["inst:0:12"]
    d = run(Intent.PREFER_INSTALLMENTS, installments=30)  # no match: today's behaviour
    assert d.facts["missing"] == "installments_out_of_range" and d.options


def test_accept_after_single_installment_option_proposes_it():
    shown = run(Intent.PREFER_INSTALLMENTS, installments=24)
    state = replace(NEG, presented_options=shown.options)
    d = run(Intent.ACCEPT, state)
    assert (d.action, d.trigger) == (Action.PROPOSE, Trigger.PROPOSAL_PREPARED)
    assert "R18" in d.rule_ids and d.proposal_option.id == "inst:0:24"


def test_accept_with_two_presented_options_asks_which():
    d = run(Intent.ACCEPT, replace(NEG, presented_options=_opts()[:2]))
    assert d.action == Action.CLARIFY and "R16" in d.rule_ids
    assert d.facts["reason"] == "ambiguous_option"


def test_info_for_other_intent_has_its_own_explanation():
    d = run(Intent.OTHER)
    assert d.explanation == "R11: mensagem sem pedido reconhecido; repete as opções"
    assert "pedido de informação" in run(Intent.ASK_INFO).explanation


def test_prefer_cash_then_accept_proposes_cash():
    shown = run(Intent.PREFER_CASH)
    d = run(Intent.ACCEPT, replace(NEG, presented_options=shown.options))
    assert (d.action, d.trigger) == (Action.PROPOSE, Trigger.PROPOSAL_PREPARED)
    assert d.proposal_option.id == "cash:0"


def test_accept_option_number_picks_that_option():
    for n in (1, 2):
        d = run(Intent.ACCEPT, option_number=n)
        assert d.action == Action.PROPOSE
        assert d.proposal_option == NEG.presented_options[n - 1]
    d = run(Intent.ACCEPT, option_number=2, installments=6)
    assert d.action == Action.PROPOSE and d.proposal_option.id == "inst:0:6"


def test_accept_option_number_out_of_range_clarifies():
    for n in (0, 3, -1):
        d = run(Intent.ACCEPT, option_number=n)
        assert d.action == Action.CLARIFY and "R16" in d.rule_ids


def test_option_number_conflicting_installments_clarifies():
    d = run(Intent.ACCEPT, option_number=1, installments=6)
    assert d.action == Action.CLARIFY and "R16" in d.rule_ids


def test_option_number_in_awaiting_never_confirms_another_proposal():
    state = replace(AWAIT, presented_options=(PROPOSAL.option,), last_debtor_message="sim")
    d = run(Intent.ACCEPT, state, option_number=2, confirmation_quote="sim")
    assert d.action == Action.CLARIFY and "R19" in d.rule_ids and d.trigger is None
    assert d.options == (PROPOSAL.option,)
    ok = run(Intent.ACCEPT, state, option_number=1, confirmation_quote="sim")
    assert ok.action == Action.CONFIRM
    other = replace(state, presented_options=_opts())
    d = run(Intent.ACCEPT, other, option_number=1, confirmation_quote="sim")
    assert d.action == Action.CLARIFY and "R19" in d.rule_ids


@pytest.mark.parametrize("state", [NEG, AWAIT])
def test_r5_no_open_debt_left_hands_off(state):
    # another conversation closed an agreement on the same debt
    gone = replace(state, quotes=(), last_debtor_message="sim")
    d = run(Intent.ACCEPT, gone, confirmation_quote="sim")
    assert (d.action, d.rule_ids, d.trigger) == (Action.HANDOFF, ("R5",), Trigger.HUMAN_REQUESTED)
    assert "dívida não está mais em aberto" in d.explanation


def test_r16_options_from_yesterday_are_recalculated_not_clarified():
    today = replace(QUOTE, balance=Money.of("2010"), days_late=401)  # interest accrued overnight
    state = replace(NEG, quotes=(today,))  # presented options still priced on yesterday's balance
    d = run(Intent.ACCEPT, state, installments=6)
    fresh = tuple(build_options([today], 0, P)[0])
    assert (d.action, d.rule_ids, d.options) == (Action.PRESENT_OPTIONS, ("R16",), fresh)
    assert (
        "condições recalculadas; apresenta as opções válidas agora" in d.explanation and d.present
    )
    assert d.facts["option:inst:0:6"] != option_facts(NEG.presented_options)["option:inst:0:6"]


def test_r15_asking_to_split_shows_only_installment_plans():
    d = run(Intent.PREFER_INSTALLMENTS)  # "prefiro parcelar"
    assert [len(o.installments) for o in d.options] == list(P.default_installment_counts)
    assert all(o.kind == "installments" for o in d.options)
    d = run(Intent.PREFER_INSTALLMENTS, down_payment=Decimal("680"))  # "680 e parcelo o resto"
    assert d.options and all(
        o.kind == "installments" and o.down_payment == Money.of("680") for o in d.options
    )
    assert d.facts["debtor_down_payment"] == "R$ 680,00"


def test_r15_monthly_amount_keeps_the_down_payment_on_the_table():
    # "tenho 700, parcelo o resto?" then "pode ser 200 por mês": the R$ 700 still holds
    shown = run(Intent.PREFER_INSTALLMENTS, down_payment=Decimal("700"))
    state = replace(NEG, presented_options=shown.options)
    d = run(Intent.MONTHLY_AMOUNT, state, monthly_amount=Decimal("200"))
    assert d.options and all(o.down_payment == Money.of("700") for o in d.options)
    assert max(d.options[0].installments) <= Money.of("200")
    d = run(
        Intent.MONTHLY_AMOUNT, state, monthly_amount=Decimal("200"), down_payment=Decimal("900")
    )
    assert all(o.down_payment == Money.of("900") for o in d.options)  # a new entrada wins


# R28: a counteroffer that fits the policy is offered at once; one that does not is saved for a
# person to answer, and the conversation goes to a human (the debtor never sets the price, R24).
def test_r28_counteroffer_that_fits_is_offered_now():
    d = run(Intent.COUNTEROFFER, down_payment=Decimal("300"), installments=6)
    assert d.action == Action.PRESENT_OPTIONS and d.trigger is None
    assert [len(o.installments) for o in d.options] == [6]


@pytest.mark.parametrize(
    ("fields", "saved"),
    [
        ({"installments": 60}, {"counteroffer_installments": "60"}),
    ],
)
def test_r28_counteroffer_outside_the_policy_is_saved_for_a_person(fields, saved):
    for state in (NEG, AWAIT):
        d = run(Intent.COUNTEROFFER, state, reason="paga 700 à vista hoje", **fields)
        # saved for the team; the conversation stays open with the assistant
        assert (d.action, d.rule_ids, d.trigger) == (Action.COUNTEROFFER, ("R28",), None)
        assert saved.items() <= d.facts.items()
        assert d.facts["counteroffer"] == "paga 700 à vista hoje"
        assert not d.options and d.proposal_option is None  # nothing priced from the debtor


def test_r28_a_total_below_the_price_is_first_offered_as_the_down_payment():
    # "tenho apenas 500": not a deal for R$ 500, but R$ 500 of entrada and the rest in parts
    d = run(Intent.COUNTEROFFER, counteroffer_total=Decimal("500"), reason="tenho apenas 500")
    assert d.action == Action.PRESENT_OPTIONS and d.trigger is None
    assert d.options and all(o.down_payment == Money.of("500") for o in d.options)
    assert d.facts["counteroffer_total"] == "R$ 500,00"
    # the debtor insists on R$ 500 in total after seeing that: saved for a person
    state = replace(NEG, presented_options=d.options)
    d = run(Intent.COUNTEROFFER, state, counteroffer_total=Decimal("500"), reason="só 500")
    assert (d.action, d.trigger) == (Action.COUNTEROFFER, None)
    assert d.facts["counteroffer_total"] == "R$ 500,00"


def test_r28_a_total_at_or_above_the_cash_price_is_the_cash_option():
    cash = _opts()[0].total
    d = run(Intent.COUNTEROFFER, counteroffer_total=Decimal(cash.cents) / 100 + 10)
    assert d.action == Action.PRESENT_OPTIONS and [o.kind for o in d.options] == ["cash"]


def test_r28_a_monthly_amount_below_the_minimum_first_gets_the_closest_plan():
    d = run(Intent.COUNTEROFFER, monthly_amount=Decimal("10"), reason="só 10 por mês")
    assert d.action == Action.PRESENT_OPTIONS and d.facts["missing"] == "monthly_amount_too_low"
    assert [o.kind for o in d.options] == ["installments"]  # the closest plan, to talk about
    state = replace(NEG, presented_options=d.options)  # insists after seeing it: saved
    d = run(Intent.COUNTEROFFER, state, monthly_amount=Decimal("10"), reason="só 10 por mês")
    assert d.action == Action.COUNTEROFFER
    assert d.facts["counteroffer_monthly_amount"] == "R$ 10,00"


def test_r28_a_total_with_monthly_terms_is_the_down_payment():
    # "posso pagar 500 e parcelar o resto em parcela de 50": 500 is the entrada, not the price
    d = run(
        Intent.COUNTEROFFER, counteroffer_total=Decimal("500"), monthly_amount=Decimal("50"),
        reason="500 e parcelas de 50",
    )  # fmt: skip
    assert d.action == Action.PRESENT_OPTIONS
    assert d.options and all(o.down_payment == Money.of("500") for o in d.options)


def test_option_facts_carry_each_options_discount():
    # the assistant argues with the real discount ("com 20% de desconto"), never a computed one
    options = tuple(build_options([QUOTE], 0, P)[0])[:2]
    facts = option_facts(options)
    for o in options:
        assert re.fullmatch(r"\d+(,\d+)?%", facts[f"desconto:{o.id}"])


HANDED_OFF = replace(NEG, phase=Phase.HUMAN_HANDOFF, last_debtor_message="quero pagar sim")


def test_r29_debtor_resumes_negotiating_in_their_own_words():
    d = run(Intent.RESUME, HANDED_OFF, confirmation_quote="quero pagar")
    assert (d.action, d.rule_ids, d.trigger) == (Action.RESUME, ("R29",), Trigger.DEBTOR_RESUMED)
    assert d.explanation.startswith("R29:")


def test_r29_resume_needs_the_debtors_own_words():
    d = run(Intent.RESUME, HANDED_OFF, confirmation_quote="pode retomar")  # not in the message
    assert (d.action, d.trigger, d.facts["reason"]) == (Action.CLARIFY, None, "resume_unclear")


def test_r29_resume_in_an_open_negotiation_only_informs():
    assert run(Intent.RESUME, confirmation_quote="quero pagar").action == Action.INFO
