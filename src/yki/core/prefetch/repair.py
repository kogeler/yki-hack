"""Stable learning-item repair and emergency quarantine orchestration."""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from yki.core.prefetch.supply_executor import StableSequentialSupplyExecutor
from yki.core.prefetch.supply_work import SupplyCardWorkDriver, SupplyRunLease
from yki.db.service_repo import ServiceRepo, WorkAcquireDisposition
from yki.db.shared_inventory_repo import SharedInventoryRepo
from yki.db.types import SupplyCardWorkRecord
from yki.defaults import DEFAULT_CONTENT_POLICY_VERSION


@dataclass(frozen=True)
class RepairResult:
    learning_item_id: int
    work_id: int
    status: str
    card_version_id: int | None
    quarantined: bool
    error_text: str = ""


class InventoryRepairService:
    """Replace content through validated version swap, optionally quarantining first."""

    def __init__(
        self,
        *,
        store: ServiceRepo,
        shared: SharedInventoryRepo,
        executor: StableSequentialSupplyExecutor,
        lease_owner: str | None = None,
        content_policy_version: str = DEFAULT_CONTENT_POLICY_VERSION,
    ) -> None:
        self._store = store
        self._shared = shared
        self._executor = executor
        self._lease_owner = lease_owner or f"repair-{uuid.uuid4().hex[:12]}"
        self._content_policy_version = content_policy_version

    async def repair(
        self,
        learning_item_id: int,
        *,
        emergency_quarantine: bool = False,
    ) -> RepairResult:
        """Generate and validate a replacement before atomically swapping it in."""
        target = await self._shared.hydrate_supply_target_for_item(
            learning_item_id=learning_item_id,
            lane="demand",
            content_policy_version=self._content_policy_version,
        )
        quarantined = False
        if emergency_quarantine:
            quarantined = await self._shared.quarantine_active_card(learning_item_id)
        run, _created = await self._store.get_or_create_active_supply_run(
            run_kind="inventory_repair",
            pair_id=target.pair_id,
            lane="demand",
            work_key=f"repair:{target.learning_item_id}",
            stage="card",
            status="running",
        )
        run_lease = SupplyRunLease(
            self._store,
            run_id=run.id,
            lease_owner=f"{self._lease_owner}:run-{run.id}:{uuid.uuid4().hex[:8]}",
        )
        if not await run_lease.acquire():
            return RepairResult(
                learning_item_id=learning_item_id,
                work_id=0,
                status="in_progress",
                card_version_id=None,
                quarantined=quarantined,
                error_text="another repair owns the durable run",
            )
        driver = SupplyCardWorkDriver(self._store)
        card_lease_owner = f"{self._lease_owner}:card-{target.learning_item_id}"
        try:
            await run_lease.update_run(status="running")
            reservation = await run_lease.guard(
                driver.reserve(
                    owner_run_id=run.id,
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
                    lease_owner=card_lease_owner,
                )
            )
            work = reservation.row
            if work is None:
                await run_lease.update_run(
                    stage="terminal",
                    status="completed",
                    error_text="",
                )
                return RepairResult(
                    learning_item_id=learning_item_id,
                    work_id=0,
                    status="already_ready",
                    card_version_id=reservation.ready_card_version_id,
                    quarantined=quarantined,
                )
            if reservation.disposition == WorkAcquireDisposition.FOREIGN_ACTIVE.value:
                await run_lease.update_run(
                    stage="terminal",
                    status="failed",
                    error_text="stable card work is already in progress",
                )
                return RepairResult(
                    learning_item_id=learning_item_id,
                    work_id=work.id,
                    status="in_progress",
                    card_version_id=None,
                    quarantined=quarantined,
                    error_text="stable card work is already in progress",
                )
            driven = await run_lease.guard(
                driver.drive(
                    work.id,
                    lease_owner=card_lease_owner,
                    executor=self._executor,
                    ownership_granted=reservation.should_execute,
                )
            )
            run_lease.ensure_owned()
            await run_lease.update_run(
                stage="terminal",
                status="completed" if driven.saved else "failed",
                error_text="" if driven.saved else (driven.error_text or driven.status),
            )
            return RepairResult(
                learning_item_id=learning_item_id,
                work_id=work.id,
                status=driven.status,
                card_version_id=driven.saved_card_version_id,
                quarantined=quarantined,
                error_text=driven.error_text,
            )
        finally:
            await run_lease.close()

    async def quarantine(self, learning_item_id: int) -> bool:
        """Emergency-only removal from hydration with immediate frontier repair."""
        return await self._shared.quarantine_active_card(learning_item_id)


def repair_work_identity(work: SupplyCardWorkRecord) -> tuple[int, int, str]:
    """Expose the stable repair identity for admin/diagnostic callers."""
    return work.pair_id, work.learning_item_id, work.content_policy_version
