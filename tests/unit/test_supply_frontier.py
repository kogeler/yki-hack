"""Tests for finite anchor supply and truthful contiguous frontiers."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from yki.core.prefetch.frontier import (
    AnchorFrontierPolicy,
    contiguous_ready_frontier,
    finite_anchor_target,
    plan_anchor_supply,
)
from yki.db.types import PairAnchorRankRecord, PairSupplyState

NOW = datetime(2026, 8, 23, 12, 0, tzinfo=timezone.utc)


def _rank(
    rank: int,
    *,
    state: str = "published",
    ready: bool = True,
    pair_lemma_id: int | None = None,
    failures: int = 0,
    not_before: str | None = None,
) -> PairAnchorRankRecord:
    return PairAnchorRankRecord(
        pair_lemma_id=pair_lemma_id if pair_lemma_id is not None else 100 + rank,
        pair_id=7,
        learning_rank=rank,
        lexeme_id=200 + rank if state != "missing" else None,
        state=state,
        anchor_ready=ready,
        reservation_attempts=1 if state != "missing" else 0,
        failure_count=failures,
        last_failure_code="quality" if failures else "",
        not_before=not_before,
    )


def _state(*, high_watermark: int, frontier: int) -> PairSupplyState:
    return PairSupplyState(
        pair_id=7,
        requested_lemma_high_watermark=high_watermark,
        ready_anchor_frontier=frontier,
        active_user_count=1,
        dispatcher_cursor=0,
        policy_version="anchor-v1",
    )


def test_anchor_target_never_uses_frontier():
    policy = AnchorFrontierPolicy(initial_bootstrap_size=6, prefetch_ahead=3)
    assert finite_anchor_target(0, policy=policy) == 6
    assert finite_anchor_target(10, policy=policy) == 13

    plan = plan_anchor_supply(
        supply_state=_state(high_watermark=0, frontier=10_000),
        ranks=tuple(_rank(rank) for rank in range(1, 7)),
        now=NOW,
        policy=policy,
    )
    assert plan.target_rank == 6
    assert plan.action is None
    assert plan.reason_code == "finite_anchor_target_satisfied"


def test_frontier_stops_at_first_hole():
    ranks = (_rank(1), _rank(2), _rank(3, state="missing", ready=False), _rank(4))
    assert contiguous_ready_frontier(ranks) == 2


def test_lowest_hole_is_selected_before_later_ready_rank():
    plan = plan_anchor_supply(
        supply_state=_state(high_watermark=2, frontier=1),
        ranks=(_rank(1), _rank(2, state="missing", ready=False), _rank(3)),
        now=NOW,
    )
    assert (plan.learning_rank, plan.action, plan.reason_code) == (
        2,
        "reserve",
        "lowest_anchor_hole",
    )


def test_poison_unpublished_candidate_is_replaced_at_same_rank():
    plan = plan_anchor_supply(
        supply_state=_state(high_watermark=1, frontier=0),
        ranks=(_rank(1, state="reserved", ready=False, failures=3),),
        now=NOW,
    )
    assert plan.learning_rank == 1
    assert plan.pair_lemma_id == 101
    assert plan.action == "replace"


def test_retry_backoff_blocks_the_lowest_rank_without_jumping_it():
    plan = plan_anchor_supply(
        supply_state=_state(high_watermark=2, frontier=0),
        ranks=(
            _rank(
                1,
                state="reserved",
                ready=False,
                failures=1,
                not_before=(NOW + timedelta(minutes=5)).isoformat(),
            ),
            _rank(2),
        ),
        now=NOW,
    )
    assert plan.learning_rank is None
    assert plan.action is None
    assert plan.reason_code == "lowest_anchor_hole_backoff"


def test_legacy_naive_backoff_is_interpreted_as_utc_not_local_wall_time():
    local_now = datetime(2026, 8, 23, 14, 0, tzinfo=timezone(timedelta(hours=2)))
    plan = plan_anchor_supply(
        supply_state=_state(high_watermark=1, frontier=0),
        ranks=(
            _rank(
                1,
                state="reserved",
                ready=False,
                failures=1,
                not_before="2026-08-23 13:00:00",
            ),
        ),
        now=local_now,
    )
    assert plan.action is None
    assert plan.reason_code == "lowest_anchor_hole_backoff"


def test_published_anchor_without_content_is_repair_work():
    plan = plan_anchor_supply(
        supply_state=_state(high_watermark=1, frontier=0),
        ranks=(_rank(1, ready=False),),
        now=NOW,
    )
    assert plan.action == "repair"
    assert plan.learning_rank == 1
