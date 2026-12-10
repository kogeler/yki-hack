"""Bounded shared-supply facade and lifecycle orchestration."""

from __future__ import annotations

import asyncio
import inspect
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from contextlib import suppress
from datetime import datetime, timedelta, timezone
from typing import Protocol

from yki.core.prefetch.demand import DemandForwarder, DemandForwardingResult
from yki.core.prefetch.dispatcher import DispatchBatch, DurableSupplyDispatcher
from yki.core.prefetch.frontier import (
    AnchorFrontierPolicy,
    finite_anchor_target,
    plan_anchor_supply,
)
from yki.core.prefetch.observability import (
    emit_event,
    supply_dispatch_fields,
    supply_work_fields,
)
from yki.core.prefetch.supply_planner import (
    SupplyLane,
    SupplyWorkCandidate,
    anchor_candidate,
    demand_candidates,
)
from yki.core.prefetch.supply_recovery import StableSupplyRecoveryService
from yki.core.prefetch.supply_work import (
    PrerequisiteExecutionResult,
    SupplyCardResult,
    SupplyCardWorkDriver,
    SupplyCardExecutor,
    SupplyPrerequisiteWorkDriver,
    SupplyWorkRetryLater,
)
from yki.db.manager import DBManager
from yki.db.service_repo import ServiceRepo
from yki.db.shared_inventory_repo import SharedInventoryRepo
from yki.defaults import (
    DEFAULT_ANCHOR_PREFETCH_AHEAD,
    DEFAULT_DEMAND_RECONCILE_INTERVAL_SEC,
    DEFAULT_INITIAL_ANCHOR_BOOTSTRAP_SIZE,
    DEFAULT_SUPPLY_FAILURE_BACKOFF_SEC,
    DEFAULT_SUPPLY_PAIR_BATCH_CAP,
    DEFAULT_SUPPLY_WORKER_COUNT,
)

LOGGER = logging.getLogger(__name__)
DEFAULT_SUPPLY_POLL_INTERVAL_SEC = 5.0
DEFAULT_SUPPLY_CLOSE_TIMEOUT_SEC = 10.0
_STOP = object()


class SupplyCandidateExecutor(Protocol):
    async def __call__(self, candidate: SupplyWorkCandidate) -> object: ...


class SupplyRecoveryPass(Protocol):
    async def recover_once(self) -> object: ...


MetadataCandidateLoader = Callable[
    [frozenset[int], datetime],
    Awaitable[tuple[SupplyWorkCandidate, ...]],
]


class _RejectUnexpectedPrerequisiteExecutor:
    """Fail orphaned prerequisite rows that current production policy never creates."""

    async def execute_prerequisite(self, work) -> PrerequisiteExecutionResult:
        return PrerequisiteExecutionResult(
            error=(
                f"unsupported prerequisite resource_kind={work.resource_kind!r}; "
                "current supply policy checkpoints metadata directly on its run"
            )
        )


class SharedSupplyService:
    """Own startup reconciliation, one dispatcher, and a bounded worker pool."""

    def __init__(
        self,
        *,
        store: ServiceRepo,
        shared_inventory: SharedInventoryRepo,
        db_manager: DBManager,
        candidate_executor: SupplyCandidateExecutor,
        recovery: SupplyRecoveryPass | None = None,
        recovery_card_executor: SupplyCardExecutor | None = None,
        initial_anchor_bootstrap_size: int = DEFAULT_INITIAL_ANCHOR_BOOTSTRAP_SIZE,
        anchor_prefetch_ahead: int = DEFAULT_ANCHOR_PREFETCH_AHEAD,
        worker_count: int = DEFAULT_SUPPLY_WORKER_COUNT,
        pair_batch_cap: int = DEFAULT_SUPPLY_PAIR_BATCH_CAP,
        poll_interval_sec: float = DEFAULT_SUPPLY_POLL_INTERVAL_SEC,
        reconcile_interval_sec: float = DEFAULT_DEMAND_RECONCILE_INTERVAL_SEC,
        requester_namespace: str = "yki-shared-supply-v1",
        demand_forwarder: DemandForwarder | None = None,
        anchor_candidate_loader: MetadataCandidateLoader | None = None,
        metadata_candidate_loader: MetadataCandidateLoader | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        if not 1 <= worker_count <= 32:
            raise ValueError("supply worker count must be between 1 and 32")
        if poll_interval_sec <= 0:
            raise ValueError("supply poll interval must be positive")
        if reconcile_interval_sec <= 0:
            raise ValueError("demand reconcile interval must be positive")
        self._store = store
        self._shared_inventory = shared_inventory
        self._db_manager = db_manager
        self._candidate_executor = candidate_executor
        self._anchor_policy = AnchorFrontierPolicy(
            initial_bootstrap_size=initial_anchor_bootstrap_size,
            prefetch_ahead=anchor_prefetch_ahead,
        )
        self._worker_count = worker_count
        self._pair_batch_cap = pair_batch_cap
        self._poll_interval_sec = poll_interval_sec
        self._reconcile_interval_sec = reconcile_interval_sec
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._anchor_candidate_loader = anchor_candidate_loader
        self._metadata_candidate_loader = metadata_candidate_loader
        self._process_owner = f"proc-{uuid.uuid4().hex[:12]}"
        self._forwarder = demand_forwarder or DemandForwarder(
            db_manager=db_manager,
            shared_repo=shared_inventory,
            service_repo=store,
            requester_namespace=requester_namespace,
        )
        if recovery is None and recovery_card_executor is None:
            raise ValueError("recovery_card_executor is required when recovery is not supplied")
        self._recovery = recovery or StableSupplyRecoveryService(
            store=store,
            card_driver=SupplyCardWorkDriver(store),
            card_executor=recovery_card_executor,
            prerequisite_driver=SupplyPrerequisiteWorkDriver(store),
            prerequisite_executor=_RejectUnexpectedPrerequisiteExecutor(),
            process_owner=self._process_owner,
        )
        self._dispatcher = DurableSupplyDispatcher(
            service_repo=store,
            candidate_loader=self._load_candidates,
            pair_batch_cap=pair_batch_cap,
        )
        self._queue: asyncio.Queue[SupplyWorkCandidate | object] = asyncio.Queue(
            maxsize=max(worker_count, worker_count * pair_batch_cap)
        )
        self._queued_keys: set[str] = set()
        self._retry_not_before: dict[str, float] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._start_lock = asyncio.Lock()
        self._close_lock = asyncio.Lock()
        self._reconcile_lock = asyncio.Lock()
        self._next_reconcile_at: float | None = None
        self._started = False
        self._closing = False
        self._store_closed = False

    @property
    def worker_count(self) -> int:
        return self._worker_count

    @property
    def finite_anchor_policy(self) -> AnchorFrontierPolicy:
        return self._anchor_policy

    @property
    def closing(self) -> bool:
        return self._closing

    async def start(self) -> None:
        """Initialize schemas and reconcile durable state before dispatch."""
        async with self._start_lock:
            if self._started or self._closing:
                return
            await self._initialize_schemas()
            await self._recovery.recover_once()
            await self.reconcile()
            if self._closing:
                return
            self._tasks["dispatcher"] = asyncio.create_task(
                self._dispatch_loop(),
                name="supply:dispatcher",
            )
            for index in range(self._worker_count):
                self._tasks[f"worker:{index}"] = asyncio.create_task(
                    self._worker_loop(index),
                    name=f"supply:worker:{index}",
                )
            self._started = True
            LOGGER.info(
                "Shared supply started workers=%d initial_anchor_target=%d anchor_ahead=%d",
                self._worker_count,
                self._anchor_policy.initial_bootstrap_size,
                self._anchor_policy.prefetch_ahead,
            )

    async def reconcile(self) -> tuple[DemandForwardingResult, DemandForwardingResult]:
        """Forward durable outboxes, then reconcile every managed user DB."""
        forwarded, reconciled = await self._reconcile_durable_demand()
        self.wake()
        return forwarded, reconciled

    async def _reconcile_durable_demand(
        self,
    ) -> tuple[DemandForwardingResult, DemandForwardingResult]:
        async with self._reconcile_lock:
            now = self._now()
            try:
                forwarded = await self._forwarder.forward_pending_outboxes(now=now)
                reconciled = await self._forwarder.reconcile_all_managed_users(now=now)
                return forwarded, reconciled
            finally:
                self._next_reconcile_at = (
                    asyncio.get_running_loop().time() + self._reconcile_interval_sec
                )

    def wake(self) -> None:
        """Reduce dispatch latency without becoming a correctness dependency."""
        self._dispatcher.wake()

    async def request_lemma_high_watermark(self, *, pair_id: int, rank: int) -> int:
        high_watermark = await self._shared_inventory.advance_requested_high_watermark(
            pair_id,
            rank,
        )
        self.wake()
        return high_watermark

    async def request_form_demand(
        self,
        *,
        pair_id: int,
        learning_item_id: int,
        requester_key: str,
        request_generation: str,
        source_key: str,
        urgency: int,
        lease_expires_at: str,
    ) -> None:
        await self._store.upsert_form_supply_demand_source(
            pair_id=pair_id,
            learning_item_id=learning_item_id,
            requester_key=requester_key,
            request_generation=request_generation,
            source_key=source_key,
            urgency=urgency,
            lease_expires_at=lease_expires_at,
            now=self._now().isoformat(),
        )
        self.wake()

    async def clear_user(self, user_id: int) -> bool:
        """Withdraw central demand and delete the learner DB under reconciliation exclusion."""
        if self._closing:
            raise RuntimeError("shared supply is closing; user withdrawal was not performed")
        async with self._reconcile_lock:
            if self._closing:
                raise RuntimeError("shared supply is closing; user withdrawal was not performed")
            await self._forwarder.withdraw_user(user_id, now=self._now())
            await self._db_manager.delete_user(user_id)
        self.wake()
        return True

    async def dispatch_once(self) -> DispatchBatch:
        """Run one durable selection step and enqueue each non-duplicate item."""
        if self._closing:
            return DispatchBatch(None, None, (), "service_closing", 0)
        batch = await self._dispatcher.dispatch_once(now=self._now())
        supply_state = (
            await self._shared_inventory.get_pair_supply_state(batch.pair_id)
            if batch.pair_id is not None
            else None
        )
        emit_event(
            LOGGER,
            "supply_dispatch",
            log_level=(
                logging.DEBUG
                if batch.reason_code == "no_dispatchable_supply_work"
                else logging.INFO
            ),
            **supply_dispatch_fields(
                batch,
                high_watermark=(
                    supply_state.requested_lemma_high_watermark if supply_state else None
                ),
                ready_frontier=(supply_state.ready_anchor_frontier if supply_state else None),
            ),
        )
        for candidate in batch.candidates:
            if candidate.candidate_key in self._queued_keys:
                continue
            self._queued_keys.add(candidate.candidate_key)
            await self._queue.put(candidate)
        return batch

    async def stop(self) -> None:
        """Stop dispatch and workers while leaving the shared service store open."""
        async with self._close_lock:
            await self._stop_locked()

    async def close(self) -> None:
        """Stop the facade and close its store when it is the standalone owner."""
        async with self._close_lock:
            await self._stop_locked()
            if not self._store_closed:
                await self._store.close()
                self._store_closed = True

    async def _stop_locked(self) -> None:
        if self._closing:
            return
        self._closing = True
        dispatcher = self._tasks.pop("dispatcher", None)
        if dispatcher is not None and not dispatcher.done():
            dispatcher.cancel()
            with suppress(asyncio.CancelledError):
                await dispatcher

        self._discard_unclaimed_queue_items()
        workers = list(self._tasks.values())
        for _ in workers:
            await self._queue.put(_STOP)
        done: set[asyncio.Task[None]] = set()
        pending: set[asyncio.Task[None]] = set(workers)
        if workers:
            done, pending = await asyncio.wait(
                workers,
                timeout=DEFAULT_SUPPLY_CLOSE_TIMEOUT_SEC,
            )
        for task in pending:
            task.cancel()
        if pending:
            cancelled_done, pending = await asyncio.wait(
                pending,
                timeout=DEFAULT_SUPPLY_CLOSE_TIMEOUT_SEC,
            )
            done.update(cancelled_done)
        for task in done:
            if not task.cancelled():
                _ = task.exception()
        self._tasks.clear()
        async with self._reconcile_lock:
            if not pending:
                await self._store.release_supply_work_leases(self._process_owner)
            else:
                LOGGER.warning(
                    "Supply shutdown cancelled %d stuck workers; leases remain fenced by TTL",
                    len(pending),
                )

    async def _initialize_schemas(self) -> None:
        await self._store.get_supply_dispatch_state()
        await self._shared_inventory.list_active_learning_pair_ids()

    async def _load_candidates(self, lane: SupplyLane) -> tuple[SupplyWorkCandidate, ...]:
        now = self._now()
        loop_time = asyncio.get_running_loop().time()
        for key, retry_at in tuple(self._retry_not_before.items()):
            if retry_at <= loop_time:
                self._retry_not_before.pop(key, None)
        active = frozenset(await self._shared_inventory.list_active_learning_pair_ids())
        if lane == "demand":
            demands = await self._store.list_dispatchable_form_demands(now=now.isoformat())
            candidates = demand_candidates(demands, active_pair_ids=active)
        elif lane == "anchor" and self._anchor_candidate_loader is not None:
            candidates = await self._anchor_candidate_loader(active, now)
        elif lane == "anchor":
            anchor_candidates: list[SupplyWorkCandidate] = []
            for pair_id in sorted(active):
                supply_state = await self._shared_inventory.get_pair_supply_state(pair_id)
                target_rank = finite_anchor_target(
                    supply_state.requested_lemma_high_watermark,
                    policy=self._anchor_policy,
                )
                planned = plan_anchor_supply(
                    supply_state=supply_state,
                    ranks=await self._shared_inventory.list_pair_anchor_ranks(
                        pair_id,
                        through_rank=target_rank,
                    ),
                    now=now,
                    policy=self._anchor_policy,
                )
                candidate = anchor_candidate(
                    planned,
                    active_pair_ids=active,
                    requested_at=now,
                )
                if candidate is not None:
                    anchor_candidates.append(candidate)
            candidates = tuple(anchor_candidates)
        elif self._metadata_candidate_loader is not None:
            candidates = await self._metadata_candidate_loader(active, now)
        else:
            candidates = ()
        return tuple(
            candidate
            for candidate in candidates
            if (lane == "demand" or candidate.pair_id in active)
            and candidate.candidate_key not in self._queued_keys
            and candidate.candidate_key not in self._retry_not_before
        )

    async def _dispatch_loop(self) -> None:
        while not self._closing:
            loop = asyncio.get_running_loop()
            if self._next_reconcile_at is None or loop.time() >= self._next_reconcile_at:
                try:
                    await self._reconcile_durable_demand()
                except asyncio.CancelledError:
                    raise
                except Exception:
                    LOGGER.exception("Periodic durable-demand reconciliation failed")
            try:
                batch = await self.dispatch_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                LOGGER.exception("Shared supply dispatch cycle failed")
                await self._dispatcher.wait_for_wake_or_periodic_tick(self._poll_interval_sec)
                continue
            if not batch.candidates:
                await self._dispatcher.wait_for_wake_or_periodic_tick(self._poll_interval_sec)
            else:
                await asyncio.sleep(0)

    async def _worker_loop(self, index: int) -> None:
        while True:
            queued = await self._queue.get()
            if queued is _STOP:
                self._queue.task_done()
                return
            candidate = queued
            assert isinstance(candidate, SupplyWorkCandidate)
            started_at = time.monotonic()
            work_outcome = "completed"
            work_result: SupplyCardResult | None = None
            retry_reason = ""
            retry_not_before: str | None = None
            retry_delay_seconds: float | None = None
            error_type = ""
            error_text = ""
            try:
                if self._closing:
                    continue
                outcome = self._candidate_executor(candidate)
                if inspect.isawaitable(outcome):
                    outcome = await outcome
                if isinstance(outcome, SupplyCardResult):
                    work_result = outcome
                    work_outcome = outcome.status
            except asyncio.CancelledError:
                raise
            except SupplyWorkRetryLater as exc:
                work_outcome = "deferred"
                retry_reason = str(exc)
                retry_delay_seconds = DEFAULT_SUPPLY_FAILURE_BACKOFF_SEC
                retry_not_before = (
                    self._now() + timedelta(seconds=DEFAULT_SUPPLY_FAILURE_BACKOFF_SEC)
                ).isoformat()
                self._retry_not_before[candidate.candidate_key] = (
                    asyncio.get_running_loop().time() + DEFAULT_SUPPLY_FAILURE_BACKOFF_SEC
                )
            except Exception as exc:
                work_outcome = "failed"
                error_type = type(exc).__name__
                error_text = str(exc)
                retry_reason = "unhandled_exception"
                retry_delay_seconds = DEFAULT_SUPPLY_FAILURE_BACKOFF_SEC
                retry_not_before = (
                    self._now() + timedelta(seconds=DEFAULT_SUPPLY_FAILURE_BACKOFF_SEC)
                ).isoformat()
                self._retry_not_before[candidate.candidate_key] = (
                    asyncio.get_running_loop().time() + DEFAULT_SUPPLY_FAILURE_BACKOFF_SEC
                )
                LOGGER.exception(
                    "Supply worker failed worker=%d candidate=%s",
                    index,
                    candidate.candidate_key,
                )
            finally:
                emit_event(
                    LOGGER,
                    "supply_work",
                    **supply_work_fields(
                        candidate,
                        outcome=work_outcome,
                        latency_seconds=time.monotonic() - started_at,
                        result=work_result,
                        worker_index=index,
                        retry_reason=retry_reason,
                        retry_not_before=retry_not_before,
                        retry_delay_seconds=retry_delay_seconds,
                        error_type=error_type,
                        error_text=error_text,
                    ),
                )
                self._queued_keys.discard(candidate.candidate_key)
                self._queue.task_done()

    def _discard_unclaimed_queue_items(self) -> None:
        while True:
            try:
                queued = self._queue.get_nowait()
            except asyncio.QueueEmpty:
                return
            if isinstance(queued, SupplyWorkCandidate):
                self._queued_keys.discard(queued.candidate_key)
            self._queue.task_done()
