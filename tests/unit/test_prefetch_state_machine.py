"""Tests for prefetch state definitions and transition validation."""

from __future__ import annotations

import pytest

from yki.prefetch_state import (
    SUPPLY_PREREQUISITE_ACTIVE_STATES,
    SUPPLY_PREREQUISITE_TERMINAL_STATES,
    SUPPLY_PREREQUISITE_TRANSITIONS,
    SUPPLY_CARD_ACTIVE_STATUSES,
    SUPPLY_CARD_TERMINAL_STATUSES,
    SUPPLY_CARD_TRANSITIONS,
    InvalidTransitionError,
    SupplyPrerequisiteWorkState,
    SupplyCardWorkStatus,
    ensure_allowed_prerequisite_transition,
    ensure_allowed_card_transition,
)


class TestSupplyPrerequisiteWorkStates:
    def test_active_and_terminal_cover_all(self) -> None:
        all_states = set(SupplyPrerequisiteWorkState)
        assert (
            SUPPLY_PREREQUISITE_ACTIVE_STATES | SUPPLY_PREREQUISITE_TERMINAL_STATES == all_states
        )

    def test_active_terminal_disjoint(self) -> None:
        assert SUPPLY_PREREQUISITE_ACTIVE_STATES & SUPPLY_PREREQUISITE_TERMINAL_STATES == set()

    def test_all_states_have_transition_entries(self) -> None:
        for state in SupplyPrerequisiteWorkState:
            assert state in SUPPLY_PREREQUISITE_TRANSITIONS

    def test_terminal_states_have_no_outgoing(self) -> None:
        for state in SUPPLY_PREREQUISITE_TERMINAL_STATES:
            assert SUPPLY_PREREQUISITE_TRANSITIONS[state] == frozenset()

    def test_active_states_have_outgoing(self) -> None:
        for state in SUPPLY_PREREQUISITE_ACTIVE_STATES:
            assert len(SUPPLY_PREREQUISITE_TRANSITIONS[state]) > 0


class TestSupplyCardWorkStatuses:
    def test_active_and_terminal_cover_all(self) -> None:
        all_statuses = set(SupplyCardWorkStatus)
        assert SUPPLY_CARD_ACTIVE_STATUSES | SUPPLY_CARD_TERMINAL_STATUSES == all_statuses

    def test_active_terminal_disjoint(self) -> None:
        assert SUPPLY_CARD_ACTIVE_STATUSES & SUPPLY_CARD_TERMINAL_STATUSES == set()

    def test_all_statuses_have_transition_entries(self) -> None:
        for status in SupplyCardWorkStatus:
            assert status in SUPPLY_CARD_TRANSITIONS

    def test_terminal_statuses_have_no_outgoing(self) -> None:
        for status in SUPPLY_CARD_TERMINAL_STATUSES:
            assert SUPPLY_CARD_TRANSITIONS[status] == frozenset()

    def test_active_statuses_have_outgoing(self) -> None:
        for status in SUPPLY_CARD_ACTIVE_STATUSES:
            assert len(SUPPLY_CARD_TRANSITIONS[status]) > 0


class TestPrerequisiteTransitionValidation:
    def test_valid_transition_queued_to_resolving(self) -> None:
        ensure_allowed_prerequisite_transition("queued", "resolving_type")

    def test_valid_transition_resolving_to_ready(self) -> None:
        ensure_allowed_prerequisite_transition("resolving_type", "ready")

    def test_valid_transition_resolving_to_validating(self) -> None:
        ensure_allowed_prerequisite_transition("resolving_type", "validating_current")

    def test_valid_transition_resolving_to_generating(self) -> None:
        ensure_allowed_prerequisite_transition("resolving_type", "generating_plan")

    def test_valid_transition_validating_to_ready(self) -> None:
        ensure_allowed_prerequisite_transition("validating_current", "ready")

    def test_valid_transition_validating_to_generating(self) -> None:
        ensure_allowed_prerequisite_transition("validating_current", "generating_plan")

    def test_valid_transition_generating_to_validating_generated(self) -> None:
        ensure_allowed_prerequisite_transition("generating_plan", "validating_generated")

    def test_valid_transition_validating_generated_to_ready(self) -> None:
        ensure_allowed_prerequisite_transition("validating_generated", "ready")

    def test_valid_transition_validating_generated_retry(self) -> None:
        ensure_allowed_prerequisite_transition("validating_generated", "generating_plan")

    def test_invalid_backward_ready_to_queued(self) -> None:
        with pytest.raises(InvalidTransitionError):
            ensure_allowed_prerequisite_transition("ready", "queued")

    def test_invalid_skip_queued_to_ready(self) -> None:
        with pytest.raises(InvalidTransitionError):
            ensure_allowed_prerequisite_transition("queued", "ready")

    def test_invalid_self_transition(self) -> None:
        with pytest.raises(InvalidTransitionError):
            ensure_allowed_prerequisite_transition("queued", "queued")

    def test_any_active_can_fail(self) -> None:
        for state in SUPPLY_PREREQUISITE_ACTIVE_STATES:
            ensure_allowed_prerequisite_transition(state.value, "failed")

    def test_accepts_enum_values(self) -> None:
        ensure_allowed_prerequisite_transition(
            SupplyPrerequisiteWorkState.QUEUED, SupplyPrerequisiteWorkState.RESOLVING_TYPE
        )


class TestCardTransitionValidation:
    def test_valid_reserved_to_generating(self) -> None:
        ensure_allowed_card_transition("reserved", "unit_generating")

    def test_valid_generating_to_generated(self) -> None:
        ensure_allowed_card_transition("unit_generating", "unit_generated")

    def test_valid_generated_to_validating(self) -> None:
        ensure_allowed_card_transition("unit_generated", "unit_validating")

    def test_valid_validating_to_accepted(self) -> None:
        ensure_allowed_card_transition("unit_validating", "accepted")

    def test_valid_validating_retry(self) -> None:
        ensure_allowed_card_transition("unit_validating", "unit_generating")

    def test_valid_accepted_to_finalizing(self) -> None:
        ensure_allowed_card_transition("accepted", "finalizing")

    def test_valid_finalizing_to_saved(self) -> None:
        ensure_allowed_card_transition("finalizing", "saved")

    def test_valid_finalizing_to_duplicate(self) -> None:
        ensure_allowed_card_transition("finalizing", "duplicate")

    def test_valid_finalizing_to_save_failed(self) -> None:
        ensure_allowed_card_transition("finalizing", "save_failed")

    def test_any_active_can_missing_result(self) -> None:
        for status in SUPPLY_CARD_ACTIVE_STATUSES:
            ensure_allowed_card_transition(status.value, "missing_result")

    def test_invalid_backward_saved_to_reserved(self) -> None:
        with pytest.raises(InvalidTransitionError):
            ensure_allowed_card_transition("saved", "reserved")

    def test_invalid_skip_reserved_to_saved(self) -> None:
        with pytest.raises(InvalidTransitionError):
            ensure_allowed_card_transition("reserved", "saved")

    def test_any_active_can_fail(self) -> None:
        for status in SUPPLY_CARD_ACTIVE_STATUSES:
            ensure_allowed_card_transition(status.value, "failed")

    def test_quality_rejected_is_terminal(self) -> None:
        with pytest.raises(InvalidTransitionError):
            ensure_allowed_card_transition("quality_rejected", "reserved")

    def test_accepts_enum_values(self) -> None:
        ensure_allowed_card_transition(
            SupplyCardWorkStatus.RESERVED, SupplyCardWorkStatus.UNIT_GENERATING
        )


class TestInvalidTransitionError:
    def test_attributes(self) -> None:
        err = InvalidTransitionError("supply_prerequisite", "queued", "ready")
        assert err.entity == "supply_prerequisite"
        assert err.from_state == "queued"
        assert err.to_state == "ready"
        assert "supply_prerequisite" in str(err)
        assert "queued" in str(err)
        assert "ready" in str(err)
