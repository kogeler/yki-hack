"""Durable transition maps for stable shared-supply work."""

from __future__ import annotations

from enum import Enum

# ---------------------------------------------------------------------------
# Prerequisite work states
# ---------------------------------------------------------------------------


class SupplyPrerequisiteWorkState(str, Enum):
    """States for signed metadata/form prerequisite work."""

    QUEUED = "queued"
    RESOLVING_TYPE = "resolving_type"
    VALIDATING_CURRENT = "validating_current"
    GENERATING_PLAN = "generating_plan"
    VALIDATING_GENERATED = "validating_generated"
    READY = "ready"
    FAILED = "failed"


SUPPLY_PREREQUISITE_ACTIVE_STATES: frozenset[SupplyPrerequisiteWorkState] = frozenset(
    {
        SupplyPrerequisiteWorkState.QUEUED,
        SupplyPrerequisiteWorkState.RESOLVING_TYPE,
        SupplyPrerequisiteWorkState.VALIDATING_CURRENT,
        SupplyPrerequisiteWorkState.GENERATING_PLAN,
        SupplyPrerequisiteWorkState.VALIDATING_GENERATED,
    }
)

SUPPLY_PREREQUISITE_TERMINAL_STATES: frozenset[SupplyPrerequisiteWorkState] = frozenset(
    {
        SupplyPrerequisiteWorkState.READY,
        SupplyPrerequisiteWorkState.FAILED,
    }
)

# SQL-friendly string sets for WHERE IN clauses
SUPPLY_PREREQUISITE_ACTIVE_STATES_SQL: frozenset[str] = frozenset(
    state.value for state in SUPPLY_PREREQUISITE_ACTIVE_STATES
)
SUPPLY_PREREQUISITE_TERMINAL_STATES_SQL: frozenset[str] = frozenset(
    s.value for s in SUPPLY_PREREQUISITE_TERMINAL_STATES
)

SUPPLY_PREREQUISITE_TRANSITIONS: dict[
    SupplyPrerequisiteWorkState, frozenset[SupplyPrerequisiteWorkState]
] = {
    SupplyPrerequisiteWorkState.QUEUED: frozenset(
        {
            SupplyPrerequisiteWorkState.RESOLVING_TYPE,
            SupplyPrerequisiteWorkState.FAILED,
        }
    ),
    SupplyPrerequisiteWorkState.RESOLVING_TYPE: frozenset(
        {
            SupplyPrerequisiteWorkState.VALIDATING_CURRENT,
            SupplyPrerequisiteWorkState.GENERATING_PLAN,
            SupplyPrerequisiteWorkState.READY,
            SupplyPrerequisiteWorkState.FAILED,
        }
    ),
    SupplyPrerequisiteWorkState.VALIDATING_CURRENT: frozenset(
        {
            SupplyPrerequisiteWorkState.READY,
            SupplyPrerequisiteWorkState.GENERATING_PLAN,
            SupplyPrerequisiteWorkState.FAILED,
        }
    ),
    SupplyPrerequisiteWorkState.GENERATING_PLAN: frozenset(
        {
            SupplyPrerequisiteWorkState.VALIDATING_GENERATED,
            SupplyPrerequisiteWorkState.FAILED,
        }
    ),
    SupplyPrerequisiteWorkState.VALIDATING_GENERATED: frozenset(
        {
            SupplyPrerequisiteWorkState.READY,
            SupplyPrerequisiteWorkState.GENERATING_PLAN,
            SupplyPrerequisiteWorkState.FAILED,
        }
    ),
    # Terminal states have no outgoing transitions
    SupplyPrerequisiteWorkState.READY: frozenset(),
    SupplyPrerequisiteWorkState.FAILED: frozenset(),
}


# ---------------------------------------------------------------------------
# Card work statuses
# ---------------------------------------------------------------------------


class SupplyCardWorkStatus(str, Enum):
    """Statuses for stable logical-item content work."""

    RESERVED = "reserved"
    UNIT_GENERATING = "unit_generating"
    UNIT_GENERATED = "unit_generated"
    UNIT_VALIDATING = "unit_validating"
    ACCEPTED = "accepted"
    FINALIZING = "finalizing"
    # Terminal
    SAVED = "saved"
    DUPLICATE = "duplicate"
    QUALITY_REJECTED = "quality_rejected"
    MISSING_RESULT = "missing_result"
    SAVE_FAILED = "save_failed"
    FAILED = "failed"


SUPPLY_CARD_ACTIVE_STATUSES: frozenset[SupplyCardWorkStatus] = frozenset(
    {
        SupplyCardWorkStatus.RESERVED,
        SupplyCardWorkStatus.UNIT_GENERATING,
        SupplyCardWorkStatus.UNIT_GENERATED,
        SupplyCardWorkStatus.UNIT_VALIDATING,
        SupplyCardWorkStatus.ACCEPTED,
        SupplyCardWorkStatus.FINALIZING,
    }
)

SUPPLY_CARD_TERMINAL_STATUSES: frozenset[SupplyCardWorkStatus] = frozenset(
    {
        SupplyCardWorkStatus.SAVED,
        SupplyCardWorkStatus.DUPLICATE,
        SupplyCardWorkStatus.QUALITY_REJECTED,
        SupplyCardWorkStatus.MISSING_RESULT,
        SupplyCardWorkStatus.SAVE_FAILED,
        SupplyCardWorkStatus.FAILED,
    }
)

# SQL-friendly string sets
SUPPLY_CARD_ACTIVE_STATUSES_SQL: frozenset[str] = frozenset(
    s.value for s in SUPPLY_CARD_ACTIVE_STATUSES
)
SUPPLY_CARD_TERMINAL_STATUSES_SQL: frozenset[str] = frozenset(
    s.value for s in SUPPLY_CARD_TERMINAL_STATUSES
)

SUPPLY_CARD_TRANSITIONS: dict[SupplyCardWorkStatus, frozenset[SupplyCardWorkStatus]] = {
    SupplyCardWorkStatus.RESERVED: frozenset(
        {
            SupplyCardWorkStatus.UNIT_GENERATING,
            SupplyCardWorkStatus.MISSING_RESULT,
            SupplyCardWorkStatus.FAILED,
        }
    ),
    SupplyCardWorkStatus.UNIT_GENERATING: frozenset(
        {
            SupplyCardWorkStatus.UNIT_GENERATED,
            SupplyCardWorkStatus.MISSING_RESULT,
            SupplyCardWorkStatus.FAILED,
        }
    ),
    SupplyCardWorkStatus.UNIT_GENERATED: frozenset(
        {
            SupplyCardWorkStatus.UNIT_VALIDATING,
            SupplyCardWorkStatus.MISSING_RESULT,
            SupplyCardWorkStatus.FAILED,
        }
    ),
    SupplyCardWorkStatus.UNIT_VALIDATING: frozenset(
        {
            SupplyCardWorkStatus.ACCEPTED,
            SupplyCardWorkStatus.QUALITY_REJECTED,
            SupplyCardWorkStatus.UNIT_GENERATING,
            SupplyCardWorkStatus.MISSING_RESULT,
            SupplyCardWorkStatus.FAILED,
        }
    ),
    SupplyCardWorkStatus.ACCEPTED: frozenset(
        {
            SupplyCardWorkStatus.FINALIZING,
            SupplyCardWorkStatus.MISSING_RESULT,
            SupplyCardWorkStatus.FAILED,
        }
    ),
    SupplyCardWorkStatus.FINALIZING: frozenset(
        {
            SupplyCardWorkStatus.SAVED,
            SupplyCardWorkStatus.DUPLICATE,
            SupplyCardWorkStatus.MISSING_RESULT,
            SupplyCardWorkStatus.SAVE_FAILED,
            SupplyCardWorkStatus.FAILED,
        }
    ),
    # Terminal states have no outgoing transitions
    SupplyCardWorkStatus.SAVED: frozenset(),
    SupplyCardWorkStatus.DUPLICATE: frozenset(),
    SupplyCardWorkStatus.QUALITY_REJECTED: frozenset(),
    SupplyCardWorkStatus.MISSING_RESULT: frozenset(),
    SupplyCardWorkStatus.SAVE_FAILED: frozenset(),
    SupplyCardWorkStatus.FAILED: frozenset(),
}


# ---------------------------------------------------------------------------
# Transition enforcement
# ---------------------------------------------------------------------------


class InvalidTransitionError(Exception):
    """Raised when an attempted state transition is not allowed."""

    def __init__(self, entity: str, from_state: str, to_state: str) -> None:
        self.entity = entity
        self.from_state = from_state
        self.to_state = to_state
        super().__init__(f"Invalid {entity} transition: {from_state!r} -> {to_state!r}")


def ensure_allowed_prerequisite_transition(
    from_state: SupplyPrerequisiteWorkState | str,
    to_state: SupplyPrerequisiteWorkState | str,
) -> None:
    """Raise InvalidTransitionError if the transition is not allowed."""
    from_s = SupplyPrerequisiteWorkState(from_state)
    to_s = SupplyPrerequisiteWorkState(to_state)
    allowed = SUPPLY_PREREQUISITE_TRANSITIONS.get(from_s, frozenset())
    if to_s not in allowed:
        raise InvalidTransitionError("supply_prerequisite", from_s.value, to_s.value)


def ensure_allowed_card_transition(
    from_status: SupplyCardWorkStatus | str,
    to_status: SupplyCardWorkStatus | str,
) -> None:
    """Raise InvalidTransitionError if the transition is not allowed."""
    from_s = SupplyCardWorkStatus(from_status)
    to_s = SupplyCardWorkStatus(to_status)
    allowed = SUPPLY_CARD_TRANSITIONS.get(from_s, frozenset())
    if to_s not in allowed:
        raise InvalidTransitionError("supply_card", from_s.value, to_s.value)


# ---------------------------------------------------------------------------
# Lease defaults
# ---------------------------------------------------------------------------

WORK_LEASE_TTL_SEC = 120
WORK_LEASE_HEARTBEAT_SEC = 40  # TTL / 3
