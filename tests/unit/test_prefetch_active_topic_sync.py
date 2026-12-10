"""Tests for managed-user reconciliation at the shared-supply boundary."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

from yki.core.prefetch import SharedSupplyService


class _RacyDBManager:
    def __init__(self) -> None:
        self.get_db_create_flags: list[bool] = []

    def list_user_ids(self) -> list[int]:
        return [111]

    async def get_db(self, user_id: int, *, create: bool = True):
        assert user_id == 111
        self.get_db_create_flags.append(create)
        if create:
            raise AssertionError("reconciliation must not recreate a deleted user DB")
        return None


class _SharedInventoryRecorder:
    def __init__(self) -> None:
        self.active_pairs = None
        self.high_watermarks: list[tuple[int, int]] = []

    async def replace_active_learning_pairs(self, pairs):
        self.active_pairs = pairs

    async def advance_requested_high_watermark(self, pair_id: int, rank: int):
        self.high_watermarks.append((pair_id, rank))
        return rank


class _ServiceStore:
    def __init__(self) -> None:
        self.demands: list[dict[str, object]] = []

    async def list_active_demand_requester_keys(self):
        return ()

    async def expire_reconciled_absent_demand_sources(self, *, now: str):
        _ = now
        return 0

    async def upsert_form_supply_demand_source(self, **fields):
        self.demands.append(fields)


async def test_reconcile_skips_user_deleted_between_list_and_open():
    db_manager = _RacyDBManager()
    shared = _SharedInventoryRecorder()
    service = SharedSupplyService(
        store=_ServiceStore(),  # type: ignore[arg-type]
        db_manager=db_manager,  # type: ignore[arg-type]
        shared_inventory=shared,  # type: ignore[arg-type]
        candidate_executor=lambda candidate: None,
        recovery=SimpleNamespace(recover_once=lambda: None),  # type: ignore[arg-type]
    )

    await service.reconcile()

    assert db_manager.get_db_create_flags == [False, False]
    assert shared.active_pairs == {}


async def test_pair_wake_does_not_create_per_pair_task():
    service = SharedSupplyService(
        store=SimpleNamespace(),  # type: ignore[arg-type]
        db_manager=SimpleNamespace(),  # type: ignore[arg-type]
        shared_inventory=SimpleNamespace(),  # type: ignore[arg-type]
        candidate_executor=lambda candidate: None,
        recovery=SimpleNamespace(recover_once=lambda: None),  # type: ignore[arg-type]
    )

    service.wake()

    assert service._tasks == {}


async def test_narrow_hwm_and_form_demand_methods_persist_then_wake():
    now = datetime(2026, 8, 23, 14, 0, tzinfo=timezone.utc)
    store = _ServiceStore()
    shared = _SharedInventoryRecorder()
    service = SharedSupplyService(
        store=store,  # type: ignore[arg-type]
        db_manager=SimpleNamespace(),  # type: ignore[arg-type]
        shared_inventory=shared,  # type: ignore[arg-type]
        candidate_executor=lambda candidate: None,
        recovery=SimpleNamespace(),  # type: ignore[arg-type]
        now=lambda: now,
    )
    wake_calls = 0

    def wake():
        nonlocal wake_calls
        wake_calls += 1

    service._dispatcher.wake = wake  # type: ignore[method-assign]

    assert await service.request_lemma_high_watermark(pair_id=7, rank=11) == 11
    await service.request_form_demand(
        pair_id=7,
        learning_item_id=19,
        requester_key="requester",
        request_generation="generation",
        source_key="source",
        urgency=4,
        lease_expires_at="2026-09-01T00:00:00+00:00",
    )

    assert shared.high_watermarks == [(7, 11)]
    assert store.demands == [
        {
            "pair_id": 7,
            "learning_item_id": 19,
            "requester_key": "requester",
            "request_generation": "generation",
            "source_key": "source",
            "urgency": 4,
            "lease_expires_at": "2026-09-01T00:00:00+00:00",
            "now": now.isoformat(),
        }
    ]
    assert wake_calls == 2
