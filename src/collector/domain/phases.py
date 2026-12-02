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


class InvalidTransition(Exception):
    pass


TERMINAL = frozenset(
    {Phase.AGREEMENT_CLOSED, Phase.CALLBACK_SCHEDULED, Phase.HUMAN_HANDOFF, Phase.CLOSED}
)

_EXITS = {Trigger.HUMAN_REQUESTED: Phase.HUMAN_HANDOFF, Trigger.OPTED_OUT: Phase.CLOSED}
_NEGOTIATING_EXITS = {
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
}

_NEGOTIATION_TOOLS = frozenset(
    {
        "list_debts",
        "simulate_options",
        "next_offer",
        "prepare_agreement",
        "register_dispute",
        "register_vulnerability",
        "schedule_callback",
        "transfer_to_human",
        "register_opt_out",
    }
)

TOOLS_BY_PHASE: dict[Phase, frozenset[str]] = {
    **{p: frozenset[str]() for p in Phase},
    Phase.IDENTIFICATION: frozenset(
        {"verify_identity", "mark_third_party", "transfer_to_human", "register_opt_out"}
    ),
    Phase.NEGOTIATION: _NEGOTIATION_TOOLS,
    Phase.AWAITING_CONFIRMATION: _NEGOTIATION_TOOLS | {"confirm_agreement"},
}


def transition(phase: Phase, trigger: Trigger) -> Phase:
    try:
        return TRANSITIONS[phase][trigger]
    except KeyError:
        raise InvalidTransition(f"{trigger} not allowed in {phase}") from None
