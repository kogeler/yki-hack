"""Tests for persistent lane and pair-fair supply dispatch."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from yki.core.prefetch.dispatcher import (
    SUPPLY_LANE_CYCLE,
    DurableSupplyDispatcher,
    choose_pair_batch,
)
from yki.core.prefetch.supply_planner import SupplyWorkCandidate
from yki.db.types import SupplyDispatchStateRecord, SupplyPairLaneStateRecord

NOW = datetime(2026, 8, 23, 12, 0, tzinfo=timezone.utc)


def _candidate(
    key: str,
    *,
    pair_id: int,
    lane: str = "demand",
    urgency: int = 0,
    age_minutes: int = 0,
) -> SupplyWorkCandidate:
    return SupplyWorkCandidate(
        candidate_key=key,
        lane=lane,  # type: ignore[arg-type]
        pair_id=pair_id,
        urgency=urgency,
        requested_at=NOW - timedelta(minutes=age_minutes),
    )


def _pair_state(pair_id: int, sequence: int) -> SupplyPairLaneStateRecord:
    return SupplyPairLaneStateRecord(
        pair_id=pair_id,
        lane="demand",
        service_count=1,
        last_dispatch_sequence=sequence,
        state_version=1,
        updated_at=NOW.isoformat(),
    )


def test_exact_lane_cycle_is_three_demand_two_anchor_one_metadata():
    assert SUPPLY_LANE_CYCLE == (
        "demand",
        "demand",
        "demand",
        "anchor",
        "anchor",
        "metadata",
    )


def test_pair_round_robin_precedes_urgency_and_batch_is_capped():
    candidates = (
        _candidate("p1-low", pair_id=1, urgency=1, age_minutes=2),
        _candidate("p1-high", pair_id=1, urgency=9, age_minutes=1),
        _candidate("p1-old-high", pair_id=1, urgency=9, age_minutes=5),
        _candidate("p2-urgent", pair_id=2, urgency=100, age_minutes=10),
    )
    chosen = choose_pair_batch(
        lane="demand",
        candidates=candidates,
        pair_states=(_pair_state(1, 1), _pair_state(2, 2)),
        now=NOW,
        pair_batch_cap=2,
    )
    assert [item.candidate_key for item in chosen] == [
        "p1-old-high",
        "p1-high",
    ]


def test_pair_sort_accepts_mixed_naive_and_aware_candidate_timestamps():
    naive = SupplyWorkCandidate(
        candidate_key="legacy-naive",
        lane="demand",
        pair_id=1,
        urgency=5,
        requested_at=datetime(2026, 8, 23, 10, 0),
    )
    aware = SupplyWorkCandidate(
        candidate_key="aware",
        lane="demand",
        pair_id=1,
        urgency=5,
        requested_at=datetime(2026, 8, 23, 11, 0, tzinfo=timezone.utc),
    )
    chosen = choose_pair_batch(
        lane="demand",
        candidates=(aware, naive),
        pair_states=(),
        now=NOW,
        pair_batch_cap=2,
    )
    assert [item.candidate_key for item in chosen] == ["legacy-naive", "aware"]


class _FakeServiceRepo:
    def __init__(self) -> None:
        self.sequence = 0
        self.cursor = 0
        self.version = 0
        self.pair_states: dict[tuple[int, str], SupplyPairLaneStateRecord] = {}

    async def get_supply_dispatch_state(self):
        return SupplyDispatchStateRecord(
            cycle_sequence=self.sequence,
            lane_cursor=self.cursor,
            state_version=self.version,
            updated_at=NOW.isoformat(),
        )

    async def list_pair_lane_states(self, lane):
        return tuple(
            state
            for (pair_id, stored_lane), state in self.pair_states.items()
            if pair_id > 0 and stored_lane == lane
        )

    async def commit_supply_dispatch(self, *, expected_version, served_pair_id, served_lane, now):
        if expected_version != self.version:
            return None
        self.sequence += 1
        self.cursor = (self.cursor + 1) % len(SUPPLY_LANE_CYCLE)
        self.version += 1
        if served_pair_id is not None:
            self.pair_states[(served_pair_id, served_lane)] = _pair_state(
                served_pair_id, self.sequence
            )
        return await self.get_supply_dispatch_state()


@pytest.mark.asyncio
async def test_empty_lanes_advance_and_lost_wake_does_not_lose_persisted_work():
    repo = _FakeServiceRepo()

    async def load(lane):
        if lane == "anchor":
            return (_candidate("anchor-7", pair_id=7, lane="anchor"),)
        return ()

    dispatcher = DurableSupplyDispatcher(
        service_repo=repo,  # type: ignore[arg-type]
        candidate_loader=load,
    )
    result = await dispatcher.dispatch_once(now=NOW)
    assert result.lane == "anchor"
    assert result.cycle_positions_advanced == 4
    assert result.candidates[0].candidate_key == "anchor-7"
    assert repo.cursor == 4
