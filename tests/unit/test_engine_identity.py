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
    presented_option_ids=(),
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
    [("13/03/1985", "123"), ("12/03/1985", "999"), ("banana", "123"), ("12/03/1985", "1")],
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


def test_negotiation_is_not_implemented_yet():
    with pytest.raises(NotImplementedError):
        run(Intent.ACCEPT, replace(STATE, phase=Phase.NEGOTIATION))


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
