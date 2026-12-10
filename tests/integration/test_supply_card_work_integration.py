"""Integration tests for stable sequential supply-card work and finalization."""

from __future__ import annotations

import asyncio

from tests.supply_support import (
    FakeSupplyGenerator,
    FakeSupplyValidator,
    create_card_work,
    prepared_supply_target,
    supply_repos,
)
from yki.core.prefetch.supply_executor import StableSequentialSupplyExecutor
from yki.core.prefetch.supply_work import (
    SupplyCardDriveGoal,
    SupplyCardWorkDriver,
)
from yki.db.service_repo import ServiceRepo


async def test_full_stable_sequential_lifecycle_to_active_inventory(tmp_path):
    repos = supply_repos(tmp_path)
    target = await prepared_supply_target(repos.shared)
    acquired = await create_card_work(repos.store, target)
    generator = FakeSupplyGenerator()
    executor = StableSequentialSupplyExecutor(
        store=repos.store,
        shared=repos.shared,
        generator=generator,
        validator=FakeSupplyValidator(),
        provider="fake",
    )
    try:
        result = await SupplyCardWorkDriver(repos.store).drive(
            acquired.row.id,
            lease_owner="worker:test",
            executor=executor,
            ownership_granted=True,
        )
        assert result.status == "saved"
        assert generator.calls == 1
        card = (await repos.shared.hydrate_items([target.learning_item_id]))[
            target.learning_item_id
        ]
        assert card.learning_item_id == target.learning_item_id
        assert card.card_version_id == result.saved_card_version_id
        assert card.pair_id == target.pair_id
    finally:
        await repos.close()


async def test_cross_process_reservation_converges_on_one_numeric_work(tmp_path):
    repos = supply_repos(tmp_path)
    second = ServiceRepo(tmp_path / "service.sqlite")
    target = await prepared_supply_target(repos.shared)
    run_id = await repos.store.create_supply_run(
        run_kind="supply_round",
        pair_id=target.pair_id,
        lane=target.lane,
        stage="card",
        status="running",
    )
    kwargs = dict(
        owner_run_id=run_id,
        pair_id=target.pair_id,
        pair_lemma_id=target.pair_lemma_id,
        lexeme_id=target.lexeme_id,
        lexeme_form_id=target.lexeme_form_id,
        learning_item_id=target.learning_item_id,
        lane=target.lane,
        pair_rank=target.pair_rank,
        content_policy_version=target.content_policy_version,
        projection_signature=target.projection_signature,
    )
    try:
        left, right = await asyncio.gather(
            repos.store.acquire_supply_card_work(**kwargs),
            second.acquire_supply_card_work(**kwargs),
        )
        assert left.row.id == right.row.id
        assert sum(result.created for result in (left, right)) == 1
    finally:
        await second.close()
        await repos.close()


async def test_generation_and_validation_checkpoints_survive_repository_restart(tmp_path):
    repos = supply_repos(tmp_path)
    target = await prepared_supply_target(repos.shared)
    acquired = await create_card_work(repos.store, target)
    generator = FakeSupplyGenerator()
    executor = StableSequentialSupplyExecutor(
        store=repos.store,
        shared=repos.shared,
        generator=generator,
        validator=FakeSupplyValidator(),
        provider="fake",
    )
    driver = SupplyCardWorkDriver(repos.store)
    try:
        evaluated = await driver.drive(
            acquired.row.id,
            lease_owner="worker:test",
            executor=executor,
            ownership_granted=True,
            goal=SupplyCardDriveGoal.EVALUATED,
        )
        assert evaluated.status == "accepted"
        await repos.store.close()

        restarted_store = ServiceRepo(tmp_path / "service.sqlite")
        restarted_executor = StableSequentialSupplyExecutor(
            store=restarted_store,
            shared=repos.shared,
            generator=generator,
            validator=FakeSupplyValidator(),
            provider="fake",
        )
        saved = await SupplyCardWorkDriver(restarted_store).drive(
            acquired.row.id,
            lease_owner="worker:test",
            executor=restarted_executor,
            ownership_granted=True,
        )
        assert saved.status == "saved"
        assert generator.calls == 1
        repos.store = restarted_store
    finally:
        await repos.close()


async def test_mismatched_numeric_identity_fails_without_content_activation(tmp_path):
    repos = supply_repos(tmp_path)
    target = await prepared_supply_target(repos.shared)
    acquired = await repos.store.acquire_supply_card_work(
        owner_run_id=await repos.store.create_supply_run(
            run_kind="supply_round",
            pair_id=target.pair_id,
            lane=target.lane,
            stage="card",
            status="running",
        ),
        pair_id=target.pair_id,
        pair_lemma_id=target.pair_lemma_id,
        lexeme_id=target.lexeme_id,
        lexeme_form_id=target.lexeme_form_id,
        learning_item_id=target.learning_item_id + 999,
        lane=target.lane,
        pair_rank=target.pair_rank,
        content_policy_version=target.content_policy_version,
        projection_signature=target.projection_signature,
        lease_owner="worker:test",
    )
    executor = StableSequentialSupplyExecutor(
        store=repos.store,
        shared=repos.shared,
        generator=FakeSupplyGenerator(),
        validator=FakeSupplyValidator(),
        provider="fake",
    )
    try:
        result = await SupplyCardWorkDriver(repos.store).drive(
            acquired.row.id,
            lease_owner="worker:test",
            executor=executor,
            ownership_granted=True,
        )
        assert result.status == "failed"
        assert "stable supply target" in result.error_text
        assert await repos.shared.get_active_card_version_id(target.learning_item_id) is None
    finally:
        await repos.close()


async def test_parent_run_is_not_completed_at_evaluated_boundary(tmp_path):
    repos = supply_repos(tmp_path)
    target = await prepared_supply_target(repos.shared)
    acquired = await create_card_work(repos.store, target)
    executor = StableSequentialSupplyExecutor(
        store=repos.store,
        shared=repos.shared,
        generator=FakeSupplyGenerator(),
        validator=FakeSupplyValidator(),
        provider="fake",
    )
    try:
        await SupplyCardWorkDriver(repos.store).drive(
            acquired.row.id,
            lease_owner="worker:test",
            executor=executor,
            ownership_granted=True,
            goal=SupplyCardDriveGoal.EVALUATED,
        )
        run = await repos.store.get_supply_run(acquired.row.owner_run_id)
        assert run.status == "running"
        assert run.finished_at is None
    finally:
        await repos.close()


async def test_late_exception_cannot_fail_work_after_lease_takeover(tmp_path):
    repos = supply_repos(tmp_path)
    target = await prepared_supply_target(repos.shared)
    acquired = await create_card_work(repos.store, target, lease_owner="worker:old")
    entered = asyncio.Event()
    release = asyncio.Event()

    class RaisingExecutor:
        async def recover_ready_card_version(self, work):
            return None

        async def execute_generate(self, work):
            entered.set()
            await release.wait()
            raise RuntimeError("late old-owner failure")

        async def execute_validate(self, work):  # pragma: no cover - unreachable
            raise AssertionError

        async def execute_finalize(self, work):  # pragma: no cover - unreachable
            raise AssertionError

    try:
        task = asyncio.create_task(
            SupplyCardWorkDriver(repos.store).drive(
                acquired.row.id,
                lease_owner="worker:old",
                executor=RaisingExecutor(),
                ownership_granted=True,
            )
        )
        await entered.wait()
        current = await repos.store.get_supply_card_work(acquired.row.id)
        assert current is not None and current.status == "unit_generating"
        assert await repos.store.claim_supply_card_work_lease(
            current.id,
            expected_version=current.state_version,
            lease_owner="worker:new",
            now="9999-12-31 23:59:59",
        )
        release.set()
        result = await task

        assert result.status == "unit_generating"
        after = await repos.store.get_supply_card_work(current.id)
        assert after is not None
        assert after.lease_owner == "worker:new"
        assert after.error_text == ""
    finally:
        await repos.close()
