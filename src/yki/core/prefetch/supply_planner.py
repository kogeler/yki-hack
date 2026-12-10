"""Pure composition of aggregate demand and finite anchor supply candidates."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal

from yki.core.prefetch.frontier import AnchorSupplyPlan
from yki.db.types import FormSupplyDemandRecord

SupplyLane = Literal["demand", "anchor", "metadata"]


def normalize_utc_datetime(value: datetime) -> datetime:
    """Normalize legacy naive timestamps and aware ISO timestamps to UTC."""
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


@dataclass(frozen=True)
class SupplyWorkCandidate:
    candidate_key: str
    lane: SupplyLane
    pair_id: int
    urgency: int
    requested_at: datetime
    not_before: datetime | None = None
    learning_item_id: int | None = None
    learning_rank: int | None = None
    pair_lemma_id: int | None = None
    action: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "requested_at", normalize_utc_datetime(self.requested_at))
        if self.not_before is not None:
            object.__setattr__(
                self,
                "not_before",
                normalize_utc_datetime(self.not_before),
            )


def demand_candidates(
    demands: tuple[FormSupplyDemandRecord, ...],
    *,
    active_pair_ids: frozenset[int],
) -> tuple[SupplyWorkCandidate, ...]:
    """Expose desired demand for active pairs plus explicit item repair."""
    result = []
    for demand in demands:
        if not demand.desired or (
            demand.pair_id not in active_pair_ids and not demand.repair_requested
        ):
            continue
        result.append(
            SupplyWorkCandidate(
                candidate_key=f"demand:{demand.id}",
                lane="demand",
                pair_id=demand.pair_id,
                urgency=demand.urgency,
                requested_at=datetime.fromisoformat(demand.first_requested_at),
                not_before=(
                    datetime.fromisoformat(demand.not_before)
                    if demand.not_before is not None
                    else None
                ),
                learning_item_id=demand.learning_item_id,
                action="generate_card_content",
            )
        )
    return tuple(result)


def anchor_candidate(
    plan: AnchorSupplyPlan,
    *,
    active_pair_ids: frozenset[int],
    requested_at: datetime,
) -> SupplyWorkCandidate | None:
    if plan.pair_id not in active_pair_ids or plan.action is None or plan.learning_rank is None:
        return None
    return SupplyWorkCandidate(
        candidate_key=f"anchor:{plan.pair_id}:{plan.learning_rank}:{plan.action}",
        lane="anchor",
        pair_id=plan.pair_id,
        urgency=plan.target_rank - plan.learning_rank + 1,
        requested_at=requested_at,
        learning_rank=plan.learning_rank,
        pair_lemma_id=plan.pair_lemma_id,
        action=plan.action,
    )
