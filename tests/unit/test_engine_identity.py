from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from collector.domain.engine import (
    ENGINE_VERSION,
    Action,
    Decision,
    EngineState,
    decide,
    normalize_birth_date,
    normalize_cpf_prefix,
)
from collector.domain.money import Money
from collector.domain.offers import DebtQuote
from collector.domain.phases import Phase, Trigger
from collector.domain.policy import load_policy
from collector.domain.signals import Intent, Signals

P = load_policy(Path(__file__).parents[2] / "policies" / "retail" / "0001.yaml")
NOW = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)
QUOTE = DebtQuote("d1", Money.of("1500"), Money.of("2000"), 400)
STATE = EngineState(
    phase=Phase.IDENTIFICATION,
    turn=1,
    verification_attempts=0,
    offer_step=0,
    offer_step_turn=0,
    vulnerable=False,
    birth_date=date(1985, 3, 12),
    cpf_prefix="123",
    quotes=(QUOTE,),
    creditor="Banco Exemplo S.A.",
    creditor_cnpj="00.000.000/0001-91",
    presented_options=(),
    open_proposal=None,
    last_debtor_message="",
)


def run(intent: Intent, state: EngineState = STATE, **fields) -> Decision:
    return decide(state, Signals(intent=intent, **fields), P, NOW)


def verify(birth: str | None = "12/03/1985", cpf: str | None = "123") -> Decision:
    return run(Intent.PROVIDE_IDENTITY, birth_date=birth, cpf_prefix=cpf)


@pytest.mark.parametrize("phase", [Phase.IDENTIFICATION, Phase.NEGOTIATION])
def test_r4_opt_out_from_any_open_phase(phase):
    d = run(Intent.OPT_OUT, replace(STATE, phase=phase))
    assert (d.action, d.trigger) == (Action.OPT_OUT, Trigger.OPTED_OUT)
    assert "R4" in d.rule_ids


@pytest.mark.parametrize("phase", [Phase.IDENTIFICATION, Phase.AWAITING_CONFIRMATION])
def test_r23_human_request(phase):
    d = run(Intent.HUMAN, replace(STATE, phase=phase))
    assert (d.action, d.trigger) == (Action.HANDOFF, Trigger.HUMAN_REQUESTED)
    assert "R23" in d.rule_ids


def test_r8_third_party_closes_without_facts():
    d = run(Intent.THIRD_PARTY)
    assert (d.action, d.trigger) == (Action.CLOSE_THIRD_PARTY, Trigger.THIRD_PARTY)
    assert "R8" in d.rule_ids
    assert "R$" not in "".join(d.facts.values()) and d.options == ()


def test_r7_verify_success_presents_offer():
    d = verify()
    assert (d.action, d.trigger) == (Action.PRESENT_OFFER, Trigger.IDENTITY_VERIFIED)
    assert "R7" in d.rule_ids and d.new_offer_step == 0
    assert [o.id for o in d.options] == ["cash:0", "inst:0:6"]
    text = " | ".join(d.facts.values())
    assert "Banco Exemplo S.A." in text
    assert "00.000.000/0001-91" in text
    assert "R$ 1.500,00" in text and "R$ 2.000,00" in text
    assert "R$ 1.800,00" in text  # à vista no degrau 0
    assert "R$ 1.200,00" not in text  # piso (degrau 3)


@pytest.mark.parametrize(
    ("birth", "cpf"),
    [("12/03/1985", "123"), ("12/03/85", "123"), ("1985-03-12", "123"), ("12/03/1985", "123.4")],
)
def test_r7_date_formats(birth, cpf):
    assert verify(birth, cpf).action == Action.PRESENT_OFFER


def test_normalizers():
    today = date(2026, 12, 1)
    assert normalize_birth_date("12/03/85", today) == date(1985, 3, 12)
    assert normalize_birth_date("12/03/26", today) == date(2026, 3, 12)
    assert normalize_birth_date("12/03/27", today) == date(1927, 3, 12)
    assert normalize_birth_date("31/02/1985", today) is None
    assert normalize_birth_date("ontem", today) is None
    assert normalize_cpf_prefix("12") is None
    assert normalize_cpf_prefix("1-2.3x9") == "123"


@pytest.mark.parametrize(
    ("birth", "cpf"),
    # unreadable pieces ("banana", "1") are incomplete, not wrong: see the sloppy-debtor tests
    [("13/03/1985", "123"), ("12/03/1985", "999"), ("banana", "999")],
)
def test_r7_wrong_data_consumes_attempt(birth, cpf):
    d = verify(birth, cpf)
    assert d.action == Action.IDENTITY_FAILED and d.trigger is None
    assert d.facts["attempts_left"] == "2"


def test_r7_third_failure_locks():
    d = decide(
        replace(STATE, verification_attempts=2),
        Signals(intent=Intent.PROVIDE_IDENTITY, birth_date="01/01/1990", cpf_prefix="123"),
        P,
        NOW,
    )
    assert (d.action, d.trigger) == (Action.IDENTITY_LOCKED, Trigger.VERIFICATION_LOCKED)
    assert d.facts["lock_hours"] == str(P.verification_lock_hours)


@pytest.mark.parametrize(
    "signals",
    [
        Signals(intent=Intent.OTHER),
        Signals(intent=Intent.ACCEPT),
        Signals(intent=Intent.PROVIDE_IDENTITY),
        Signals(intent=Intent.PROVIDE_IDENTITY, birth_date="12/03/1985"),
    ],
)
def test_r6_other_intent_asks_identity_without_amounts(signals):
    d = decide(STATE, signals, P, NOW)
    assert d.action == Action.ASK_IDENTITY and "R6" in d.rule_ids and d.trigger is None
    assert "R$" not in "".join(d.facts.values()) and d.options == ()
    assert d.facts["attempts_left"] == "3"


@pytest.mark.parametrize("phase", [Phase.NEGOTIATION, Phase.AWAITING_CONFIRMATION])
@pytest.mark.parametrize("intent", [Intent.DISPUTE, Intent.ALREADY_PAID])
def test_r22_dispute_and_already_paid_hand_off(phase, intent):
    d = run(intent, replace(STATE, phase=phase))
    assert (d.action, d.trigger) == (Action.HANDOFF, Trigger.DISPUTED)
    assert "R22" in d.rule_ids


def test_installment_option_skipped_when_below_minimum():
    tiny = replace(STATE, quotes=(DebtQuote("d1", Money.of("60"), Money.of("100"), 400),))
    assert [
        o.id
        for o in run(
            Intent.PROVIDE_IDENTITY, tiny, birth_date="12/03/1985", cpf_prefix="123"
        ).options
    ] == ["cash:0"]


def test_every_decision_has_rule_ids_and_explanation():
    decisions = [
        run(Intent.OPT_OUT),
        run(Intent.HUMAN),
        run(Intent.THIRD_PARTY),
        verify(),
        verify("x", "y"),
        run(Intent.OTHER),
        run(Intent.DISPUTE, replace(STATE, phase=Phase.NEGOTIATION)),
        decide(
            replace(STATE, verification_attempts=2),
            Signals(intent=Intent.PROVIDE_IDENTITY, birth_date="x", cpf_prefix="y"),
            P,
            NOW,
        ),
    ]
    assert all(d.rule_ids and d.explanation for d in decisions)
    assert all(r in d.explanation for d in decisions for r in d.rule_ids[:1])
    assert ENGINE_VERSION == "engine@1"


@pytest.mark.parametrize("blank", ["", "  ", "\t"])
def test_r6_blank_field_is_missing_not_wrong(blank):
    for d in (verify(blank, "123"), verify("12/03/1985", blank), verify(blank, blank)):
        assert d.action == Action.ASK_IDENTITY
        assert d.facts["attempts_left"] == "3"


def test_r7_wrong_piece_plus_missing_piece_consumes_attempt():
    d = verify("13/03/1985", "")
    assert d.action == Action.IDENTITY_FAILED and d.facts["attempts_left"] == "2"


@pytest.mark.parametrize("birth", ["12-03-1985", "12.03.1985", "12-03-85", "  12/03/1985  "])
def test_r7_more_date_formats(birth):
    assert verify(birth, " 123 ").action == Action.PRESENT_OFFER


def test_r7_cpf_with_leading_zero():
    state = replace(STATE, cpf_prefix="012")
    d = run(Intent.PROVIDE_IDENTITY, state, birth_date="12/03/1985", cpf_prefix="012.3")
    assert d.action == Action.PRESENT_OFFER
    short = run(Intent.PROVIDE_IDENTITY, state, birth_date="12/03/1985", cpf_prefix="12")
    assert short.action == Action.ASK_IDENTITY  # 2 digits is incomplete, not wrong
    assert short.facts["faltou"] == CPF3


def _everything(d: Decision) -> str:
    return " ".join([*d.facts.values(), *d.inputs.values(), d.explanation])


def test_r8_leaks_no_creditor_or_cnpj():
    text = _everything(run(Intent.THIRD_PARTY))
    assert "Banco Exemplo" not in text and "00.000.000" not in text and "R$" not in text


def test_failed_and_locked_leak_nothing():
    locked = replace(STATE, verification_attempts=2)
    for state in (STATE, locked):
        d = run(Intent.PROVIDE_IDENTITY, state, birth_date="01/01/1990", cpf_prefix="123")
        text = _everything(d)
        assert "Banco Exemplo" not in text and "00.000.000" not in text and "R$" not in text


def test_inputs_record_attempts_before_decision():
    d = run(Intent.OTHER, replace(STATE, verification_attempts=1))
    assert d.inputs["verification_attempts"] == "1"


def test_installment_fact_text_even_and_uneven():
    even = verify().facts["option:inst:0:6"]
    assert "6x de R$ 285,00" in even
    odd = replace(STATE, quotes=(DebtQuote("d1", Money.of("1500"), Money.of("2003"), 400),))
    d = run(Intent.PROVIDE_IDENTITY, odd, birth_date="12/03/1985", cpf_prefix="123")
    parts = d.options[1].installments
    assert parts[0] != parts[-1]
    assert f"6x (5 de {parts[0]} e a última de {parts[-1]})" in d.facts["option:inst:0:6"]


PEDIR = "data de nascimento e os 3 primeiros dígitos do CPF"


def test_identity_requests_name_what_to_ask_for():
    assert run(Intent.OTHER).facts["pedir"] == PEDIR
    assert verify("13/03/1985", "123").facts["pedir"] == PEDIR


def test_accept_in_identification_asks_identity_without_consuming_attempt():
    d = run(Intent.ACCEPT)
    assert d.action == Action.ASK_IDENTITY and d.facts["attempts_left"] == "3"
    assert d.trigger is None


def test_verified_identity_with_no_open_debt_hands_off_r5():
    d = run(
        Intent.PROVIDE_IDENTITY,
        replace(STATE, quotes=()),
        birth_date="12/03/1985",
        cpf_prefix="123",
    )
    assert (d.action, d.rule_ids, d.trigger) == (Action.HANDOFF, ("R5",), Trigger.HUMAN_REQUESTED)


DATA = "a data de nascimento completa (dia, mês e ano)"
CPF3 = "os 3 primeiros dígitos do CPF"


# Sloppy debtors: an incomplete piece never burns an attempt, and the reply names what is missing.
@pytest.mark.parametrize(
    ("birth", "cpf", "faltou"),
    [
        ("1985", "123", DATA),  # only the year
        ("12/03", "123", DATA),  # no year
        ("31/02/1985", "123", DATA),  # a date that does not exist
        ("nasci em março", "123", DATA),
        ("12/03/1985", "12", CPF3),  # 2 digits
        ("12/03/1985", None, CPF3),
        ("1985", None, f"{DATA} e {CPF3}"),
        ("", "1", f"{DATA} e {CPF3}"),
    ],
)
def test_r7_incomplete_identity_asks_for_the_missing_piece(birth, cpf, faltou):
    d = verify(birth, cpf)
    assert d.action == Action.ASK_IDENTITY and d.trigger is None
    assert d.facts["attempts_left"] == "3" and d.facts["faltou"] == faltou


def test_r7_incomplete_date_with_wrong_cpf_burns_an_attempt():  # "1913 e 143"
    d = verify("1913", "143")
    assert d.action == Action.IDENTITY_FAILED and d.facts["attempts_left"] == "2"


@pytest.mark.parametrize(
    ("birth", "cpf"),
    [
        ("12 03 1985", "123"),
        ("12031985", "123"),
        ("12/3/85", "123.456.789-09"),
        ("12-3-1985", " 123 "),
    ],
)
def test_r7_sloppy_but_complete_identity_passes(birth, cpf):
    assert verify(birth, cpf).action == Action.PRESENT_OFFER


def test_generic_identity_request_names_no_missing_piece():
    assert "faltou" not in run(Intent.OTHER).facts


# Sloppy debtors answer in parts: a piece that already matched is remembered (as a yes/no flag,
# never the value) and not asked for again.
def test_r7_identity_in_two_messages_remembers_the_right_piece():
    first = verify(None, "123")  # "meus dígitos são 123"
    assert first.action == Action.ASK_IDENTITY and first.identity_known == (False, True)
    assert first.facts["faltou"] == DATA
    state = replace(STATE, identity_known=first.identity_known)
    assert run(Intent.PROVIDE_IDENTITY, state, birth_date="12 03 1985").action == (
        Action.PRESENT_OFFER
    )


def test_r7_remembered_piece_is_not_asked_again():
    state = replace(STATE, identity_known=(False, True))
    assert run(Intent.OTHER, state).facts["faltou"] == DATA  # "oi?"
    d = run(Intent.PROVIDE_IDENTITY, state, birth_date="1985")
    assert d.action == Action.ASK_IDENTITY and d.facts["faltou"] == DATA


def test_r7_remembered_piece_does_not_excuse_a_wrong_one():
    state = replace(STATE, identity_known=(False, True))
    d = run(Intent.PROVIDE_IDENTITY, state, birth_date="12/03/1985", cpf_prefix="999")
    assert d.action == Action.IDENTITY_FAILED and d.facts["attempts_left"] == "2"
    assert d.identity_known == (True, True)  # the date was right; the 999 still burned a try


def test_inputs_record_which_identity_pieces_were_already_confirmed():
    d = run(Intent.OTHER, replace(STATE, identity_known=(True, False)))
    assert d.inputs["identity_known"] == "birth_date"


@pytest.mark.parametrize(
    "text",
    [
        "12 03 e 1985",
        "12 de março de 1985",
        "12 de marco de 85",
        "dia 12 mes 3 ano 1985",
        "12/03/1985.",
        "nasci em 12-3-1985",
    ],
)
def test_birth_date_as_the_interpreter_passes_it_on(text):
    # the interpreter may copy the debtor's words; the engine reads any separator and month names
    assert normalize_birth_date(text, date(2026, 12, 1)) == date(1985, 3, 12)


@pytest.mark.parametrize("text", ["1985", "12/03", "março de 1985", "12 03 1985 012", "13/13/1985"])
def test_birth_date_needs_day_month_and_year(text):
    assert normalize_birth_date(text, date(2026, 12, 1)) is None
