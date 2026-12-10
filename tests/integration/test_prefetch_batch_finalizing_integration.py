"""Integration tests for batch-backed stable content finalization."""

from __future__ import annotations

import pytest

from tests.supply_support import (
    FakeSupplyBatchTransport,
    FakeSupplyGenerator,
    FakeSupplyValidator,
    create_card_work,
    prepared_supply_target,
    supply_repos,
)
from yki.core.prefetch.supply_batch import (
    BatchBackedSupplyExecutor,
    StableBatchGenerationCoordinator,
)
from yki.core.prefetch.supply_executor import StableSequentialSupplyExecutor
from yki.core.prefetch.supply_work import SupplyCardDriveGoal, SupplyCardWorkDriver
from yki.db.service_repo import ServiceRepo
from yki.db.shared_inventory_repo import SharedInventoryRepo


class SimulatedFinalizationCrash(BaseException):
    pass


def _executor(store, shared, transport, *, hook=None):
    return BatchBackedSupplyExecutor(
        batch=StableBatchGenerationCoordinator(store=store, transport=transport),
        downstream=StableSequentialSupplyExecutor(
            store=store,
            shared=shared,
            generator=FakeSupplyGenerator(),
            validator=FakeSupplyValidator(),
            provider="google",
            finalization_hook=hook,
        ),
    )


async def test_evaluated_batch_work_finalizes_from_checkpoints_without_provider_io(tmp_path):
    repos = supply_repos(tmp_path)
    target = await prepared_supply_target(repos.shared)
    acquired = await create_card_work(repos.store, target)
    transport = FakeSupplyBatchTransport()
    executor = _executor(repos.store, repos.shared, transport)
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
        counts = (transport.prepare_calls, transport.submit_calls, transport.resume_calls)
        saved = await driver.drive(
            acquired.row.id,
            lease_owner="worker:test",
            executor=executor,
            ownership_granted=True,
        )
        assert saved.status == "saved"
        assert counts == (
            transport.prepare_calls,
            transport.submit_calls,
            transport.resume_calls,
        )
    finally:
        await repos.close()


async def test_restart_after_content_activation_terminalizes_without_batch_or_llm(tmp_path):
    repos = supply_repos(tmp_path)
    target = await prepared_supply_target(repos.shared)
    acquired = await create_card_work(repos.store, target)
    first_transport = FakeSupplyBatchTransport()

    def crash(step, work):
        if step == "content_activated":
            raise SimulatedFinalizationCrash(work.id)

    with pytest.raises(SimulatedFinalizationCrash):
        await SupplyCardWorkDriver(repos.store).drive(
            acquired.row.id,
            lease_owner="worker:test",
            executor=_executor(
                repos.store,
                repos.shared,
                first_transport,
                hook=crash,
            ),
            ownership_granted=True,
        )
    await repos.store.release_supply_work_leases("worker")
    await repos.close()

    store = ServiceRepo(tmp_path / "service.sqlite")
    shared = SharedInventoryRepo(tmp_path / "shared.sqlite")
    no_call_transport = FakeSupplyBatchTransport()
    try:
        result = await SupplyCardWorkDriver(store).drive(
            acquired.row.id,
            lease_owner="restart:worker",
            executor=_executor(store, shared, no_call_transport),
        )
        assert result.status == "saved"
        assert (
            no_call_transport.prepare_calls,
            no_call_transport.submit_calls,
            no_call_transport.resume_calls,
        ) == (0, 0, 0)
        assert await shared.get_active_card_version_id(target.learning_item_id) == (
            result.saved_card_version_id
        )
        assert (await shared.get_pair_supply_state(target.pair_id)).ready_anchor_frontier == 1
    finally:
        await store.close()
        await shared.close()


async def test_finalization_satisfies_matching_form_demand_after_service_terminal(tmp_path):
    repos = supply_repos(tmp_path)
    target = await prepared_supply_target(repos.shared)
    await repos.store.upsert_form_supply_demand_source(
        pair_id=target.pair_id,
        learning_item_id=target.learning_item_id,
        requester_key="user:1",
        request_generation="session:1",
        source_key="form:1",
        urgency=10,
        lease_expires_at="9999-01-01T00:00:00+00:00",
    )
    acquired = await create_card_work(repos.store, target)
    observed_statuses: list[str] = []

    async def hook(step, work):
        observed_statuses.append((await repos.store.get_supply_card_work(work.id)).status)

    try:
        result = await SupplyCardWorkDriver(repos.store).drive(
            acquired.row.id,
            lease_owner="worker:test",
            executor=_executor(
                repos.store,
                repos.shared,
                FakeSupplyBatchTransport(),
                hook=hook,
            ),
            ownership_granted=True,
        )
        assert result.status == "saved"
        assert observed_statuses == ["finalizing", "finalizing", "finalizing"]
        demand = await repos.store.get_form_supply_demand(
            pair_id=target.pair_id,
            learning_item_id=target.learning_item_id,
        )
        assert demand.status == "satisfied"
        assert demand.satisfied_card_version_id == result.saved_card_version_id
    finally:
        await repos.close()
