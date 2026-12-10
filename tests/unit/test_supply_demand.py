"""Tests for opaque aggregate form demand planning."""

from __future__ import annotations

import inspect
from datetime import datetime, timedelta, timezone

from yki.core.prefetch import demand as demand_module
from yki.core.prefetch.demand import DemandForwarder
from yki.core.prefetch.supply_planner import demand_candidates
from yki.db.types import FormSupplyDemandRecord

NOW = datetime(2026, 8, 23, 12, 0, tzinfo=timezone.utc)


def _demand(
    demand_id: int,
    *,
    pair_id: int,
    desired: bool = True,
    urgency: int = 0,
    not_before: str | None = None,
    first_requested_at: str | None = None,
    repair_requested: bool = False,
) -> FormSupplyDemandRecord:
    timestamp = NOW.isoformat()
    return FormSupplyDemandRecord(
        id=demand_id,
        pair_id=pair_id,
        learning_item_id=100 + demand_id,
        desired=desired,
        status="blocked" if not_before else "pending",
        urgency=urgency,
        not_before=not_before,
        blocked_reason="backoff" if not_before else "",
        satisfied_card_version_id=None,
        state_version=0,
        first_requested_at=first_requested_at or timestamp,
        last_requested_at=timestamp,
        updated_at=timestamp,
        repair_requested=repair_requested,
    )


def test_requester_and_source_keys_are_deterministic_and_opaque():
    forwarder = DemandForwarder(
        db_manager=object(),  # type: ignore[arg-type]
        shared_repo=object(),  # type: ignore[arg-type]
        service_repo=object(),  # type: ignore[arg-type]
        requester_namespace="deployment-secret",
    )
    first = forwarder.requester_key(123456789)
    assert first == forwarder.requester_key(123456789)
    assert first != forwarder.requester_key(987654321)
    assert "123456789" not in first
    assert len(first) == 67


def test_demand_candidates_require_active_pair_and_respect_backoff():
    rows = (
        _demand(1, pair_id=7, urgency=8),
        _demand(2, pair_id=8, urgency=9),
        _demand(3, pair_id=7, desired=False),
        _demand(
            4,
            pair_id=7,
            urgency=10,
            not_before=(NOW + timedelta(hours=1)).isoformat(),
        ),
    )
    candidates = demand_candidates(rows, active_pair_ids=frozenset({7}))
    assert [candidate.candidate_key for candidate in candidates] == [
        "demand:1",
        "demand:4",
    ]
    assert candidates[1].not_before == NOW + timedelta(hours=1)


def test_explicit_repair_demand_can_dispatch_without_activating_the_pair():
    rows = (
        _demand(1, pair_id=7),
        _demand(2, pair_id=8, repair_requested=True),
    )

    candidates = demand_candidates(rows, active_pair_ids=frozenset())

    assert [candidate.candidate_key for candidate in candidates] == ["demand:2"]


def test_demand_candidates_normalize_legacy_naive_timestamps_to_utc():
    candidates = demand_candidates(
        (
            _demand(
                1,
                pair_id=7,
                first_requested_at="2026-08-23 10:00:00",
                not_before="2026-08-23 11:00:00",
            ),
        ),
        active_pair_ids=frozenset({7}),
    )
    assert candidates[0].requested_at == datetime(2026, 8, 23, 10, tzinfo=timezone.utc)
    assert candidates[0].not_before == datetime(2026, 8, 23, 11, tzinfo=timezone.utc)


def test_cross_database_coordinator_does_not_open_sql_transactions():
    """Repository calls own their transactions; orchestration never spans them."""
    source = inspect.getsource(demand_module)
    assert "BEGIN" not in source
    assert "COMMIT" not in source
    assert "ROLLBACK" not in source
