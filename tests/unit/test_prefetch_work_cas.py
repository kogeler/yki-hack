"""CAS, lease, and signature tests for stable supply work drivers."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

import pytest

from tests.supply_support import (
    FakeSupplyGenerator,
    FakeSupplyValidator,
    create_card_work,
    prepared_supply_target,
    supply_repos,
)
import yki.core.prefetch.supply_work as supply_work_module
from yki.core.prefetch.supply_executor import StableSequentialSupplyExecutor
from yki.core.prefetch.supply_work import (
    SupplyRunLease,
    SupplyWorkRetryLater,
    PrerequisiteExecutionResult,
    SupplyCardWorkDriver,
    SupplyPrerequisiteWorkDriver,
)
from yki.db.service_repo import WorkAcquireDisposition


async def test_card_cas_loss_yields_without_failing_concurrent_state(tmp_path, monkeypatch):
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
    original = repos.store.claim_supply_card_work_transition
    raced = False

    async def lose_once(work_id, **kwargs):
        nonlocal raced
        if not raced:
            raced = True
            assert await original(work_id, **kwargs)
            return False
        return await original(work_id, **kwargs)

    monkeypatch.setattr(repos.store, "claim_supply_card_work_transition", lose_once)
    try:
        result = await SupplyCardWorkDriver(repos.store).drive(
            acquired.row.id,
            lease_owner="worker:test",
            executor=executor,
            ownership_granted=True,
        )
        assert result.status == "unit_generating"
        assert result.error_text == ""
    finally:
        await repos.close()


async def test_abandoned_card_lease_is_claimed_before_execution(tmp_path):
    repos = supply_repos(tmp_path)
    target = await prepared_supply_target(repos.shared)
    acquired = await create_card_work(repos.store, target, lease_owner="")
    try:
        reservation = await SupplyCardWorkDriver(repos.store).reserve(
            owner_run_id=acquired.row.owner_run_id,
            pair_id=target.pair_id,
            pair_lemma_id=target.pair_lemma_id,
            lexeme_id=target.lexeme_id,
            lexeme_form_id=target.lexeme_form_id,
            learning_item_id=target.learning_item_id,
            lane=target.lane,
            pair_rank=target.pair_rank,
            content_policy_version=target.content_policy_version,
            projection_signature=target.projection_signature,
            attempt_no=1,
            lease_owner="worker:recovery",
        )
        assert reservation.disposition == WorkAcquireDisposition.CLAIMED_ABANDONED_ACTIVE.value
        assert reservation.should_execute is True
        assert reservation.row.lease_owner == "worker:recovery"
    finally:
        await repos.close()


@dataclass
class _PrerequisiteExecutor:
    calls: int = 0

    async def execute_prerequisite(self, work):
        self.calls += 1
        return PrerequisiteExecutionResult(checkpoint_json='{"kind":"ready"}')


class _LeaseLossCardExecutor:
    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.cancelled = asyncio.Event()

    async def execute_generate(self, work):
        self.started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.cancelled.set()
            raise

    async def execute_validate(self, work):
        raise AssertionError("validation must not run after lease loss")

    async def recover_ready_card_version(self, work):
        raise AssertionError("finalization must not run after lease loss")

    async def execute_finalize(self, work):
        raise AssertionError("finalization must not run after lease loss")


async def test_card_heartbeat_loss_cancels_external_work_without_terminal_mutation(
    tmp_path, monkeypatch
):
    repos = supply_repos(tmp_path)
    target = await prepared_supply_target(repos.shared)
    acquired = await create_card_work(repos.store, target, lease_owner="worker:test")
    executor = _LeaseLossCardExecutor()
    heartbeat_calls = 0

    async def reject_heartbeat(work_id, lease_owner):
        nonlocal heartbeat_calls
        heartbeat_calls += 1
        return heartbeat_calls == 1

    monkeypatch.setattr(supply_work_module, "WORK_LEASE_HEARTBEAT_SEC", 0.01)
    monkeypatch.setattr(
        repos.store,
        "heartbeat_supply_card_work_lease",
        reject_heartbeat,
    )
    task = asyncio.create_task(
        SupplyCardWorkDriver(repos.store).drive(
            acquired.row.id,
            lease_owner="worker:test",
            executor=executor,
            ownership_granted=True,
        )
    )
    try:
        await asyncio.wait_for(executor.started.wait(), timeout=1)
        with pytest.raises(SupplyWorkRetryLater, match="supply card .* lost"):
            await asyncio.wait_for(task, timeout=1)
        assert executor.cancelled.is_set()
        work = await repos.store.get_supply_card_work(acquired.row.id)
        assert work.status == "unit_generating"
        assert work.finished_at is None
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await repos.close()


async def test_run_heartbeat_loss_cancels_guarded_operation(tmp_path, monkeypatch):
    repos = supply_repos(tmp_path)
    run_id = await repos.store.create_supply_run(
        run_kind="supply_round",
        pair_id=1,
        lane="anchor",
        work_key="anchor:1:1",
        stage="prepare",
        status="running",
    )
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def reject_heartbeat(run_id, owner):
        return False

    async def blocked_operation():
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    monkeypatch.setattr(supply_work_module, "LEASE_DURATION_SEC", 0.03)
    monkeypatch.setattr(repos.store, "heartbeat_run_lease", reject_heartbeat)
    lease = SupplyRunLease(repos.store, run_id=run_id, lease_owner="worker:run")
    try:
        assert await lease.acquire()
        guarded = asyncio.create_task(lease.guard(blocked_operation()))
        await asyncio.wait_for(started.wait(), timeout=1)
        with pytest.raises(SupplyWorkRetryLater, match="supply run .* lost"):
            await asyncio.wait_for(guarded, timeout=1)
        assert cancelled.is_set()
    finally:
        await lease.close()
        await repos.close()


async def test_prerequisite_signature_mismatch_starts_new_work(tmp_path):
    repos = supply_repos(tmp_path)
    run_id = await repos.store.create_supply_run(
        run_kind="metadata",
        pair_id=1,
        lane="metadata",
        stage="resolve",
        status="running",
    )
    driver = SupplyPrerequisiteWorkDriver(repos.store)
    executor = _PrerequisiteExecutor()
    try:
        first, disposition = await driver.acquire(
            owner_run_id=run_id,
            resource_kind="lexeme_metadata",
            lexeme_id=3,
            lexeme_form_id=None,
            catalog_content_signature="catalog-a",
            projection_signature="projection-a",
            policy_version="metadata-v1",
            lease_owner="worker:meta",
        )
        assert disposition == "created_new"
        ready = await driver.drive(
            first.id,
            lease_owner="worker:meta",
            executor=executor,
            ownership_granted=True,
        )
        assert ready.ready is True

        changed, disposition = await driver.acquire(
            owner_run_id=run_id,
            resource_kind="lexeme_metadata",
            lexeme_id=3,
            lexeme_form_id=None,
            catalog_content_signature="catalog-b",
            projection_signature="projection-a",
            policy_version="metadata-v1",
            lease_owner="worker:meta-2",
        )
        assert disposition == "created_new"
        assert changed.id != first.id
    finally:
        await repos.close()


async def test_terminal_card_completion_is_idempotent(tmp_path):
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
    driver = SupplyCardWorkDriver(repos.store)
    try:
        first = await driver.drive(
            acquired.row.id,
            lease_owner="worker:test",
            executor=executor,
            ownership_granted=True,
        )
        replay = await driver.drive(
            acquired.row.id,
            lease_owner="worker:test",
            executor=executor,
        )
        assert replay == first
    finally:
        await repos.close()
