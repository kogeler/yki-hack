"""Deterministic persistent supply-lane and pair-fairness dispatcher."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime

from yki.core.prefetch.supply_planner import (
    SupplyLane,
    SupplyWorkCandidate,
    normalize_utc_datetime,
)
from yki.db.service_repo import ServiceRepo
from yki.db.types import SupplyPairLaneStateRecord
from yki.defaults import DEFAULT_SUPPLY_PAIR_BATCH_CAP

SUPPLY_LANE_CYCLE: tuple[SupplyLane, ...] = (
    "demand",
    "demand",
    "demand",
    "anchor",
    "anchor",
    "metadata",
)


@dataclass(frozen=True)
class DispatchBatch:
    lane: SupplyLane | None
    pair_id: int | None
    candidates: tuple[SupplyWorkCandidate, ...]
    reason_code: str
    cycle_positions_advanced: int


def choose_pair_batch(
    *,
    lane: SupplyLane,
    candidates: tuple[SupplyWorkCandidate, ...],
    pair_states: tuple[SupplyPairLaneStateRecord, ...],
    now: datetime,
    pair_batch_cap: int = DEFAULT_SUPPLY_PAIR_BATCH_CAP,
) -> tuple[SupplyWorkCandidate, ...]:
    """Choose the least-recently served eligible pair and its best work."""
    if pair_batch_cap < 1:
        raise ValueError("pair_batch_cap must be positive")
    normalized_now = normalize_utc_datetime(now)
    eligible = tuple(
        candidate
        for candidate in candidates
        if candidate.lane == lane
        and (candidate.not_before is None or candidate.not_before <= normalized_now)
    )
    if not eligible:
        return ()
    last_service = {
        state.pair_id: state.last_dispatch_sequence for state in pair_states if state.lane == lane
    }
    chosen_pair = min(
        {candidate.pair_id for candidate in eligible},
        key=lambda pair_id: (last_service.get(pair_id, 0), pair_id),
    )
    within_pair = sorted(
        (candidate for candidate in eligible if candidate.pair_id == chosen_pair),
        key=lambda candidate: (
            -candidate.urgency,
            candidate.requested_at,
            candidate.candidate_key,
        ),
    )
    return tuple(within_pair[:pair_batch_cap])


CandidateLoader = Callable[[SupplyLane], Awaitable[tuple[SupplyWorkCandidate, ...]]]


class DurableSupplyDispatcher:
    """Use persisted lane/pair clocks; wake events only reduce latency."""

    def __init__(
        self,
        *,
        service_repo: ServiceRepo,
        candidate_loader: CandidateLoader,
        pair_batch_cap: int = DEFAULT_SUPPLY_PAIR_BATCH_CAP,
    ) -> None:
        self._service_repo = service_repo
        self._candidate_loader = candidate_loader
        self._pair_batch_cap = pair_batch_cap
        self._wake = asyncio.Event()

    def wake(self) -> None:
        self._wake.set()

    async def wait_for_wake_or_periodic_tick(self, interval_seconds: float) -> None:
        """Wait for an optimization signal while preserving periodic correctness."""
        if interval_seconds <= 0:
            raise ValueError("interval_seconds must be positive")
        try:
            await asyncio.wait_for(self._wake.wait(), timeout=interval_seconds)
        except TimeoutError:
            pass
        self._wake.clear()

    async def dispatch_once(self, *, now: datetime) -> DispatchBatch:
        positions_advanced = 0
        cas_losses = 0
        while positions_advanced < len(SUPPLY_LANE_CYCLE):
            state = await self._service_repo.get_supply_dispatch_state()
            lane = SUPPLY_LANE_CYCLE[state.lane_cursor]
            candidates = await self._candidate_loader(lane)
            pair_states = await self._service_repo.list_pair_lane_states(lane)
            selected = choose_pair_batch(
                lane=lane,
                candidates=candidates,
                pair_states=pair_states,
                now=now,
                pair_batch_cap=self._pair_batch_cap,
            )
            committed = await self._service_repo.commit_supply_dispatch(
                expected_version=state.state_version,
                served_pair_id=selected[0].pair_id if selected else None,
                served_lane=lane if selected else None,
                now=now.isoformat(),
            )
            if committed is None:
                cas_losses += 1
                if cas_losses >= 20:
                    return DispatchBatch(
                        lane=None,
                        pair_id=None,
                        candidates=(),
                        reason_code="dispatcher_cas_contention",
                        cycle_positions_advanced=positions_advanced,
                    )
                continue
            positions_advanced += 1
            if selected:
                return DispatchBatch(
                    lane=lane,
                    pair_id=selected[0].pair_id,
                    candidates=selected,
                    reason_code="persistent_lane_pair_selected",
                    cycle_positions_advanced=positions_advanced,
                )
        return DispatchBatch(
            lane=None,
            pair_id=None,
            candidates=(),
            reason_code="no_dispatchable_supply_work",
            cycle_positions_advanced=positions_advanced,
        )
