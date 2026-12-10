"""Integration tests for stable version repair and emergency quarantine."""

from __future__ import annotations

from tests.supply_support import (
    FakeSupplyGenerator,
    FakeSupplyValidator,
    create_card_work,
    prepared_supply_target,
    supply_repos,
)
from yki.core.prefetch.repair import InventoryRepairService
from yki.core.prefetch.supply_executor import StableSequentialSupplyExecutor
from yki.core.prefetch.supply_work import SupplyCardWorkDriver
from yki.defaults import DEFAULT_CONTENT_POLICY_VERSION


def _executor(repos, *, label: str, issues: list[str] | None = None):
    return StableSequentialSupplyExecutor(
        store=repos.store,
        shared=repos.shared,
        generator=FakeSupplyGenerator(label=label),
        validator=FakeSupplyValidator(issues=issues or []),
        provider="fake",
    )


async def _seed_active(repos):
    target = await prepared_supply_target(repos.shared)
    acquired = await create_card_work(repos.store, target)
    result = await SupplyCardWorkDriver(repos.store).drive(
        acquired.row.id,
        lease_owner="worker:test",
        executor=_executor(repos, label="original"),
        ownership_granted=True,
    )
    assert result.status == "saved"
    return target, result.saved_card_version_id


async def test_normal_repair_keeps_old_active_until_validated_swap(tmp_path):
    repos = supply_repos(tmp_path)
    try:
        target, old_version = await _seed_active(repos)
        observed_active: list[int | None] = []

        async def hook(step, work):
            if step == "candidate_saved":
                observed_active.append(
                    await repos.shared.get_active_card_version_id(work.learning_item_id)
                )

        executor = _executor(repos, label="replacement")
        executor._finalization_hook = hook
        repair = InventoryRepairService(
            store=repos.store,
            shared=repos.shared,
            executor=executor,
        )

        result = await repair.repair(target.learning_item_id)

        assert result.status == "saved"
        work = await repos.store.get_supply_card_work(result.work_id)
        assert work is not None
        assert work.content_policy_version == DEFAULT_CONTENT_POLICY_VERSION
        assert observed_active == [old_version]
        assert result.card_version_id != old_version
        run = (await repos.store.list_supply_runs())[-1]
        assert (run.run_kind, run.status, run.finished_at is not None) == (
            "inventory_repair",
            "completed",
            True,
        )
        card = (await repos.shared.hydrate_items([target.learning_item_id]))[
            target.learning_item_id
        ]
        assert card.card_version_id == result.card_version_id
        assert card.content.phrase_fi == "replacement!"
    finally:
        await repos.close()


async def test_rejected_repair_preserves_old_active_version(tmp_path):
    repos = supply_repos(tmp_path)
    try:
        target, old_version = await _seed_active(repos)
        repair = InventoryRepairService(
            store=repos.store,
            shared=repos.shared,
            executor=_executor(repos, label="bad", issues=["quality gate rejected"]),
        )

        result = await repair.repair(target.learning_item_id)

        assert result.status == "quality_rejected"
        run = (await repos.store.list_supply_runs())[-1]
        assert (run.run_kind, run.status, run.finished_at is not None) == (
            "inventory_repair",
            "failed",
            True,
        )
        assert (
            await repos.shared.get_active_card_version_id(target.learning_item_id) == old_version
        )
    finally:
        await repos.close()


async def test_emergency_quarantine_lowers_frontier_then_repair_restores_it(tmp_path):
    repos = supply_repos(tmp_path)
    try:
        target, _old_version = await _seed_active(repos)
        state = await repos.shared.get_pair_supply_state(target.pair_id)
        assert state.ready_anchor_frontier == 1
        repair = InventoryRepairService(
            store=repos.store,
            shared=repos.shared,
            executor=_executor(repos, label="safe"),
        )

        assert await repair.quarantine(target.learning_item_id) is True
        assert (
            await repos.shared.get_pair_supply_state(target.pair_id)
        ).ready_anchor_frontier == 0
        assert await repos.shared.hydrate_items([target.learning_item_id]) == {}

        result = await repair.repair(target.learning_item_id)

        assert result.status == "saved"
        assert (
            await repos.shared.get_pair_supply_state(target.pair_id)
        ).ready_anchor_frontier == 1
    finally:
        await repos.close()


async def test_repair_does_not_bypass_a_foreign_live_card_lease(tmp_path):
    repos = supply_repos(tmp_path)
    target = await prepared_supply_target(repos.shared)
    foreign = await create_card_work(
        repos.store,
        target,
        lease_owner="foreign:card",
    )
    generator = FakeSupplyGenerator(label="must-not-run")
    repair = InventoryRepairService(
        store=repos.store,
        shared=repos.shared,
        executor=StableSequentialSupplyExecutor(
            store=repos.store,
            shared=repos.shared,
            generator=generator,
            validator=FakeSupplyValidator(),
            provider="fake",
        ),
    )
    try:
        result = await repair.repair(target.learning_item_id)

        assert result.status == "in_progress"
        assert result.work_id == foreign.row.id
        assert generator.calls == 0
        current = await repos.store.get_supply_card_work(foreign.row.id)
        assert current is not None
        assert (current.status, current.lease_owner) == ("reserved", "foreign:card")
    finally:
        await repos.close()


async def test_default_repair_owner_does_not_reuse_legacy_static_namespace(tmp_path):
    repos = supply_repos(tmp_path)
    target = await prepared_supply_target(repos.shared)
    second_generator = FakeSupplyGenerator(label="must-not-run")
    second = InventoryRepairService(
        store=repos.store,
        shared=repos.shared,
        executor=StableSequentialSupplyExecutor(
            store=repos.store,
            shared=repos.shared,
            generator=second_generator,
            validator=FakeSupplyValidator(),
            provider="fake",
        ),
    )
    foreign = await create_card_work(
        repos.store,
        target,
        lease_owner=f"repair:local:card-{target.learning_item_id}",
    )
    try:
        result = await second.repair(target.learning_item_id)

        assert result.status == "in_progress"
        assert result.work_id == foreign.row.id
        assert second_generator.calls == 0
    finally:
        await repos.close()
