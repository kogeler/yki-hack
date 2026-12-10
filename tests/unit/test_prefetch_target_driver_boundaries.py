"""Drive-boundary tests for stable-ID supply card work."""

from __future__ import annotations

import asyncio

import pytest

from tests.supply_support import (
    FakeSupplyGenerator,
    FakeSupplyValidator,
    create_card_work,
    prepared_supply_target,
    supply_repos,
)
from yki.core.prefetch.supply_executor import StableSequentialSupplyExecutor
from yki.core.prefetch.supply_work import SupplyCardDriveGoal, SupplyCardWorkDriver


async def _stack(tmp_path, *, issues=None, generator=None, hook=None):
    repos = supply_repos(tmp_path)
    target = await prepared_supply_target(repos.shared)
    acquired = await create_card_work(repos.store, target)
    generator = generator or FakeSupplyGenerator()
    validator = FakeSupplyValidator(issues=list(issues or []))
    executor = StableSequentialSupplyExecutor(
        store=repos.store,
        shared=repos.shared,
        generator=generator,
        validator=validator,
        provider="fake",
        finalization_hook=hook,
    )
    return repos, target, acquired, generator, validator, executor


async def test_goal_evaluated_stops_at_accepted(tmp_path):
    repos, _, acquired, generator, validator, executor = await _stack(tmp_path)
    try:
        result = await SupplyCardWorkDriver(repos.store).drive(
            acquired.row.id,
            lease_owner="worker:test",
            executor=executor,
            ownership_granted=True,
            goal=SupplyCardDriveGoal.EVALUATED,
        )
        assert result.status == "accepted"
        assert result.saved_card_version_id is None
        assert (generator.calls, validator.calls) == (1, 1)
    finally:
        await repos.close()


async def test_goal_terminal_finalizes_publishes_and_advances_frontier(tmp_path):
    repos, target, acquired, generator, _, executor = await _stack(tmp_path)
    try:
        result = await SupplyCardWorkDriver(repos.store).drive(
            acquired.row.id,
            lease_owner="worker:test",
            executor=executor,
            ownership_granted=True,
        )
        assert result.saved is True
        assert result.saved_card_version_id is not None
        assert generator.calls == 1
        pair_state = await repos.shared.get_pair_supply_state(target.pair_id)
        assert pair_state.ready_anchor_frontier == 1
        hydrated = await repos.shared.hydrate_items([target.learning_item_id])
        assert hydrated[target.learning_item_id].card_version_id == result.saved_card_version_id
    finally:
        await repos.close()


async def test_evaluated_then_terminal_reuses_checkpoints_without_generation(tmp_path):
    repos, _, acquired, generator, _, executor = await _stack(tmp_path)
    driver = SupplyCardWorkDriver(repos.store)
    try:
        first = await driver.drive(
            acquired.row.id,
            lease_owner="worker:test",
            executor=executor,
            ownership_granted=True,
            goal=SupplyCardDriveGoal.EVALUATED,
        )
        second = await driver.drive(
            acquired.row.id,
            lease_owner="worker:test",
            executor=executor,
            ownership_granted=True,
        )
        assert first.status == "accepted"
        assert second.saved is True
        assert generator.calls == 1
    finally:
        await repos.close()


async def test_terminal_quality_reject_never_finalizes(tmp_path):
    repos, target, acquired, _, _, executor = await _stack(
        tmp_path,
        issues=["unnatural dialogue"],
    )
    try:
        result = await SupplyCardWorkDriver(repos.store).drive(
            acquired.row.id,
            lease_owner="worker:test",
            executor=executor,
            ownership_granted=True,
        )
        assert result.status == "quality_rejected"
        assert await repos.shared.get_active_card_version_id(target.learning_item_id) is None
    finally:
        await repos.close()


async def test_cancelled_generation_preserves_recoverable_domain_state(tmp_path):
    class CancelGenerator:
        async def __call__(self, target, work):
            raise asyncio.CancelledError

    repos, _, acquired, _, _, executor = await _stack(
        tmp_path,
        generator=CancelGenerator(),
    )
    try:
        with pytest.raises(asyncio.CancelledError):
            await SupplyCardWorkDriver(repos.store).drive(
                acquired.row.id,
                lease_owner="worker:test",
                executor=executor,
                ownership_granted=True,
            )
        row = await repos.store.get_supply_card_work(acquired.row.id)
        assert row.status == "unit_generating"
        assert row.finished_at is None
    finally:
        await repos.close()
