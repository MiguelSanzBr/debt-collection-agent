from enum import StrEnum


class Phase(StrEnum):
    OPENING = "opening"
    IDENTIFICATION = "identification"
    NEGOTIATION = "negotiation"
    AWAITING_CONFIRMATION = "awaiting_confirmation"
    AGREEMENT_CLOSED = "agreement_closed"
    CALLBACK_SCHEDULED = "callback_scheduled"
    HUMAN_HANDOFF = "human_handoff"
    CLOSED = "closed"


class Trigger(StrEnum):
    OPENED = "opened"
    IDENTITY_VERIFIED = "identity_verified"
    THIRD_PARTY = "third_party"
    VERIFICATION_LOCKED = "verification_locked"
    PROPOSAL_PREPARED = "proposal_prepared"
    PROPOSAL_REJECTED = "proposal_rejected"
    AGREEMENT_CONFIRMED = "agreement_confirmed"
    CALLBACK = "callback"
    DISPUTED = "disputed"
    HUMAN_REQUESTED = "human_requested"
    OPTED_OUT = "opted_out"
    DEBTOR_RESUMED = "debtor_resumed"


class InvalidTransition(Exception):
    pass


TERMINAL = frozenset(
    {Phase.AGREEMENT_CLOSED, Phase.CALLBACK_SCHEDULED, Phase.HUMAN_HANDOFF, Phase.CLOSED}
)
# ended for the assistant, but the debtor may come back to negotiate (R29) or opt out
PAUSED = frozenset({Phase.CALLBACK_SCHEDULED, Phase.HUMAN_HANDOFF})
_WAY_BACK = {Trigger.DEBTOR_RESUMED: Phase.NEGOTIATION, Trigger.OPTED_OUT: Phase.CLOSED}

_EXITS = {Trigger.HUMAN_REQUESTED: Phase.HUMAN_HANDOFF, Trigger.OPTED_OUT: Phase.CLOSED}
_NEGOTIATING_EXITS = {
    Trigger.THIRD_PARTY: Phase.CLOSED,
    Trigger.CALLBACK: Phase.CALLBACK_SCHEDULED,
    Trigger.DISPUTED: Phase.HUMAN_HANDOFF,
}

TRANSITIONS: dict[Phase, dict[Trigger, Phase]] = {
    Phase.OPENING: {Trigger.OPENED: Phase.IDENTIFICATION, **_EXITS},
    Phase.IDENTIFICATION: {
        Trigger.IDENTITY_VERIFIED: Phase.NEGOTIATION,
        Trigger.THIRD_PARTY: Phase.CLOSED,
        Trigger.VERIFICATION_LOCKED: Phase.CLOSED,
        **_EXITS,
    },
    Phase.NEGOTIATION: {
        Trigger.PROPOSAL_PREPARED: Phase.AWAITING_CONFIRMATION,
        **_NEGOTIATING_EXITS,
        **_EXITS,
    },
    Phase.AWAITING_CONFIRMATION: {
        Trigger.PROPOSAL_PREPARED: Phase.AWAITING_CONFIRMATION,
        Trigger.PROPOSAL_REJECTED: Phase.NEGOTIATION,
        Trigger.AGREEMENT_CONFIRMED: Phase.AGREEMENT_CLOSED,
        **_NEGOTIATING_EXITS,
        **_EXITS,
    },
    Phase.CALLBACK_SCHEDULED: _WAY_BACK,
    Phase.HUMAN_HANDOFF: _WAY_BACK,
}


def transition(phase: Phase, trigger: Trigger) -> Phase:
    try:
        return TRANSITIONS[phase][trigger]
    except KeyError:
        raise InvalidTransition(f"{trigger} not allowed in {phase}") from None
