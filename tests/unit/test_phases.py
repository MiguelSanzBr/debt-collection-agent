import pytest

from collector.domain.phases import (
    PAUSED,
    TERMINAL,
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
def test_terminal_phases_accept_nothing_but_the_debtors_own_way_back(phase, trigger):
    if phase in PAUSED and trigger in (Trigger.DEBTOR_RESUMED, Trigger.OPTED_OUT):
        return
    with pytest.raises(InvalidTransition):
        transition(phase, trigger)


@pytest.mark.parametrize("phase", sorted(PAUSED))
def test_paused_phases_resume_negotiating_or_opt_out(phase):
    # handed off or callback scheduled: the debtor may come back to negotiate, or stop it all (R29)
    assert transition(phase, Trigger.DEBTOR_RESUMED) == Phase.NEGOTIATION
    assert transition(phase, Trigger.OPTED_OUT) == Phase.CLOSED


def test_awaiting_confirmation_can_renegotiate():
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
    assert PAUSED == {Phase.HUMAN_HANDOFF, Phase.CALLBACK_SCHEDULED}
    assert TERMINAL & TRANSITIONS.keys() == PAUSED
