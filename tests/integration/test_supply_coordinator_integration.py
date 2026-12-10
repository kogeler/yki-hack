"""Integration tests for durable supply dispatch and deactivation boundaries."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from yki.core.models import Mode
from yki.core.prefetch.dispatcher import DurableSupplyDispatcher
from yki.core.prefetch.supply_planner import SupplyWorkCandidate, demand_candidates
from yki.db.service_repo import ServiceRepo
from yki.db.shared_inventory_repo import SharedInventoryRepo

NOW = datetime(2026, 8, 23, 12, 0, tzinfo=timezone.utc)


def _candidate(lane: str, pair_id: int) -> SupplyWorkCandidate:
    return SupplyWorkCandidate(
        candidate_key=f"{lane}:{pair_id}",
        lane=lane,  # type: ignore[arg-type]
        pair_id=pair_id,
        urgency=1,
        requested_at=NOW,
    )


@pytest.fixture
async def repos(tmp_path):
    service = ServiceRepo(tmp_path / "service.sqlite")
    shared = SharedInventoryRepo(tmp_path / "shared.sqlite")
    yield service, shared
    await service.close()
    await shared.close()


async def test_persistent_exact_lane_cycle_and_pair_fairness(repos):
    service, _ = repos

    async def load(lane):
        return (_candidate(lane, 1), _candidate(lane, 2))

    dispatcher = DurableSupplyDispatcher(
        service_repo=service,
        candidate_loader=load,
        pair_batch_cap=1,
    )
    batches = [await dispatcher.dispatch_once(now=NOW) for _ in range(6)]
    assert [batch.lane for batch in batches] == [
        "demand",
        "demand",
        "demand",
        "anchor",
        "anchor",
        "metadata",
    ]
    assert [batch.pair_id for batch in batches[:3]] == [1, 2, 1]
    state = await service.get_supply_dispatch_state()
    assert (state.cycle_sequence, state.lane_cursor, state.state_version) == (6, 0, 6)
    demand_states = await service.list_pair_lane_states("demand")
    assert [(row.pair_id, row.service_count) for row in demand_states] == [(1, 2), (2, 1)]


async def test_pair_deactivation_stops_new_dispatch_but_keeps_existing_work(repos):
    service, shared = repos
    pair = await shared.ensure_learning_pair(
        topic_id="topic.active",
        mode=Mode.YKI,
        cefr_level="A1",
    )
    await shared.replace_active_learning_pairs({pair.id: 1})
    demand = await service.upsert_form_supply_demand_source(
        pair_id=pair.id,
        learning_item_id=55,
        requester_key="rq:one",
        request_generation="generation-1",
        source_key="source-1",
        urgency=4,
        lease_expires_at="2026-09-01T00:00:00+00:00",
        now=NOW.isoformat(),
    )
    active = frozenset(await shared.list_active_learning_pair_ids())
    candidates = demand_candidates((demand,), active_pair_ids=active)
    assert len(candidates) == 1

    acquired = await service.acquire_supply_card_work(
        owner_run_id=None,
        pair_id=pair.id,
        pair_lemma_id=2,
        lexeme_id=3,
        lexeme_form_id=4,
        learning_item_id=55,
        lane="demand",
        pair_rank=1,
        content_policy_version="content-v1",
        projection_signature="projection-v1",
    )
    assert acquired.row is not None

    await shared.replace_active_learning_pairs({})
    inactive = frozenset(await shared.list_active_learning_pair_ids())
    assert demand_candidates((demand,), active_pair_ids=inactive) == ()
    recoverable = await service.find_recoverable_supply_card_work(now="9999-12-31T23:59:59+00:00")
    assert [row.id for row in recoverable] == [acquired.row.id]
