"""Integration tests for canonical shared-supply startup and active pairs."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

from yki.core.models import Mode
from yki.core.prefetch.demand import DemandForwardingResult
from yki.core.prefetch.service import SharedSupplyService
from yki.db.manager import DBManager
from yki.db.repo import UserRepo
from yki.db.service_repo import ServiceRepo
from yki.db.shared_inventory_repo import SharedInventoryRepo

NOW = datetime(2026, 8, 23, 13, 0, tzinfo=timezone.utc)


class OrderedRecovery:
    def __init__(self, order: list[str]) -> None:
        self.order = order

    async def recover_once(self):
        self.order.append("recover")


class OrderedForwarder:
    def __init__(self, order: list[str], shared: SharedInventoryRepo, pair_id: int):
        self.order = order
        self.shared = shared
        self.pair_id = pair_id

    async def forward_pending_outboxes(self, *, now):
        _ = now
        self.order.append("forward")
        return DemandForwardingResult(0, 0)

    async def reconcile_all_managed_users(self, *, now):
        _ = now
        self.order.append("reconcile")
        await self.shared.replace_active_learning_pairs({self.pair_id: 1})
        return DemandForwardingResult(0, 0, reconciled_users=1, active_pairs=1)


async def _repos(tmp_path):
    return (
        ServiceRepo(tmp_path / "service.sqlite"),
        SharedInventoryRepo(tmp_path / "shared.sqlite"),
        DBManager(tmp_path / "users"),
    )


async def test_startup_orders_schema_recovery_reconcile_then_dispatch(tmp_path):
    store, shared, db_manager = await _repos(tmp_path)
    pair = await shared.ensure_learning_pair(
        topic_id="topic.active",
        mode=Mode.YKI,
        cefr_level="A1",
    )
    order: list[str] = []
    executed = []

    async def execute(candidate):
        order.append("dispatch")
        executed.append(candidate)

    service = SharedSupplyService(
        store=store,
        shared_inventory=shared,
        db_manager=db_manager,
        recovery=OrderedRecovery(order),
        demand_forwarder=OrderedForwarder(order, shared, pair.id),  # type: ignore[arg-type]
        candidate_executor=execute,
        worker_count=1,
        poll_interval_sec=0.01,
        now=lambda: NOW,
    )
    try:
        await service.start()
        for _ in range(100):
            if executed:
                break
            await asyncio.sleep(0.01)
        assert order[:3] == ["recover", "forward", "reconcile"]
        assert order[3] == "dispatch"
        assert executed[0].lane == "anchor"
        assert executed[0].learning_rank == 1
    finally:
        await service.close()
        await shared.close()
        await db_manager.close_all()


async def test_real_full_disk_reconcile_derives_active_pair_without_pair_task(tmp_path):
    store, shared, db_manager = await _repos(tmp_path)
    pair = await shared.ensure_learning_pair(
        topic_id="topic.active",
        mode=Mode.YKI,
        cefr_level="A1",
    )
    db = await db_manager.get_db(42)
    user = UserRepo(db)
    await user.set_mode(Mode.YKI)
    await user.set_topics(["topic.active"])
    await user.set_generation_quota_enabled(False)
    service = SharedSupplyService(
        store=store,
        shared_inventory=shared,
        db_manager=db_manager,
        candidate_executor=lambda candidate: None,
        recovery=OrderedRecovery([]),
        worker_count=2,
        now=lambda: NOW,
    )
    try:
        await service.reconcile()
        assert await shared.list_active_learning_pair_ids() == (pair.id,)
        assert service._tasks == {}
        service.wake()
        assert service._tasks == {}
    finally:
        await service.close()
        await shared.close()
        await db_manager.close_all()


async def test_start_creates_exactly_one_dispatcher_and_bounded_workers(tmp_path):
    store, shared, db_manager = await _repos(tmp_path)
    order: list[str] = []
    service = SharedSupplyService(
        store=store,
        shared_inventory=shared,
        db_manager=db_manager,
        candidate_executor=lambda candidate: None,
        recovery=OrderedRecovery(order),
        worker_count=3,
        poll_interval_sec=60,
        now=lambda: NOW,
    )
    try:
        await service.start()
        assert set(service._tasks) == {
            "dispatcher",
            "worker:0",
            "worker:1",
            "worker:2",
        }
        assert all("pair" not in task.get_name() for task in service._tasks.values())
    finally:
        await service.close()
        await shared.close()
        await db_manager.close_all()


async def test_deactivated_pair_is_not_dispatched_but_existing_work_survives(tmp_path):
    store, shared, db_manager = await _repos(tmp_path)
    pair = await shared.ensure_learning_pair(
        topic_id="topic.active",
        mode=Mode.YKI,
        cefr_level="A1",
    )
    await shared.replace_active_learning_pairs({pair.id: 1})
    service = SharedSupplyService(
        store=store,
        shared_inventory=shared,
        db_manager=db_manager,
        candidate_executor=lambda candidate: None,
        recovery=OrderedRecovery([]),
        worker_count=1,
        now=lambda: NOW,
    )
    try:
        before = await service.dispatch_once()
        assert before.candidates and before.pair_id == pair.id
        await shared.replace_active_learning_pairs({})
        after = await service.dispatch_once()
        assert after.candidates == ()
    finally:
        await service.close()
        await shared.close()
        await db_manager.close_all()
