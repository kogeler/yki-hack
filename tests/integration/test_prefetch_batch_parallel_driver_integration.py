"""Integration tests for the bounded global shared-supply worker pool."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

from yki.core.models import Mode
from yki.core.prefetch.demand import DemandForwardingResult
from yki.core.prefetch.service import SharedSupplyService
from yki.core.prefetch.supply_planner import SupplyWorkCandidate
from yki.db.manager import DBManager
from yki.db.service_repo import ServiceRepo
from yki.db.shared_inventory_repo import SharedInventoryRepo

NOW = datetime(2026, 8, 23, 13, 0, tzinfo=timezone.utc)


class NoopRecovery:
    async def recover_once(self):
        return None


class PreservePairsForwarder:
    async def forward_pending_outboxes(self, *, now):
        _ = now
        return DemandForwardingResult(0, 0)

    async def reconcile_all_managed_users(self, *, now):
        _ = now
        return DemandForwardingResult(0, 0)


async def _no_candidates(active, now):
    _ = (active, now)
    return ()


def _metadata_candidates(pair_id: int, count: int):
    async def load(active, now):
        assert pair_id in active
        return tuple(
            SupplyWorkCandidate(
                candidate_key=f"metadata:{pair_id}:{index}",
                lane="metadata",
                pair_id=pair_id,
                urgency=count - index,
                requested_at=now,
                action="resolve_metadata",
            )
            for index in range(count)
        )

    return load


async def _service(tmp_path, *, executor, worker_count: int, candidate_count: int):
    store = ServiceRepo(tmp_path / "service.sqlite")
    shared = SharedInventoryRepo(tmp_path / "shared.sqlite")
    manager = DBManager(tmp_path / "users")
    pair = await shared.ensure_learning_pair(
        topic_id="topic.workers",
        mode=Mode.YKI,
        cefr_level="A1",
    )
    await shared.replace_active_learning_pairs({pair.id: 1})
    service = SharedSupplyService(
        store=store,
        shared_inventory=shared,
        db_manager=manager,
        candidate_executor=executor,
        recovery=NoopRecovery(),
        demand_forwarder=PreservePairsForwarder(),  # type: ignore[arg-type]
        anchor_candidate_loader=_no_candidates,
        metadata_candidate_loader=_metadata_candidates(pair.id, candidate_count),
        worker_count=worker_count,
        pair_batch_cap=max(1, candidate_count),
        poll_interval_sec=0.01,
        now=lambda: NOW,
    )
    return service, shared, manager


async def test_worker_pool_never_exceeds_configured_concurrency(tmp_path):
    active = 0
    maximum = 0
    started = asyncio.Event()
    release = asyncio.Event()
    completed: set[str] = set()

    async def execute(candidate):
        nonlocal active, maximum
        active += 1
        maximum = max(maximum, active)
        if maximum == 2:
            started.set()
        await release.wait()
        completed.add(candidate.candidate_key)
        active -= 1

    service, shared, manager = await _service(
        tmp_path,
        executor=execute,
        worker_count=2,
        candidate_count=5,
    )
    try:
        await service.start()
        await asyncio.wait_for(started.wait(), timeout=5)
        await asyncio.sleep(0.05)
        assert maximum == 2
        release.set()
        for _ in range(100):
            if len(completed) == 5:
                break
            await asyncio.sleep(0.01)
        assert len(completed) == 5
    finally:
        release.set()
        await service.close()
        await shared.close()
        await manager.close_all()


async def test_failed_candidate_does_not_cancel_sibling_workers(tmp_path):
    completed: set[str] = set()
    failed_attempts = 0

    async def execute(candidate):
        nonlocal failed_attempts
        if candidate.candidate_key.endswith(":0"):
            failed_attempts += 1
            raise RuntimeError("poisoned candidate")
        completed.add(candidate.candidate_key)

    service, shared, manager = await _service(
        tmp_path,
        executor=execute,
        worker_count=3,
        candidate_count=3,
    )
    try:
        await service.start()
        for _ in range(100):
            if len(completed) == 2:
                break
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)
        assert completed == {"metadata:1:1", "metadata:1:2"}
        assert failed_attempts == 1
        assert not service.closing
    finally:
        await service.close()
        await shared.close()
        await manager.close_all()


async def test_queued_candidate_identity_is_deduplicated_before_execution(tmp_path):
    release = asyncio.Event()
    calls: list[str] = []

    async def execute(candidate):
        calls.append(candidate.candidate_key)
        await release.wait()

    service, shared, manager = await _service(
        tmp_path,
        executor=execute,
        worker_count=1,
        candidate_count=1,
    )
    try:
        await service.start()
        for _ in range(100):
            if calls:
                break
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)
        assert calls == ["metadata:1:0"]
    finally:
        release.set()
        await service.close()
        await shared.close()
        await manager.close_all()
