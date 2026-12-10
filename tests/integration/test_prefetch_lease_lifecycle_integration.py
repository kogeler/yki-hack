"""Integration tests for stable supply work lease and CAS ownership."""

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
from yki.core.prefetch.supply_work import SupplyCardWorkDriver
from yki.db.service_repo import ServiceRepo


class BlockingGenerator(FakeSupplyGenerator):
    def __init__(self) -> None:
        super().__init__()
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def __call__(self, target, work):
        self.started.set()
        await self.release.wait()
        return await super().__call__(target, work)


def _executor(store, shared, generator):
    return StableSequentialSupplyExecutor(
        store=store,
        shared=shared,
        generator=generator,
        validator=FakeSupplyValidator(),
        provider="fake",
    )


async def test_foreign_live_lease_prevents_external_generation(tmp_path):
    repos = supply_repos(tmp_path)
    target = await prepared_supply_target(repos.shared)
    acquired = await create_card_work(
        repos.store,
        target,
        lease_owner="foreign:worker",
    )
    generator = FakeSupplyGenerator()
    try:
        result = await SupplyCardWorkDriver(repos.store).drive(
            acquired.row.id,
            lease_owner="local:worker",
            executor=_executor(repos.store, repos.shared, generator),
        )
        assert result.status == "reserved"
        assert generator.calls == 0
    finally:
        await repos.close()


async def test_stale_reservation_grant_cannot_override_new_lease_owner(tmp_path):
    repos = supply_repos(tmp_path)
    target = await prepared_supply_target(repos.shared)
    acquired = await create_card_work(
        repos.store,
        target,
        lease_owner="process-old:card",
    )
    generator = FakeSupplyGenerator()
    try:
        assert await repos.store.release_supply_work_leases("process-old") == 1
        assert await repos.store.claim_supply_card_work_lease(
            acquired.row.id,
            expected_version=acquired.row.state_version,
            lease_owner="process-new:card",
        )

        result = await SupplyCardWorkDriver(repos.store).drive(
            acquired.row.id,
            lease_owner="process-old:card",
            executor=_executor(repos.store, repos.shared, generator),
            ownership_granted=True,
        )
        assert result.status == "reserved"
        assert generator.calls == 0
        current = await repos.store.get_supply_card_work(acquired.row.id)
        assert current.lease_owner == "process-new:card"
    finally:
        await repos.close()


async def test_released_owner_namespace_allows_immediate_restart_claim(tmp_path):
    repos = supply_repos(tmp_path)
    target = await prepared_supply_target(repos.shared)
    acquired = await create_card_work(
        repos.store,
        target,
        lease_owner="process-a:card-1",
    )
    try:
        assert await repos.store.release_supply_work_leases("process-a") == 1
        result = await SupplyCardWorkDriver(repos.store).drive(
            acquired.row.id,
            lease_owner="process-b:card-1",
            executor=_executor(
                repos.store,
                repos.shared,
                FakeSupplyGenerator(),
            ),
        )
        assert result.status == "saved"
    finally:
        await repos.close()


async def test_two_repository_instances_execute_one_external_generation(tmp_path):
    repos = supply_repos(tmp_path)
    second_store = ServiceRepo(tmp_path / "service.sqlite")
    target = await prepared_supply_target(repos.shared)
    acquired = await create_card_work(repos.store, target, lease_owner="")
    generator = BlockingGenerator()
    first_driver = SupplyCardWorkDriver(repos.store)
    second_driver = SupplyCardWorkDriver(second_store)
    first_task = asyncio.create_task(
        first_driver.drive(
            acquired.row.id,
            lease_owner="process-a:card",
            executor=_executor(repos.store, repos.shared, generator),
        )
    )
    try:
        await asyncio.wait_for(generator.started.wait(), timeout=5)
        second = await second_driver.drive(
            acquired.row.id,
            lease_owner="process-b:card",
            executor=_executor(second_store, repos.shared, generator),
        )
        assert second.status in {"reserved", "unit_generating"}
        assert generator.calls == 0
        generator.release.set()
        first = await asyncio.wait_for(first_task, timeout=5)
        assert first.status == "saved"
        assert generator.calls == 1
    finally:
        generator.release.set()
        await asyncio.gather(first_task, return_exceptions=True)
        await second_store.close()
        await repos.close()


async def test_card_heartbeat_extends_only_matching_owner_lease(tmp_path):
    repos = supply_repos(tmp_path)
    target = await prepared_supply_target(repos.shared)
    acquired = await create_card_work(
        repos.store,
        target,
        lease_owner="process-a:card",
    )
    before = acquired.row.lease_expires_at
    try:
        assert (
            await repos.store.heartbeat_supply_card_work_lease(
                acquired.row.id,
                "other:card",
            )
            is False
        )
        assert (
            await repos.store.heartbeat_supply_card_work_lease(
                acquired.row.id,
                "process-a:card",
            )
            is True
        )
        after = await repos.store.get_supply_card_work(acquired.row.id)
        assert after.lease_owner == "process-a:card"
        assert after.lease_expires_at is not None
        assert after.lease_expires_at >= before
    finally:
        await repos.close()
