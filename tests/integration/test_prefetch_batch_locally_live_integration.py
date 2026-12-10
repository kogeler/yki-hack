"""Integration tests for startup recovery and shutdown isolation."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone

from yki.core.models import Mode
from yki.core.prefetch.demand import DemandForwardingResult
from yki.core.prefetch.service import SharedSupplyService
from yki.core.prefetch.supply_planner import SupplyWorkCandidate
from yki.core.prefetch.supply_work import SupplyWorkRetryLater
from yki.db.manager import DBManager
from yki.db.service_repo import ServiceRepo
from yki.db.shared_inventory_repo import SharedInventoryRepo

NOW = datetime(2026, 8, 23, 13, 0, tzinfo=timezone.utc)


class NoopForwarder:
    async def forward_pending_outboxes(self, *, now):
        _ = now
        return DemandForwardingResult(0, 0)

    async def reconcile_all_managed_users(self, *, now):
        _ = now
        return DemandForwardingResult(0, 0)


async def _candidate_loader(pair_id: int, active, now):
    if pair_id not in active:
        return ()
    return (
        SupplyWorkCandidate(
            candidate_key=f"metadata:{pair_id}:one",
            lane="metadata",
            pair_id=pair_id,
            urgency=1,
            requested_at=now,
            action="resolve_metadata",
        ),
    )


async def _no_candidates(active, now):
    _ = (active, now)
    return ()


async def _resources(tmp_path):
    store = ServiceRepo(tmp_path / "service.sqlite")
    shared = SharedInventoryRepo(tmp_path / "shared.sqlite")
    manager = DBManager(tmp_path / "users")
    pair = await shared.ensure_learning_pair(
        topic_id="topic.recovery",
        mode=Mode.YKI,
        cefr_level="A1",
    )
    await shared.replace_active_learning_pairs({pair.id: 1})
    return store, shared, manager, pair.id


async def test_dispatch_waits_until_startup_recovery_and_reconcile_finish(tmp_path):
    store, shared, manager, pair_id = await _resources(tmp_path)
    recovery_started = asyncio.Event()
    release_recovery = asyncio.Event()
    order: list[str] = []

    class Recovery:
        async def recover_once(self):
            order.append("recovery_start")
            recovery_started.set()
            await release_recovery.wait()
            order.append("recovery_done")

    class Forwarder(NoopForwarder):
        async def forward_pending_outboxes(self, *, now):
            order.append("forward")
            return await super().forward_pending_outboxes(now=now)

        async def reconcile_all_managed_users(self, *, now):
            order.append("reconcile")
            return await super().reconcile_all_managed_users(now=now)

    async def execute(candidate):
        order.append(f"execute:{candidate.candidate_key}")

    service = SharedSupplyService(
        store=store,
        shared_inventory=shared,
        db_manager=manager,
        recovery=Recovery(),
        demand_forwarder=Forwarder(),  # type: ignore[arg-type]
        candidate_executor=execute,
        metadata_candidate_loader=lambda active, now: _candidate_loader(pair_id, active, now),
        worker_count=1,
        poll_interval_sec=0.01,
        now=lambda: NOW,
    )
    start_task = asyncio.create_task(service.start())
    try:
        await asyncio.wait_for(recovery_started.wait(), timeout=5)
        await asyncio.sleep(0.05)
        assert order == ["recovery_start"]
        assert service._tasks == {}
        release_recovery.set()
        await asyncio.wait_for(start_task, timeout=5)
        for _ in range(100):
            if any(entry.startswith("execute:") for entry in order):
                break
            await asyncio.sleep(0.01)
        assert order[:3] == ["recovery_start", "recovery_done", "forward"]
        assert order[3] == "reconcile"
        assert order[4].startswith("execute:")
    finally:
        release_recovery.set()
        await asyncio.gather(start_task, return_exceptions=True)
        await service.close()
        await shared.close()
        await manager.close_all()


async def test_start_is_idempotent_and_never_duplicates_dispatcher(tmp_path):
    store, shared, manager, _ = await _resources(tmp_path)

    class Recovery:
        calls = 0

        async def recover_once(self):
            self.calls += 1

    recovery = Recovery()
    service = SharedSupplyService(
        store=store,
        shared_inventory=shared,
        db_manager=manager,
        candidate_executor=lambda candidate: None,
        recovery=recovery,
        demand_forwarder=NoopForwarder(),  # type: ignore[arg-type]
        worker_count=2,
        poll_interval_sec=60,
        now=lambda: NOW,
    )
    try:
        await asyncio.gather(service.start(), service.start())
        assert recovery.calls == 1
        assert list(service._tasks).count("dispatcher") == 1
        assert len([key for key in service._tasks if key.startswith("worker:")]) == 2
    finally:
        await service.close()
        await shared.close()
        await manager.close_all()


async def test_retry_later_candidate_is_rate_limited_by_periodic_tick(tmp_path, caplog):
    store, shared, manager, pair_id = await _resources(tmp_path)
    first_attempt = asyncio.Event()
    calls = 0

    async def defer(candidate):
        nonlocal calls
        _ = candidate
        calls += 1
        first_attempt.set()
        raise SupplyWorkRetryLater("dependency is still in flight")

    service = SharedSupplyService(
        store=store,
        shared_inventory=shared,
        db_manager=manager,
        recovery=type("Recovery", (), {"recover_once": lambda self: asyncio.sleep(0)})(),
        demand_forwarder=NoopForwarder(),  # type: ignore[arg-type]
        candidate_executor=defer,
        anchor_candidate_loader=_no_candidates,
        metadata_candidate_loader=lambda active, now: _candidate_loader(pair_id, active, now),
        worker_count=1,
        poll_interval_sec=0.2,
        now=lambda: NOW,
    )
    try:
        with caplog.at_level(logging.INFO, logger="yki.core.prefetch.service"):
            await service.start()
            await asyncio.wait_for(first_attempt.wait(), timeout=5)
            await asyncio.sleep(0.05)
        assert calls == 1
        record = next(record for record in caplog.records if "supply_work " in record.message)
        payload = json.loads(record.message.split(" ", 1)[1])
        assert record.levelno == logging.INFO
        assert payload["outcome"] == "deferred"
        assert payload["retry_reason"] == "dependency is still in flight"
        assert payload["retry_delay_seconds"] == 60
        assert payload["retry_not_before"] == (NOW + timedelta(seconds=60)).isoformat()
    finally:
        await service.close()
        await shared.close()
        await manager.close_all()


async def test_shutdown_cancellation_does_not_start_another_claim(tmp_path, monkeypatch):
    import yki.core.prefetch.service as service_module

    monkeypatch.setattr(service_module, "DEFAULT_SUPPLY_CLOSE_TIMEOUT_SEC", 0.05)
    store, shared, manager, pair_id = await _resources(tmp_path)
    started = asyncio.Event()
    cancellation_seen = asyncio.Event()
    calls = 0

    async def execute(candidate):
        nonlocal calls
        _ = candidate
        calls += 1
        started.set()
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            cancellation_seen.set()
            raise

    service = SharedSupplyService(
        store=store,
        shared_inventory=shared,
        db_manager=manager,
        recovery=type("Recovery", (), {"recover_once": lambda self: asyncio.sleep(0)})(),
        demand_forwarder=NoopForwarder(),  # type: ignore[arg-type]
        candidate_executor=execute,
        metadata_candidate_loader=lambda active, now: _candidate_loader(pair_id, active, now),
        worker_count=1,
        poll_interval_sec=0.01,
        now=lambda: NOW,
    )
    try:
        await service.start()
        await asyncio.wait_for(started.wait(), timeout=5)
        await service.close()
        assert cancellation_seen.is_set()
        assert calls == 1
        assert service.closing
    finally:
        await shared.close()
        await manager.close_all()
