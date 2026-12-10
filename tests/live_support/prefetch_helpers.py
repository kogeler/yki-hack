"""Reusable helpers and spies for stable-supply live tests and offline guards.

Extracted from ``tests/live/test_prefetch_pipeline_live.py`` so the offline guard
tests import a stable support API instead of private symbols from a test module.
No test functions live here.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from yki.db.service_repo import ServiceRepo
from yki.defaults import DEFAULT_REASONING_EFFORT
from yki.llm.client import (
    LLM_TRANSPORT_PROVIDER_DEFAULT,
    LLMClient,
    LLMProviderCapabilities,
    LLMTransport,
)
from yki.llm.prompt_spec import PromptSpec
from yki.llm.thread_scope import LLMThreadScope

LIVE_WAIT_FOR_INVENTORY_TIMEOUT_SEC = 21600.0  # 6 hours per wait call
# A completed round with zero cards is followed by the next round within the
# service loop interval; only a condition stable longer than this gap means the
# pipeline is actually done without a card.
TERMINAL_NO_CARD_GRACE_SEC = 60.0
_TERMINAL_RUN_STATUSES = frozenset({"completed", "failed"})


class _SpyLLM:
    """Thin spy wrapper to observe live LLM call parameters on top of a real client."""

    def __init__(self, inner: LLMClient) -> None:
        self._inner = inner
        self.call_log: list[dict[str, Any]] = []
        self.check_log: list[dict[str, Any]] = []
        self.cancel_log: list[dict[str, Any]] = []

    @property
    def provider_label(self) -> str:
        return getattr(self._inner, "provider_label", "unknown")

    @property
    def capabilities(self) -> LLMProviderCapabilities:
        return self._inner.capabilities

    @property
    def max_output_tokens_retry_ceiling(self) -> int:
        # Forwarded so the prefetch token-budget clamp (FF03.4) takes the same
        # branch in live as in production, where the client is unwrapped.
        return self._inner.max_output_tokens_retry_ceiling

    def create_batch_collector(self, **kwargs):
        factory = getattr(self._inner, "create_batch_collector", None)
        if not callable(factory):
            raise AttributeError("Wrapped LLM client does not expose create_batch_collector()")
        return factory(**kwargs)

    async def resume_batch_job(self, *args, **kwargs):
        return await self._inner.resume_batch_job(*args, **kwargs)

    async def check_batch_job_state(self, *args, **kwargs):
        # Delegated so hasattr-gated reconciliation paths run in live exactly
        # as in production (the wrapper must not hide the runtime surface).
        self.check_log.append({"args": args, "kwargs": kwargs})
        return await self._inner.check_batch_job_state(*args, **kwargs)

    async def cancel_batch_job(self, *args, **kwargs):
        # Delegated so orphaned-job cancellation (hasattr-gated) is not
        # silently skipped in live nodeids that use this spy.
        self.cancel_log.append({"args": args, "kwargs": kwargs})
        return await self._inner.cancel_batch_job(*args, **kwargs)

    async def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        schema,
        *,
        max_tokens: int,
        effort: str = DEFAULT_REASONING_EFFORT,
        previous_response_id: str | None = None,
        prompt_cache_key: str | None = None,
        transport: LLMTransport = LLM_TRANSPORT_PROVIDER_DEFAULT,
        thread_scope: LLMThreadScope | None = None,
        prompt_spec: PromptSpec | None = None,
    ):
        self.call_log.append(
            {
                "schema": schema.__name__,
                "effort": effort,
                "prompt_cache_key": prompt_cache_key,
                "previous_response_id": previous_response_id,
                "user_prompt": user_prompt,
                "transport": transport,
                "thread_scope": thread_scope,
                "prompt_spec": prompt_spec,
            }
        )
        return await self._inner.generate(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            schema=schema,
            effort=effort,
            max_tokens=max_tokens,
            previous_response_id=previous_response_id,
            prompt_cache_key=prompt_cache_key,
            transport=transport,
            thread_scope=thread_scope,
            prompt_spec=prompt_spec,
        )


class _BatchOnlySpyLLM:
    """Wrapper over real LLM that logs all calls and resume_batch_job invocations."""

    def __init__(self, inner: LLMClient) -> None:
        self._inner = inner
        self.call_log: list[dict[str, Any]] = []
        self.resume_log: list[dict[str, Any]] = []
        self.check_log: list[dict[str, Any]] = []
        self.cancel_log: list[dict[str, Any]] = []

    @property
    def provider_label(self) -> str:
        return getattr(self._inner, "provider_label", "unknown")

    @property
    def capabilities(self) -> LLMProviderCapabilities:
        return self._inner.capabilities

    @property
    def max_output_tokens_retry_ceiling(self) -> int:
        # Forwarded so the prefetch token-budget clamp (FF03.4) takes the same
        # branch in live as in production, where the client is unwrapped.
        return self._inner.max_output_tokens_retry_ceiling

    def create_batch_collector(self, **kwargs):
        factory = getattr(self._inner, "create_batch_collector", None)
        if not callable(factory):
            raise AttributeError("Wrapped LLM client does not expose create_batch_collector()")
        return factory(**kwargs)

    async def resume_batch_job(self, *args, **kwargs):
        self.resume_log.append({"args": args, "kwargs": kwargs})
        return await self._inner.resume_batch_job(*args, **kwargs)

    async def check_batch_job_state(self, *args, **kwargs):
        # Logged + delegated so startup checkpoint reconciliation (P30/C18) is
        # exercised in live recovery instead of being skipped by the wrapper.
        self.check_log.append({"args": args, "kwargs": kwargs})
        return await self._inner.check_batch_job_state(*args, **kwargs)

    async def cancel_batch_job(self, *args, **kwargs):
        self.cancel_log.append({"args": args, "kwargs": kwargs})
        return await self._inner.cancel_batch_job(*args, **kwargs)

    async def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        schema,
        *,
        max_tokens: int,
        effort: str = DEFAULT_REASONING_EFFORT,
        previous_response_id: str | None = None,
        prompt_cache_key: str | None = None,
        transport: LLMTransport = LLM_TRANSPORT_PROVIDER_DEFAULT,
        thread_scope: LLMThreadScope | None = None,
        prompt_spec: PromptSpec | None = None,
    ):
        self.call_log.append(
            {
                "schema": schema.__name__,
                "effort": effort,
                "prompt_cache_key": prompt_cache_key,
                "transport": transport,
                "thread_scope": thread_scope,
                "prompt_spec": prompt_spec,
            }
        )
        return await self._inner.generate(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            schema=schema,
            effort=effort,
            max_tokens=max_tokens,
            previous_response_id=previous_response_id,
            prompt_cache_key=prompt_cache_key,
            transport=transport,
            thread_scope=thread_scope,
            prompt_spec=prompt_spec,
        )


class _VertexJobEvidenceRegistrar:
    """Per-test registry of service DB paths for orphaned-Vertex-job evidence.

    Live tests register every service DB they submit batch jobs through; on a
    failed/errored test the ``vertex_job_evidence`` fixture collects all
    persisted jobs from those DBs into the run artifacts. A failed batch
    nodeid leaves submitted Vertex jobs alive with no consumer, and D3 cleanup
    (LT26 evidence-before-cleanup) needs their names without grepping raw logs.
    """

    def __init__(self) -> None:
        self.entries: list[tuple[str, Path]] = []

    def register(self, label: str, service_db_path: Path) -> None:
        self.entries.append((label, Path(service_db_path)))

    async def collect(self) -> list[dict[str, Any]]:
        jobs: list[dict[str, Any]] = []
        for label, db_path in self.entries:
            if not db_path.exists():
                continue
            probe_store = ServiceRepo(db_path)
            try:
                for run_row in await probe_store.list_supply_runs():
                    for job in await probe_store.find_batch_jobs_for_run(run_row.id):
                        if not job.vertex_job_name:
                            continue
                        jobs.append(
                            {
                                "case": label,
                                "vertex_job_name": job.vertex_job_name,
                                "status": job.status,
                                "run_id": job.run_id,
                                "stage_key": job.stage_key,
                            }
                        )
            finally:
                await probe_store.close()
        return jobs


async def _wait_for_ready_inventory(
    shared_inventory,
    *,
    pair_id: int,
    timeout_sec: float = LIVE_WAIT_FOR_INVENTORY_TIMEOUT_SEC,
    store: ServiceRepo | None = None,
    terminal_grace_sec: float = TERMINAL_NO_CARD_GRACE_SEC,
) -> None:
    """Wait for ready inventory; fail fast when supply finished empty.

    Without *store* this can only distinguish "card" from "timeout", so a run
    that ends terminally with zero cards (quality-gate exhaustion, terminal
    stage failure) silently burns the whole multi-hour wait. With *store* the
    wait also fails as soon as every known prefetch run has stayed terminal
    with no card for *terminal_grace_sec* (long enough to rule out the gap
    before a follow-up round starts).
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_sec
    terminal_since: float | None = None
    while True:
        if await shared_inventory.ready_count(pair_id=pair_id) >= 1:
            return
        if store is not None:
            statuses = [
                run.status for run in await store.list_supply_runs() if run.pair_id == pair_id
            ]
            if statuses and all(status in _TERMINAL_RUN_STATUSES for status in statuses):
                if terminal_since is None:
                    terminal_since = loop.time()
                elif loop.time() - terminal_since >= terminal_grace_sec:
                    raise AssertionError(
                        f"All {len(statuses)} prefetch runs are terminal "
                        f"({sorted(set(statuses))}) but no ready inventory exists "
                        f"pair_id={pair_id} — the pipeline "
                        "finished without producing a card"
                    )
            else:
                terminal_since = None
        if loop.time() >= deadline:
            raise AssertionError(f"Timed out waiting for ready inventory pair_id={pair_id}")
        await asyncio.sleep(0.5)


async def _wait_for_supply_run_completed(
    store: ServiceRepo,
    *,
    run_id: int,
    timeout_sec: float = 120.0,
) -> None:
    """Wait until a recovered run has finished its bookkeeping after saving a card."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_sec
    last_status = "<missing>"
    last_error = ""
    while True:
        run_row = await store.get_supply_run(run_id)
        if run_row is None:
            last_status = "<missing>"
        else:
            last_status = run_row.status
            last_error = run_row.error_text
            if run_row.status == "completed":
                return
            if run_row.status == "failed":
                raise AssertionError(
                    f"Prefetch run {run_id} failed while waiting for completion: "
                    f"{run_row.error_text}"
                )
        if loop.time() >= deadline:
            raise AssertionError(
                f"Timed out waiting for prefetch run {run_id} to complete; "
                f"last_status={last_status!r} error={last_error!r}"
            )
        await asyncio.sleep(0.5)


async def _collect_succeeded_stage_calls(store: ServiceRepo) -> list:
    """Return all succeeded stage_calls across all known prefetch runs."""
    calls: list[Any] = []
    for run_row in await store.list_supply_runs():
        for sc in await store.find_stage_calls_for_run(run_row.id):
            if sc.status == "succeeded":
                calls.append(sc)
    return calls


async def _assert_no_duplicate_batch_submits(
    store: ServiceRepo,
    *,
    label: str,
    max_batch_jobs: int | None = None,
) -> None:
    """Falsifiable single-submit budget over persisted ``prefetch_batch_jobs``.

    Asserting uniqueness of succeeded ``(stage_key, attempt_no)`` stage calls is
    vacuous — the schema already enforces ``UNIQUE(run_id, stage_key,
    attempt_no)``. A real runaway re-submit is visible in the batch-job table
    instead: a ``(run_id, stage_key)`` accumulates more Vertex batch rows than
    it has persisted stage-call attempts (a resume reuses the existing row, a
    legitimate bounded retry bumps ``attempt_no`` first). ``max_batch_jobs``
    additionally bounds the whole store by the recorded per-nodeid budget so a
    submit storm cannot pass green.
    """
    total_rows = 0
    for run_row in await store.list_supply_runs():
        run_jobs = await store.find_batch_jobs_for_run(run_row.id)
        total_rows += len(run_jobs)

        max_attempt_by_stage: dict[str, int] = {}
        for sc in await store.find_stage_calls_for_run(run_row.id):
            current = max_attempt_by_stage.get(sc.stage_key, 0)
            max_attempt_by_stage[sc.stage_key] = max(current, sc.attempt_no)

        jobs_by_stage: dict[str, list[Any]] = {}
        for job in run_jobs:
            jobs_by_stage.setdefault(job.stage_key, []).append(job)

        for stage_key, jobs in sorted(jobs_by_stage.items()):
            allowed = max(max_attempt_by_stage.get(stage_key, 0), 1)
            assert len(jobs) <= allowed, (
                f"[{label}] run_id={run_row.id} stage={stage_key}: {len(jobs)} Vertex "
                f"batch rows exceed {allowed} persisted stage-call attempt(s) — "
                f"duplicate submit: "
                f"{[(job.vertex_job_name, job.status) for job in jobs]}"
            )

    if max_batch_jobs is not None:
        assert total_rows <= max_batch_jobs, (
            f"[{label}] {total_rows} persisted batch jobs exceed the recorded "
            f"nodeid budget of {max_batch_jobs}"
        )


async def _assert_observability_populated(
    store: ServiceRepo,
    *,
    trace_db_path: Path | None = None,
) -> None:
    """Verify observability tables are populated after a prefetch run.

    Checks that prefetch_stage_calls, prefetch_flow_events are consistent
    with the observability contract (C5, C7-C9, C14). Recovery-event
    assertions live inline in the recovery live test (scoped to the recovered
    run), not here — this helper iterates ALL completed runs, including ones
    that legitimately have no recovery events.

    If *trace_db_path* is provided, cross-references trace_ids from
    service.sqlite against llm_trace.sqlite (contract C14).
    """
    import aiosqlite

    run_ids = [run.id for run in await store.list_supply_runs() if run.status == "completed"]
    assert run_ids, "No completed prefetch_runs found — observability not populated"

    trace_ids_to_verify: list[tuple[int, str, str]] = []  # (run_id, stage_key, trace_id)

    for run_id in run_ids:
        stage_calls = await store.find_stage_calls_for_run(run_id)
        assert len(stage_calls) >= 1, f"run_id={run_id}: no stage_calls found"

        for sc in stage_calls:
            if sc.status == "succeeded":
                assert sc.trace_id, (
                    f"run_id={run_id} stage={sc.stage_key} attempt={sc.attempt_no}: "
                    f"succeeded stage_call missing trace_id"
                )
                assert sc.finished_at is not None, (
                    f"run_id={run_id} stage={sc.stage_key} attempt={sc.attempt_no}: "
                    f"succeeded stage_call missing finished_at"
                )
                trace_ids_to_verify.append((run_id, sc.stage_key, sc.trace_id))

        flow_events = await store.get_run_flow_events(run_id)
        state_transitions = [e for e in flow_events if e.event_kind == "state_transition"]
        assert len(state_transitions) >= 2, (
            f"run_id={run_id}: expected ≥2 state_transition events, got {len(state_transitions)}"
        )

    # Cross-reference trace_ids with llm_trace.sqlite
    if trace_db_path is not None and trace_ids_to_verify:
        async with aiosqlite.connect(trace_db_path) as trace_db:
            for run_id, stage_key, trace_id in trace_ids_to_verify:
                async with trace_db.execute(
                    "SELECT 1 FROM llm_trace_entries WHERE trace_id = ?",
                    (trace_id,),
                ) as cursor:
                    row = await cursor.fetchone()
                    assert row is not None, (
                        f"run_id={run_id} stage={stage_key}: "
                        f"trace_id={trace_id} not found in llm_trace.sqlite"
                    )
