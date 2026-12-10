"""Child-first recovery and parent completion for stable supply work."""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass

from yki.core.prefetch.supply_work import (
    SupplyCardExecutor,
    SupplyCardResult,
    SupplyCardWorkDriver,
    SupplyPrerequisiteExecutor,
    SupplyPrerequisiteResult,
    SupplyPrerequisiteWorkDriver,
    SupplyWorkRetryLater,
)
from yki.db.service_repo import ServiceRepo
from yki.prefetch_state import (
    SUPPLY_PREREQUISITE_TERMINAL_STATES_SQL,
    SUPPLY_CARD_TERMINAL_STATUSES_SQL,
    SupplyPrerequisiteWorkState,
    SupplyCardWorkStatus,
)


@dataclass(frozen=True)
class SupplyRecoveryResult:
    card_results: tuple[SupplyCardResult, ...]
    prerequisite_results: tuple[SupplyPrerequisiteResult, ...]
    completed_run_ids: tuple[int, ...]
    failed_run_ids: tuple[int, ...]
    deferred_work_ids: tuple[int, ...]


class StableSupplyRecoveryService:
    """Recover recorded external jobs, then durable children, then parents."""

    def __init__(
        self,
        *,
        store: ServiceRepo,
        card_driver: SupplyCardWorkDriver,
        card_executor: SupplyCardExecutor,
        prerequisite_driver: SupplyPrerequisiteWorkDriver,
        prerequisite_executor: SupplyPrerequisiteExecutor,
        process_owner: str,
    ) -> None:
        self._store = store
        self._card_driver = card_driver
        self._card_executor = card_executor
        self._prerequisite_driver = prerequisite_driver
        self._prerequisite_executor = prerequisite_executor
        self._process_owner = process_owner

    async def recover_once(self, *, now: str | None = None) -> SupplyRecoveryResult:
        cards: list[SupplyCardResult] = []
        prerequisites: list[SupplyPrerequisiteResult] = []
        deferred: list[int] = []
        driven_cards: set[int] = set()

        for job in await self._store.find_recoverable_batch_jobs():
            if job.card_work_id is None:
                continue
            job_owner = f"{self._process_owner}:job-{job.id}"
            if not await self._store.try_acquire_job_lease(job.id, job_owner):
                continue
            try:
                result = await self._card_driver.drive(
                    job.card_work_id,
                    lease_owner=f"{self._process_owner}:card-{job.card_work_id}",
                    executor=self._card_executor,
                )
                cards.append(result)
                driven_cards.add(job.card_work_id)
            except SupplyWorkRetryLater:
                deferred.append(job.card_work_id)
            except asyncio.CancelledError:
                raise
            finally:
                await self._store.release_job_lease(job.id, job_owner)

        for row in await self._store.find_recoverable_supply_prerequisite_work(now):
            try:
                prerequisites.append(
                    await self._prerequisite_driver.drive(
                        row.id,
                        lease_owner=f"{self._process_owner}:prerequisite-{row.id}",
                        executor=self._prerequisite_executor,
                    )
                )
            except SupplyWorkRetryLater:
                deferred.append(row.id)

        for row in await self._store.find_recoverable_supply_card_work(now):
            if row.id in driven_cards:
                continue
            try:
                cards.append(
                    await self._card_driver.drive(
                        row.id,
                        lease_owner=f"{self._process_owner}:card-{row.id}",
                        executor=self._card_executor,
                    )
                )
            except SupplyWorkRetryLater:
                deferred.append(row.id)

        completed: list[int] = []
        failed: list[int] = []
        for run in await self._store.find_recoverable_supply_runs():
            run_owner = f"{self._process_owner}:parent-{run.id}:{uuid.uuid4().hex[:8]}"
            if not await self._store.try_acquire_run_lease(run.id, run_owner):
                continue
            try:
                outcome = await self._reconcile_parent(run.id, run_owner)
            except SupplyWorkRetryLater:
                continue
            finally:
                await self._store.release_run_lease(run.id, run_owner)
            if outcome == "completed":
                completed.append(run.id)
            elif outcome == "failed":
                failed.append(run.id)
        return SupplyRecoveryResult(
            card_results=tuple(cards),
            prerequisite_results=tuple(prerequisites),
            completed_run_ids=tuple(completed),
            failed_run_ids=tuple(failed),
            deferred_work_ids=tuple(sorted(set(deferred))),
        )

    async def _reconcile_parent(self, run_id: int, run_owner: str) -> str | None:
        prerequisites = await self._store.list_supply_prerequisite_work_for_run(run_id)
        cards = await self._store.list_supply_card_work_for_run(run_id)
        if not prerequisites and not cards:
            stage_calls = await self._store.find_stage_calls_for_run(run_id)
            if stage_calls:
                await self._update_parent(run_id, run_owner, status="running")
                return None
            await self._update_parent(
                run_id,
                run_owner,
                status="failed",
                error_text="recoverable supply run has no durable child work",
            )
            return "failed"
        if any(row.state not in SUPPLY_PREREQUISITE_TERMINAL_STATES_SQL for row in prerequisites):
            await self._update_parent(run_id, run_owner, status="waiting_children")
            return None
        if any(row.status not in SUPPLY_CARD_TERMINAL_STATUSES_SQL for row in cards):
            await self._update_parent(run_id, run_owner, status="waiting_children")
            return None
        failed = any(
            row.state == SupplyPrerequisiteWorkState.FAILED.value for row in prerequisites
        )
        failed = failed or any(row.status != SupplyCardWorkStatus.SAVED.value for row in cards)
        status = "failed" if failed else "completed"
        await self._update_parent(
            run_id,
            run_owner,
            stage="terminal",
            status=status,
            error_text="one or more child work items failed" if failed else "",
        )
        return status

    async def _update_parent(
        self,
        run_id: int,
        run_owner: str,
        **changes: str,
    ) -> None:
        updated = await self._store.update_supply_run(
            run_id,
            expected_lease_owner=run_owner,
            **changes,
        )
        if not updated:
            raise SupplyWorkRetryLater("parent run lease fence rejected recovery update")
