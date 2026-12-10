"""Stable-ID durable prerequisite and card work drivers."""

from __future__ import annotations

import asyncio
import logging
from contextlib import suppress
from dataclasses import dataclass
from enum import Enum
from typing import Awaitable, Callable, Protocol, TypeVar

from yki.db.service_repo import (
    LEASE_DURATION_SEC,
    ServiceRepo,
    WorkAcquireDisposition,
    _timestamp_is_live,
    _utcnow,
)
from yki.db.types import SupplyCardWorkRecord, SupplyPrerequisiteWorkRecord
from yki.prefetch_state import (
    SUPPLY_PREREQUISITE_ACTIVE_STATES_SQL,
    SUPPLY_CARD_ACTIVE_STATUSES_SQL,
    SupplyPrerequisiteWorkState,
    SupplyCardWorkStatus,
    WORK_LEASE_HEARTBEAT_SEC,
)

LOGGER = logging.getLogger(__name__)


class SupplyWorkRetryLater(RuntimeError):
    """A transient dependency still owns paid or otherwise durable work."""


_T = TypeVar("_T")


class _LeaseHeartbeat:
    """Turn asynchronous lease loss into a cancellation fence for paid work."""

    def __init__(
        self,
        *,
        renew: Callable[[], Awaitable[bool]],
        interval_sec: float,
        description: str,
    ) -> None:
        if interval_sec <= 0:
            raise ValueError("heartbeat interval must be positive")
        self._renew = renew
        self._interval_sec = interval_sec
        self._description = description
        self._lost = asyncio.Event()
        self._loss_reason = ""
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        if self._task is not None:
            raise RuntimeError("lease heartbeat already started")
        self._task = asyncio.create_task(
            self._heartbeat_loop(),
            name=f"supply:heartbeat:{self._description}",
        )

    async def guard(self, awaitable: Awaitable[_T]) -> _T:
        """Cancel an in-flight operation as soon as lease ownership is lost."""
        operation = asyncio.ensure_future(awaitable)
        loss_waiter = asyncio.create_task(self._lost.wait())
        try:
            await asyncio.wait(
                (operation, loss_waiter),
                return_when=asyncio.FIRST_COMPLETED,
            )
            if self._lost.is_set():
                await self._cancel_and_wait(operation)
                self.ensure_owned()
            return await operation
        except asyncio.CancelledError:
            await self._cancel_and_wait(operation)
            raise
        finally:
            await self._cancel_and_wait(loss_waiter)

    async def renew_now(self) -> None:
        self.ensure_owned()
        try:
            renewed = await self._renew()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            LOGGER.exception("%s heartbeat failed", self._description)
            self._mark_lost(f"{type(exc).__name__}: {exc}")
            self.ensure_owned()
        if not renewed:
            LOGGER.warning("%s lease lost", self._description)
            self._mark_lost("renewal was rejected")
        self.ensure_owned()

    def ensure_owned(self) -> None:
        if self._lost.is_set():
            reason = self._loss_reason or "lease ownership is no longer confirmed"
            raise SupplyWorkRetryLater(f"{self._description} lost: {reason}")

    async def close(self) -> None:
        task = self._task
        self._task = None
        if task is not None:
            await self._cancel_and_wait(task)

    async def _heartbeat_loop(self) -> None:
        try:
            while True:
                await asyncio.sleep(self._interval_sec)
                try:
                    renewed = await self._renew()
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    LOGGER.exception("%s heartbeat failed", self._description)
                    self._mark_lost(f"{type(exc).__name__}: {exc}")
                    return
                if not renewed:
                    LOGGER.warning("%s lease lost", self._description)
                    self._mark_lost("renewal was rejected")
                    return
        except asyncio.CancelledError:
            raise

    def _mark_lost(self, reason: str) -> None:
        if self._lost.is_set():
            return
        self._loss_reason = reason
        self._lost.set()

    @staticmethod
    async def _cancel_and_wait(task: asyncio.Future[object]) -> None:
        if not task.done():
            task.cancel()
        try:
            await task
        except BaseException:
            # Cleanup must preserve the caller's cancellation/lease-loss signal.
            pass


class SupplyRunLease:
    """Own and heartbeat a parent run while metadata and children are registered."""

    def __init__(self, store: ServiceRepo, *, run_id: int, lease_owner: str) -> None:
        if run_id <= 0 or not lease_owner.strip():
            raise ValueError("run_id and lease_owner are required")
        self._store = store
        self._run_id = run_id
        self._lease_owner = lease_owner
        self._heartbeat: _LeaseHeartbeat | None = None
        self._acquired = False

    async def acquire(self) -> bool:
        if self._acquired:
            return True
        self._acquired = await self._store.try_acquire_run_lease(
            self._run_id,
            self._lease_owner,
        )
        if self._acquired:
            self._heartbeat = _LeaseHeartbeat(
                renew=lambda: self._store.heartbeat_run_lease(
                    self._run_id,
                    self._lease_owner,
                ),
                interval_sec=LEASE_DURATION_SEC / 3,
                description=f"supply run {self._run_id}",
            )
            self._heartbeat.start()
        return self._acquired

    async def guard(self, awaitable: Awaitable[_T]) -> _T:
        if not self._acquired or self._heartbeat is None:
            raise SupplyWorkRetryLater(f"supply run {self._run_id} lease is not held")
        return await self._heartbeat.guard(awaitable)

    def ensure_owned(self) -> None:
        if not self._acquired or self._heartbeat is None:
            raise SupplyWorkRetryLater(f"supply run {self._run_id} lease is not held")
        self._heartbeat.ensure_owned()

    async def update_run(
        self,
        *,
        stage: str | None = None,
        status: str | None = None,
        context_json: str | None = None,
        error_text: str | None = None,
    ) -> None:
        self.ensure_owned()
        updated = await self._store.update_supply_run(
            self._run_id,
            stage=stage,
            status=status,
            context_json=context_json,
            error_text=error_text,
            expected_lease_owner=self._lease_owner,
        )
        if not updated:
            assert self._heartbeat is not None
            self._heartbeat._mark_lost("fenced parent update was rejected")
        self.ensure_owned()

    async def close(self) -> None:
        if not self._acquired:
            return
        if self._heartbeat is not None:
            await self._heartbeat.close()
            self._heartbeat = None
        try:
            await self._store.release_run_lease(self._run_id, self._lease_owner)
        except Exception:
            LOGGER.exception("Failed to release supply run lease run_id=%d", self._run_id)
        self._acquired = False


class SupplyCardDriveGoal(str, Enum):
    EVALUATED = "evaluated"
    TERMINAL = "terminal"


@dataclass(frozen=True)
class SupplyPrerequisiteResult:
    work_id: int
    state: str
    checkpoint_json: str
    error_text: str

    @property
    def ready(self) -> bool:
        return self.state == SupplyPrerequisiteWorkState.READY.value

    @classmethod
    def from_row(cls, row: SupplyPrerequisiteWorkRecord) -> SupplyPrerequisiteResult:
        return cls(row.id, row.state, row.checkpoint_json, row.error_text)


@dataclass(frozen=True)
class SupplyCardResult:
    work_id: int
    status: str
    saved_card_version_id: int | None
    error_text: str
    run_id: int | None = None
    quality_issues_json: str = "[]"
    stage_key: str = ""
    stage_status: str = ""
    stage_attempt: int | None = None
    schema_name: str = ""
    provider: str = ""
    transport: str = ""
    trace_id: str = ""
    generation_trace_id: str = ""
    validation_trace_id: str = ""
    quality_source: str = ""
    stage_error_text: str = ""
    retry_reason: str = ""
    retry_not_before: str | None = None
    retry_delay_seconds: float | None = None

    @property
    def saved(self) -> bool:
        return self.status == SupplyCardWorkStatus.SAVED.value

    @classmethod
    def from_row(cls, row: SupplyCardWorkRecord) -> SupplyCardResult:
        return cls(
            row.id,
            row.status,
            row.saved_card_version_id,
            row.error_text,
            run_id=row.owner_run_id,
            quality_issues_json=row.quality_issues_json,
        )


@dataclass(frozen=True)
class SupplyCardReservation:
    row: SupplyCardWorkRecord | None
    disposition: str
    ready_card_version_id: int | None = None

    @property
    def should_execute(self) -> bool:
        return self.disposition in {
            WorkAcquireDisposition.CREATED_NEW.value,
            WorkAcquireDisposition.CLAIMED_ABANDONED_ACTIVE.value,
        }


@dataclass(frozen=True)
class PrerequisiteExecutionResult:
    checkpoint_json: str = ""
    error: str | None = None


@dataclass(frozen=True)
class CardGenerationResult:
    error: str | None = None
    error_status: str = SupplyCardWorkStatus.FAILED.value


@dataclass(frozen=True)
class CardValidationResult:
    accepted: bool = False
    should_retry: bool = False
    quality_issues_json: str = "[]"
    error: str | None = None


@dataclass(frozen=True)
class CardFinalizationResult:
    card_version_id: int | None = None
    error: str | None = None


class SupplyPrerequisiteExecutor(Protocol):
    async def execute_prerequisite(
        self, work: SupplyPrerequisiteWorkRecord
    ) -> PrerequisiteExecutionResult: ...


class SupplyCardExecutor(Protocol):
    async def recover_ready_card_version(self, work: SupplyCardWorkRecord) -> int | None: ...

    async def execute_generate(self, work: SupplyCardWorkRecord) -> CardGenerationResult: ...

    async def execute_validate(self, work: SupplyCardWorkRecord) -> CardValidationResult: ...

    async def execute_finalize(self, work: SupplyCardWorkRecord) -> CardFinalizationResult: ...


def _lease_is_live(expires_at: str | None) -> bool:
    return _timestamp_is_live(expires_at, now=_utcnow())


class SupplyPrerequisiteWorkDriver:
    def __init__(self, store: ServiceRepo) -> None:
        self._store = store

    async def acquire(
        self,
        *,
        owner_run_id: int | None,
        resource_kind: str,
        lexeme_id: int,
        lexeme_form_id: int | None,
        catalog_content_signature: str,
        projection_signature: str,
        policy_version: str,
        lease_owner: str,
    ) -> tuple[SupplyPrerequisiteWorkRecord, str]:
        acquired = await self._store.acquire_supply_prerequisite_work(
            owner_run_id=owner_run_id,
            resource_kind=resource_kind,
            lexeme_id=lexeme_id,
            lexeme_form_id=lexeme_form_id,
            catalog_content_signature=catalog_content_signature,
            projection_signature=projection_signature,
            policy_version=policy_version,
            lease_owner=lease_owner,
        )
        if acquired.disposition != WorkAcquireDisposition.ABANDONED_ACTIVE.value:
            return acquired.row, acquired.disposition
        claimed = await self._store.claim_supply_prerequisite_lease(
            acquired.row.id,
            expected_version=acquired.row.state_version,
            lease_owner=lease_owner,
        )
        row = await self._require(acquired.row.id)
        return row, (
            WorkAcquireDisposition.CLAIMED_ABANDONED_ACTIVE.value
            if claimed
            else WorkAcquireDisposition.FOREIGN_ACTIVE.value
        )

    async def drive(
        self,
        work_id: int,
        *,
        lease_owner: str,
        executor: SupplyPrerequisiteExecutor,
        ownership_granted: bool = False,
    ) -> SupplyPrerequisiteResult:
        if not lease_owner.strip():
            raise ValueError("lease_owner must not be empty")
        row = await self._require(work_id)
        if row.state not in SUPPLY_PREREQUISITE_ACTIVE_STATES_SQL:
            return SupplyPrerequisiteResult.from_row(row)
        if ownership_granted:
            if row.lease_owner != lease_owner or not _lease_is_live(row.lease_expires_at):
                return SupplyPrerequisiteResult.from_row(row)
        else:
            if _lease_is_live(row.lease_expires_at) and row.lease_owner != lease_owner:
                return SupplyPrerequisiteResult.from_row(row)
            claimed = await self._store.claim_supply_prerequisite_lease(
                row.id,
                expected_version=row.state_version,
                lease_owner=lease_owner,
            )
            row = await self._require(work_id)
            if not claimed:
                return SupplyPrerequisiteResult.from_row(row)
        heartbeat = self._heartbeat_guard(work_id, lease_owner)
        heartbeat.start()
        try:
            await heartbeat.renew_now()
            if row.state == SupplyPrerequisiteWorkState.QUEUED.value:
                if not await self._transition(
                    row, SupplyPrerequisiteWorkState.RESOLVING_TYPE.value, lease_owner
                ):
                    return SupplyPrerequisiteResult.from_row(await self._require(work_id))
                row = await self._require(work_id)
            result = await heartbeat.guard(executor.execute_prerequisite(row))
            await heartbeat.renew_now()
            if result.error:
                await self._transition(
                    row,
                    SupplyPrerequisiteWorkState.FAILED.value,
                    lease_owner,
                    error_text=result.error,
                )
            else:
                await self._store.complete_supply_prerequisite_ready(
                    work_id,
                    expected_version=row.state_version,
                    checkpoint_json=result.checkpoint_json,
                )
        except (asyncio.CancelledError, SupplyWorkRetryLater):
            raise
        except Exception as exc:
            LOGGER.exception("Stable prerequisite work failed work_id=%d", work_id)
            with suppress(Exception):
                await self._transition(
                    row,
                    SupplyPrerequisiteWorkState.FAILED.value,
                    lease_owner,
                    error_text=f"{type(exc).__name__}: {exc}"[:500],
                )
        finally:
            await heartbeat.close()
        return SupplyPrerequisiteResult.from_row(await self._require(work_id))

    async def _transition(
        self,
        row: SupplyPrerequisiteWorkRecord,
        new_state: str,
        lease_owner: str,
        *,
        error_text: str | None = None,
    ) -> bool:
        return await self._store.claim_supply_prerequisite_transition(
            row.id,
            expected_state=row.state,
            expected_version=row.state_version,
            new_state=new_state,
            lease_owner=lease_owner,
            error_text=error_text,
        )

    async def _require(self, work_id: int) -> SupplyPrerequisiteWorkRecord:
        row = await self._store.get_supply_prerequisite_work(work_id)
        if row is None:
            raise ValueError(f"unknown supply prerequisite work {work_id}")
        return row

    async def recover_stale(
        self,
        *,
        executor: SupplyPrerequisiteExecutor,
        lease_owner: str,
        now: str | None = None,
    ) -> tuple[SupplyPrerequisiteResult, ...]:
        rows = await self._store.find_recoverable_supply_prerequisite_work(now)
        results = []
        for row in rows:
            results.append(
                await self.drive(
                    row.id,
                    lease_owner=lease_owner,
                    executor=executor,
                )
            )
        return tuple(results)

    def _heartbeat_guard(self, work_id: int, lease_owner: str) -> _LeaseHeartbeat:
        return _LeaseHeartbeat(
            renew=lambda: self._store.heartbeat_supply_prerequisite_lease(
                work_id,
                lease_owner,
            ),
            interval_sec=WORK_LEASE_HEARTBEAT_SEC,
            description=f"supply prerequisite {work_id}",
        )


class SupplyCardWorkDriver:
    def __init__(self, store: ServiceRepo) -> None:
        self._store = store

    async def reserve(
        self,
        *,
        owner_run_id: int | None,
        pair_id: int,
        pair_lemma_id: int,
        lexeme_id: int,
        lexeme_form_id: int,
        learning_item_id: int,
        lane: str,
        pair_rank: int,
        content_policy_version: str,
        projection_signature: str,
        attempt_no: int,
        lease_owner: str,
        ready_card_version_id: int | None = None,
    ) -> SupplyCardReservation:
        acquired = await self._store.acquire_supply_card_work(
            owner_run_id=owner_run_id,
            pair_id=pair_id,
            pair_lemma_id=pair_lemma_id,
            lexeme_id=lexeme_id,
            lexeme_form_id=lexeme_form_id,
            learning_item_id=learning_item_id,
            lane=lane,
            pair_rank=pair_rank,
            content_policy_version=content_policy_version,
            projection_signature=projection_signature,
            attempt_no=attempt_no,
            lease_owner=lease_owner,
            ready_card_version_id=ready_card_version_id,
        )
        if acquired.row is None:
            return SupplyCardReservation(
                row=None,
                disposition=acquired.disposition,
                ready_card_version_id=acquired.ready_card_version_id,
            )
        disposition = acquired.disposition
        row = acquired.row
        if disposition == WorkAcquireDisposition.ABANDONED_ACTIVE.value:
            claimed = await self._store.claim_supply_card_work_lease(
                row.id,
                expected_version=row.state_version,
                lease_owner=lease_owner,
            )
            row = await self._require(row.id)
            disposition = (
                WorkAcquireDisposition.CLAIMED_ABANDONED_ACTIVE.value
                if claimed
                else WorkAcquireDisposition.FOREIGN_ACTIVE.value
            )
        return SupplyCardReservation(row=row, disposition=disposition)

    async def drive(
        self,
        work_id: int,
        *,
        lease_owner: str,
        executor: SupplyCardExecutor,
        ownership_granted: bool = False,
        goal: SupplyCardDriveGoal = SupplyCardDriveGoal.TERMINAL,
    ) -> SupplyCardResult:
        if not lease_owner.strip():
            raise ValueError("lease_owner must not be empty")
        row = await self._require(work_id)
        if row.status not in SUPPLY_CARD_ACTIVE_STATUSES_SQL:
            return SupplyCardResult.from_row(row)
        if ownership_granted:
            if row.lease_owner != lease_owner or not _lease_is_live(row.lease_expires_at):
                return SupplyCardResult.from_row(row)
        else:
            if _lease_is_live(row.lease_expires_at) and row.lease_owner != lease_owner:
                return SupplyCardResult.from_row(row)
            claimed = await self._store.claim_supply_card_work_lease(
                row.id,
                expected_version=row.state_version,
                lease_owner=lease_owner,
            )
            row = await self._require(work_id)
            if not claimed:
                return SupplyCardResult.from_row(row)

        heartbeat = self._heartbeat_guard(work_id, lease_owner)
        heartbeat.start()
        try:
            await heartbeat.renew_now()
            for _step in range(64):
                result = await self._drive_step(
                    row,
                    lease_owner=lease_owner,
                    executor=executor,
                    goal=goal,
                    heartbeat=heartbeat,
                )
                row = await self._require(work_id)
                if result is True or row.status not in SUPPLY_CARD_ACTIVE_STATUSES_SQL:
                    return SupplyCardResult.from_row(row)
                if goal == SupplyCardDriveGoal.EVALUATED and row.status == "accepted":
                    return SupplyCardResult.from_row(row)
            raise RuntimeError("supply card driver exceeded bounded transition steps")
        except (asyncio.CancelledError, SupplyWorkRetryLater):
            raise
        except Exception as exc:
            LOGGER.exception("Stable card work failed work_id=%d", work_id)
            with suppress(Exception):
                await self._transition(
                    row,
                    SupplyCardWorkStatus.FAILED.value,
                    lease_owner,
                    error_text=f"{type(exc).__name__}: {exc}"[:500],
                )
            return SupplyCardResult.from_row(await self._require(work_id))
        finally:
            await heartbeat.close()

    async def _drive_step(
        self,
        row: SupplyCardWorkRecord,
        *,
        lease_owner: str,
        executor: SupplyCardExecutor,
        goal: SupplyCardDriveGoal,
        heartbeat: _LeaseHeartbeat,
    ) -> bool | None:
        if row.status == SupplyCardWorkStatus.RESERVED.value:
            return not await self._transition(row, "unit_generating", lease_owner)
        if row.status == SupplyCardWorkStatus.UNIT_GENERATING.value:
            generated = await heartbeat.guard(executor.execute_generate(row))
            await heartbeat.renew_now()
            if generated.error:
                return not await self._transition(
                    row,
                    generated.error_status,
                    lease_owner,
                    error_text=generated.error,
                )
            return not await self._transition(row, "unit_generated", lease_owner)
        if row.status == SupplyCardWorkStatus.UNIT_GENERATED.value:
            return not await self._transition(row, "unit_validating", lease_owner)
        if row.status == SupplyCardWorkStatus.UNIT_VALIDATING.value:
            validation = await heartbeat.guard(executor.execute_validate(row))
            await heartbeat.renew_now()
            if validation.error:
                return not await self._transition(
                    row, "failed", lease_owner, error_text=validation.error
                )
            status = (
                "accepted"
                if validation.accepted
                else "unit_generating"
                if validation.should_retry
                else "quality_rejected"
            )
            return not await self._transition(
                row,
                status,
                lease_owner,
                quality_issues_json=validation.quality_issues_json,
            )
        if row.status == SupplyCardWorkStatus.ACCEPTED.value:
            if goal == SupplyCardDriveGoal.EVALUATED:
                return True
            return not await self._transition(row, "finalizing", lease_owner)
        if row.status == SupplyCardWorkStatus.FINALIZING.value:
            ready_version = await heartbeat.guard(executor.recover_ready_card_version(row))
            await heartbeat.renew_now()
            if ready_version is None:
                finalized = await heartbeat.guard(executor.execute_finalize(row))
                await heartbeat.renew_now()
                if finalized.error:
                    return not await self._transition(
                        row, "save_failed", lease_owner, error_text=finalized.error
                    )
                ready_version = finalized.card_version_id
            if ready_version is None:
                return not await self._transition(
                    row,
                    "save_failed",
                    lease_owner,
                    error_text="finalizer returned no active card version",
                )
            saved = await self._store.complete_supply_card_work_saved(
                row.id,
                expected_version=row.state_version,
                saved_card_version_id=ready_version,
            )
            if saved:
                await self._store.mark_form_supply_demand_satisfied(
                    pair_id=row.pair_id,
                    learning_item_id=row.learning_item_id,
                    card_version_id=ready_version,
                )
            return not saved
        return True

    async def _transition(
        self,
        row: SupplyCardWorkRecord,
        new_status: str,
        lease_owner: str,
        *,
        quality_issues_json: str | None = None,
        error_text: str | None = None,
    ) -> bool:
        changed = await self._store.claim_supply_card_work_transition(
            row.id,
            expected_status=row.status,
            expected_version=row.state_version,
            new_status=new_status,
            lease_owner=lease_owner,
            quality_issues_json=quality_issues_json,
            error_text=error_text,
        )
        if not changed:
            current = await self._require(row.id)
            LOGGER.warning(
                "Supply card CAS lost work_id=%d expected=%s/%d actual=%s/%d",
                row.id,
                row.status,
                row.state_version,
                current.status,
                current.state_version,
            )
        return changed

    async def recover_stale(
        self,
        *,
        executor: SupplyCardExecutor,
        lease_owner: str,
        now: str | None = None,
    ) -> tuple[SupplyCardResult, ...]:
        rows = await self._store.find_recoverable_supply_card_work(now)
        results = []
        for row in rows:
            results.append(
                await self.drive(
                    row.id,
                    lease_owner=lease_owner,
                    executor=executor,
                )
            )
        return tuple(results)

    async def _require(self, work_id: int) -> SupplyCardWorkRecord:
        row = await self._store.get_supply_card_work(work_id)
        if row is None:
            raise ValueError(f"unknown supply card work {work_id}")
        return row

    def _heartbeat_guard(self, work_id: int, lease_owner: str) -> _LeaseHeartbeat:
        return _LeaseHeartbeat(
            renew=lambda: self._store.heartbeat_supply_card_work_lease(
                work_id,
                lease_owner,
            ),
            interval_sec=WORK_LEASE_HEARTBEAT_SEC,
            description=f"supply card {work_id}",
        )
