"""Pure finite anchor-target and contiguous-frontier policy."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal

from yki.db.types import PairAnchorRankRecord, PairSupplyState
from yki.defaults import (
    DEFAULT_ANCHOR_CANDIDATE_MAX_FAILURES,
    DEFAULT_ANCHOR_PREFETCH_AHEAD,
    DEFAULT_INITIAL_ANCHOR_BOOTSTRAP_SIZE,
)

AnchorAction = Literal["reserve", "resume", "replace", "repair"]


def _normalize_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


@dataclass(frozen=True)
class AnchorFrontierPolicy:
    initial_bootstrap_size: int = DEFAULT_INITIAL_ANCHOR_BOOTSTRAP_SIZE
    prefetch_ahead: int = DEFAULT_ANCHOR_PREFETCH_AHEAD
    max_candidate_failures: int = DEFAULT_ANCHOR_CANDIDATE_MAX_FAILURES

    def __post_init__(self) -> None:
        if self.initial_bootstrap_size < 1 or self.prefetch_ahead < 0:
            raise ValueError("anchor bootstrap policy must be finite and non-negative")
        if self.max_candidate_failures < 1:
            raise ValueError("max_candidate_failures must be positive")


@dataclass(frozen=True)
class AnchorSupplyPlan:
    pair_id: int
    target_rank: int
    frontier: int
    learning_rank: int | None
    pair_lemma_id: int | None
    action: AnchorAction | None
    reason_code: str


def finite_anchor_target(
    requested_high_watermark: int,
    *,
    policy: AnchorFrontierPolicy = AnchorFrontierPolicy(),
) -> int:
    """Compute a finite target from H only; F is deliberately not an input."""
    if requested_high_watermark < 0:
        raise ValueError("requested high watermark cannot be negative")
    return max(
        policy.initial_bootstrap_size,
        requested_high_watermark + policy.prefetch_ahead,
    )


def contiguous_ready_frontier(ranks: tuple[PairAnchorRankRecord, ...]) -> int:
    frontier = 0
    for row in sorted(ranks, key=lambda item: item.learning_rank):
        if row.learning_rank != frontier + 1:
            break
        if row.state != "published" or not row.anchor_ready:
            break
        frontier = row.learning_rank
    return frontier


def plan_anchor_supply(
    *,
    supply_state: PairSupplyState,
    ranks: tuple[PairAnchorRankRecord, ...],
    now: datetime,
    policy: AnchorFrontierPolicy = AnchorFrontierPolicy(),
) -> AnchorSupplyPlan:
    """Choose the lowest unresolved anchor rank without jumping a hole."""
    target = finite_anchor_target(
        supply_state.requested_lemma_high_watermark,
        policy=policy,
    )
    by_rank = {row.learning_rank: row for row in ranks}
    frontier = contiguous_ready_frontier(ranks)
    for learning_rank in range(1, target + 1):
        row = by_rank.get(learning_rank)
        if row is None or row.state == "missing":
            return AnchorSupplyPlan(
                pair_id=supply_state.pair_id,
                target_rank=target,
                frontier=frontier,
                learning_rank=learning_rank,
                pair_lemma_id=None,
                action="reserve",
                reason_code="lowest_anchor_hole",
            )
        if row.state == "published" and row.anchor_ready:
            continue
        if row.state == "published":
            return AnchorSupplyPlan(
                pair_id=supply_state.pair_id,
                target_rank=target,
                frontier=frontier,
                learning_rank=learning_rank,
                pair_lemma_id=row.pair_lemma_id,
                action="repair",
                reason_code="published_anchor_content_unavailable",
            )
        if row.not_before is not None:
            not_before = _normalize_utc(datetime.fromisoformat(row.not_before))
            if not_before > _normalize_utc(now):
                return AnchorSupplyPlan(
                    pair_id=supply_state.pair_id,
                    target_rank=target,
                    frontier=frontier,
                    learning_rank=None,
                    pair_lemma_id=row.pair_lemma_id,
                    action=None,
                    reason_code="lowest_anchor_hole_backoff",
                )
        replace = row.failure_count >= policy.max_candidate_failures
        return AnchorSupplyPlan(
            pair_id=supply_state.pair_id,
            target_rank=target,
            frontier=frontier,
            learning_rank=learning_rank,
            pair_lemma_id=row.pair_lemma_id,
            action="replace" if replace else "resume",
            reason_code=(
                "poison_candidate_replace_same_rank" if replace else "resume_reserved_anchor"
            ),
        )
    return AnchorSupplyPlan(
        pair_id=supply_state.pair_id,
        target_rank=target,
        frontier=frontier,
        learning_rank=None,
        pair_lemma_id=None,
        action=None,
        reason_code="finite_anchor_target_satisfied",
    )
