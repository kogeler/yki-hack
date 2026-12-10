"""Integration guard for structured supply telemetry."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone

from tests.supply_support import prepared_supply_target
from yki.core.prefetch.demand import DemandForwardingResult
from yki.core.prefetch.service import SharedSupplyService
from yki.core.prefetch.supply_planner import SupplyWorkCandidate
from yki.core.prefetch.supply_work import SupplyCardResult
from yki.db.manager import DBManager
from yki.db.service_repo import ServiceRepo
from yki.db.shared_inventory_repo import SharedInventoryRepo


class _NoopForwarder:
    async def forward_pending_outboxes(self, *, now):
        _ = now
        return DemandForwardingResult(0, 0)

    async def reconcile_all_managed_users(self, *, now):
        _ = now
        return DemandForwardingResult(0, 0)


async def test_dispatch_telemetry_links_lane_pair_item_frontier_and_fairness(tmp_path, caplog):
    shared = SharedInventoryRepo(tmp_path / "shared.sqlite")
    store = ServiceRepo(tmp_path / "service.sqlite")
    manager = DBManager(tmp_path / "users")
    target = await prepared_supply_target(shared)
    await shared.replace_active_learning_pairs({target.pair_id: 1})
    now = datetime.now(timezone.utc)
    await store.upsert_form_supply_demand_source(
        pair_id=target.pair_id,
        learning_item_id=target.learning_item_id,
        requester_key="user:1",
        request_generation="g1",
        source_key="user:1:item:1",
        urgency=9,
        lease_expires_at=(now + timedelta(days=1)).isoformat(),
        now=now.isoformat(),
    )
    service = SharedSupplyService(
        store=store,
        shared_inventory=shared,
        db_manager=manager,
        candidate_executor=lambda candidate: None,
        recovery=type("Recovery", (), {"recover_once": lambda self: None})(),
    )
    try:
        with caplog.at_level(logging.INFO, logger="yki.core.prefetch.service"):
            batch = await service.dispatch_once()
        assert batch.candidates
        record = next(record for record in caplog.records if "supply_dispatch " in record.message)
        payload = json.loads(record.message.split(" ", 1)[1])
        assert payload["lane"] == "demand"
        assert payload["pair_id"] == target.pair_id
        assert payload["learning_item_ids"] == [target.learning_item_id]
        assert payload["ready_anchor_frontier"] == 0
        assert payload["fairness_positions_advanced"] >= 1
        assert record.levelno == logging.INFO
        assert "original" not in record.message
    finally:
        await service.close()
        await shared.close()
        await manager.close_all()


async def test_idle_dispatch_telemetry_is_debug(tmp_path, caplog):
    shared = SharedInventoryRepo(tmp_path / "shared.sqlite")
    store = ServiceRepo(tmp_path / "service.sqlite")
    manager = DBManager(tmp_path / "users")
    service = SharedSupplyService(
        store=store,
        shared_inventory=shared,
        db_manager=manager,
        candidate_executor=lambda candidate: None,
        recovery=type("Recovery", (), {"recover_once": lambda self: None})(),
    )
    try:
        with caplog.at_level(logging.INFO, logger="yki.core.prefetch.service"):
            first_batch = await service.dispatch_once()

        assert first_batch.reason_code == "no_dispatchable_supply_work"
        assert not any("supply_dispatch " in record.message for record in caplog.records)
        caplog.clear()

        with caplog.at_level(logging.DEBUG, logger="yki.core.prefetch.service"):
            batch = await service.dispatch_once()

        assert batch.reason_code == "no_dispatchable_supply_work"
        record = next(record for record in caplog.records if "supply_dispatch " in record.message)
        assert record.levelno == logging.DEBUG
    finally:
        await service.close()
        await shared.close()
        await manager.close_all()


async def test_worker_logs_returned_quality_rejection_and_retry_at_info(tmp_path, caplog):
    shared = SharedInventoryRepo(tmp_path / "shared.sqlite")
    store = ServiceRepo(tmp_path / "service.sqlite")
    manager = DBManager(tmp_path / "users")
    target = await prepared_supply_target(shared)
    await shared.replace_active_learning_pairs({target.pair_id: 1})
    finished = asyncio.Event()
    served = False

    async def no_anchor_candidates(active, now):
        _ = (active, now)
        return ()

    async def metadata_candidates(active, now):
        if served or target.pair_id not in active:
            return ()
        return (
            SupplyWorkCandidate(
                candidate_key=f"metadata:{target.pair_id}:diagnostic",
                lane="metadata",
                pair_id=target.pair_id,
                urgency=5,
                requested_at=now,
                learning_rank=2,
                action="resolve_metadata",
            ),
        )

    async def execute(candidate):
        nonlocal served
        _ = candidate
        served = True
        finished.set()
        return SupplyCardResult(
            work_id=19,
            status="quality_rejected",
            saved_card_version_id=None,
            error_text="",
            run_id=7,
            quality_issues_json='["dialogue_fi: dialogue is unnatural"]',
            stage_key="supply_card:19:validate",
            stage_status="succeeded",
            stage_attempt=1,
            schema_name="SupplyValidationResult",
            provider="codex",
            transport="online",
            trace_id="trace-validate",
            generation_trace_id="trace-generate",
            validation_trace_id="trace-validate",
            quality_source="llm",
            retry_reason="quality_rejected",
            retry_not_before="2026-08-24T08:11:56+00:00",
            retry_delay_seconds=60,
        )

    service = SharedSupplyService(
        store=store,
        shared_inventory=shared,
        db_manager=manager,
        candidate_executor=execute,
        recovery=type("Recovery", (), {"recover_once": lambda self: asyncio.sleep(0)})(),
        demand_forwarder=_NoopForwarder(),  # type: ignore[arg-type]
        anchor_candidate_loader=no_anchor_candidates,
        metadata_candidate_loader=metadata_candidates,
        poll_interval_sec=0.01,
    )
    try:
        with caplog.at_level(logging.INFO, logger="yki.core.prefetch.service"):
            await service.start()
            await asyncio.wait_for(finished.wait(), timeout=5)
            for _ in range(100):
                records = [record for record in caplog.records if "supply_work " in record.message]
                if records:
                    break
                await asyncio.sleep(0.01)

        record = records[-1]
        payload = json.loads(record.message.split(" ", 1)[1])
        assert record.levelno == logging.INFO
        assert payload["outcome"] == "quality_rejected"
        assert payload["run_id"] == 7
        assert payload["work_id"] == 19
        assert payload["quality_source"] == "llm"
        assert payload["quality_issues"] == ["dialogue_fi: dialogue is unnatural"]
        assert payload["generation_trace_id"] == "trace-generate"
        assert payload["validation_trace_id"] == "trace-validate"
        assert payload["retry_not_before"] == "2026-08-24T08:11:56+00:00"
        assert payload["retry_delay_seconds"] == 60
    finally:
        await service.close()
        await shared.close()
        await manager.close_all()


async def test_admin_state_exposes_demand_and_work_without_generated_content(tmp_path):
    shared = SharedInventoryRepo(tmp_path / "shared.sqlite")
    store = ServiceRepo(tmp_path / "service.sqlite")
    target = await prepared_supply_target(shared)
    now = datetime.now(timezone.utc)
    await store.upsert_form_supply_demand_source(
        pair_id=target.pair_id,
        learning_item_id=target.learning_item_id,
        requester_key="user:1",
        request_generation="g1",
        source_key="user:1:item:1",
        urgency=4,
        lease_expires_at=(now + timedelta(days=1)).isoformat(),
        now=now.isoformat(),
    )
    try:
        state = await store.list_supply_admin_state()
        assert state["form_supply_demands"][0]["learning_item_id"] == target.learning_item_id
        serialized = json.dumps(state)
        assert "dialogue_fi" not in serialized
        assert "provider_payload" not in serialized
    finally:
        await store.close()
        await shared.close()
