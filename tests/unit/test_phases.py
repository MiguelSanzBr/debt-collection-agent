import pytest

from collector.domain.phases import (
    TERMINAL,
    TOOLS_BY_PHASE,
    TRANSITIONS,
    InvalidTransition,
    Phase,
    Trigger,
    transition,
)


def test_happy_path_transitions():
    p = Phase.OPENING
    for trigger, expected in [
        (Trigger.OPENED, Phase.IDENTIFICATION),
        (Trigger.IDENTITY_VERIFIED, Phase.NEGOTIATION),
        (Trigger.PROPOSAL_PREPARED, Phase.AWAITING_CONFIRMATION),
        (Trigger.AGREEMENT_CONFIRMED, Phase.AGREEMENT_CLOSED),
    ]:
        p = transition(p, trigger)
        assert p == expected


def test_invalid_transition_raises():
    with pytest.raises(InvalidTransition):
        transition(Phase.OPENING, Trigger.AGREEMENT_CONFIRMED)


@pytest.mark.parametrize("phase", sorted(TERMINAL))
@pytest.mark.parametrize("trigger", list(Trigger))
def test_terminal_phases_accept_nothing(phase, trigger):
    with pytest.raises(InvalidTransition):
        transition(phase, trigger)


def test_r6_list_debts_unavailable_before_verification():
    assert "list_debts" not in TOOLS_BY_PHASE[Phase.OPENING]
    assert "list_debts" not in TOOLS_BY_PHASE[Phase.IDENTIFICATION]
    assert "list_debts" in TOOLS_BY_PHASE[Phase.NEGOTIATION]
    assert all(not TOOLS_BY_PHASE[p] for p in TERMINAL)


def test_awaiting_confirmation_can_renegotiate():
    tools = TOOLS_BY_PHASE[Phase.AWAITING_CONFIRMATION]
    assert {"simulate_options", "next_offer", "prepare_agreement", "confirm_agreement"} <= tools
    assert "confirm_agreement" not in TOOLS_BY_PHASE[Phase.NEGOTIATION]
    assert transition(Phase.AWAITING_CONFIRMATION, Trigger.PROPOSAL_PREPARED) == (
        Phase.AWAITING_CONFIRMATION
    )
    assert transition(Phase.AWAITING_CONFIRMATION, Trigger.PROPOSAL_REJECTED) == Phase.NEGOTIATION


@pytest.mark.parametrize("phase", [p for p in Phase if p not in TERMINAL])
def test_opt_out_and_human_from_any_open_phase(phase):
    assert transition(phase, Trigger.HUMAN_REQUESTED) == Phase.HUMAN_HANDOFF
    assert transition(phase, Trigger.OPTED_OUT) == Phase.CLOSED


def test_other_exits_and_table_shape():
    assert transition(Phase.IDENTIFICATION, Trigger.THIRD_PARTY) == Phase.CLOSED
    assert transition(Phase.IDENTIFICATION, Trigger.VERIFICATION_LOCKED) == Phase.CLOSED
    for p in (Phase.NEGOTIATION, Phase.AWAITING_CONFIRMATION):
        assert transition(p, Trigger.CALLBACK) == Phase.CALLBACK_SCHEDULED
        assert transition(p, Trigger.DISPUTED) == Phase.HUMAN_HANDOFF
    assert not TERMINAL & TRANSITIONS.keys()
    assert set(TOOLS_BY_PHASE) == set(Phase)
