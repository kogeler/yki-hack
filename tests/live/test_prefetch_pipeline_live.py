"""Focused real-provider acceptance for stable shared supply."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tests.live_support.prefetch_helpers import (
    _BatchOnlySpyLLM,
    _SpyLLM,
    _assert_no_duplicate_batch_submits,
)
from yki.config import Settings
from yki.core.lemma_form_catalog import LemmaFormCatalog
from yki.core.models import Mode
from yki.core.prefetch.frontier import finite_anchor_target, plan_anchor_supply
from yki.core.prefetch.runtime import RuntimeSupplyAdapter, RuntimeSupplyTuning
from yki.core.prefetch.supply_planner import SupplyWorkCandidate, anchor_candidate
from yki.core.prefetch.supply_recovery import StableSupplyRecoveryService
from yki.core.prefetch.supply_work import (
    SupplyCardWorkDriver,
    SupplyPrerequisiteWorkDriver,
    SupplyWorkRetryLater,
)
from yki.core.themes import ThemeCatalog
from yki.db.manager import DBManager
from yki.db.service_repo import ServiceRepo
from yki.db.shared_inventory_repo import SharedInventoryRepo
from yki.defaults import (
    DEFAULT_ANCHOR_CANDIDATE_MAX_FAILURES,
    DEFAULT_CONTENT_POLICY_VERSION,
    DEFAULT_SUPPLY_FAILURE_BACKOFF_SEC,
)
from yki.korp.client import HttpKorpClient
from yki.llm.client import LLMClient

pytestmark = [pytest.mark.live_api]
TOPIC_ID = "shopping.grocery_store"
MAX_LIVE_QUALITY_CYCLES = DEFAULT_ANCHOR_CANDIDATE_MAX_FAILURES + 2


class _CrashAfterActivation(BaseException):
    pass


class _CrashDuringRecordedBatchResume(BaseException):
    pass


class _NoPrerequisiteExecutor:
    async def execute_prerequisite(self, work):
        raise SupplyWorkRetryLater(f"unexpected prerequisite work {work.id}")


class _LiveClock:
    def __init__(self) -> None:
        self._value = datetime.now(timezone.utc)

    def __call__(self) -> datetime:
        return self._value

    def advance_past_failure_backoff(self) -> None:
        self._value += timedelta(seconds=DEFAULT_SUPPLY_FAILURE_BACKOFF_SEC + 1)


def _tuning(settings: Settings) -> RuntimeSupplyTuning:
    return RuntimeSupplyTuning(
        provider=settings.llm_provider,
        effort=settings.reasoning_effort,
        topic_seeds_effort=settings.topic_seeds_reasoning_effort,
        unit_max_tokens=settings.prefetch_unit_max_output_tokens,
        topic_seeds_max_tokens=settings.topic_seeds_max_output_tokens,
        lemma_type_max_tokens=settings.lemma_type_max_output_tokens,
        lemma_forms_max_tokens=settings.lemma_forms_max_output_tokens,
    )


def _batch_collector(settings: Settings, llm: LLMClient):
    if settings.llm_provider != "google":
        return None
    return llm.create_batch_collector(
        gcs_bucket_name=settings.google_batch_gcs_bucket,
        poll_interval_sec=settings.google_batch_poll_interval_sec,
    )


def _runtime(
    *,
    settings: Settings,
    store: ServiceRepo,
    shared: SharedInventoryRepo,
    llm: LLMClient,
    themes: ThemeCatalog,
    korp: HttpKorpClient,
    finalization_hook=None,
    clock: _LiveClock | None = None,
) -> RuntimeSupplyAdapter:
    return RuntimeSupplyAdapter(
        store=store,
        shared=shared,
        llm=llm,
        themes=themes,
        form_catalog=LemmaFormCatalog.load(),
        korp=korp,
        tuning=_tuning(settings),
        batch_collector=_batch_collector(settings, llm),
        finalization_hook=finalization_hook,
        now=clock,
    )


async def _case_repositories(tmp_path: Path, settings: Settings):
    store = ServiceRepo(tmp_path / "service.sqlite")
    shared = SharedInventoryRepo(tmp_path / "shared_inventory.sqlite")
    db_manager = DBManager(tmp_path / "users")
    themes = ThemeCatalog.load()
    topic = themes.get_topic(TOPIC_ID)
    assert topic is not None
    pair = await shared.ensure_learning_pair(
        topic_id=topic.id,
        mode=Mode.YKI,
        cefr_level=topic.cefr,
    )
    await shared.replace_active_learning_pairs({pair.id: 1})
    korp = HttpKorpClient(
        base_url=settings.korp_base_url,
        frequency_strategy=settings.korp_frequency_strategy,
    )
    return store, shared, db_manager, themes, pair, korp


def _anchor_candidate(pair_id: int) -> SupplyWorkCandidate:
    return SupplyWorkCandidate(
        candidate_key=f"anchor:{pair_id}:1:reserve",
        lane="anchor",
        pair_id=pair_id,
        urgency=6,
        requested_at=datetime.now(timezone.utc),
        learning_rank=1,
        action="reserve",
    )


async def _next_anchor_candidate(
    shared: SharedInventoryRepo,
    pair_id: int,
    *,
    now: datetime | None = None,
) -> SupplyWorkCandidate:
    now = now or datetime.now(timezone.utc)
    state = await shared.get_pair_supply_state(pair_id)
    target = finite_anchor_target(state.requested_lemma_high_watermark)
    plan = plan_anchor_supply(
        supply_state=state,
        ranks=await shared.list_pair_anchor_ranks(pair_id, through_rank=target),
        now=now,
    )
    candidate = anchor_candidate(
        plan,
        active_pair_ids=frozenset({pair_id}),
        requested_at=now,
    )
    if candidate is None:
        pytest.fail(f"anchor planner produced no retry candidate: {plan.reason_code}")
    return candidate


async def _assert_default_content_policy(store: ServiceRepo, work_id: int) -> None:
    work = await store.get_supply_card_work(work_id)
    assert work is not None
    assert work.content_policy_version == DEFAULT_CONTENT_POLICY_VERSION


async def _assert_anchor_backoff_then_advance(
    shared: SharedInventoryRepo,
    pair_id: int,
    clock: _LiveClock,
) -> None:
    ranks = await shared.list_pair_anchor_ranks(pair_id, through_rank=1)
    assert ranks
    assert (
        ranks[0].not_before
        == (clock() + timedelta(seconds=DEFAULT_SUPPLY_FAILURE_BACKOFF_SEC)).isoformat()
    )
    blocked = plan_anchor_supply(
        supply_state=await shared.get_pair_supply_state(pair_id),
        ranks=ranks,
        now=clock(),
    )
    assert blocked.reason_code == "lowest_anchor_hole_backoff"
    clock.advance_past_failure_backoff()


async def _drive_anchor_until_saved(
    adapter: RuntimeSupplyAdapter,
    shared: SharedInventoryRepo,
    pair_id: int,
    clock: _LiveClock,
):
    for _cycle in range(MAX_LIVE_QUALITY_CYCLES):
        result = await adapter(await _next_anchor_candidate(shared, pair_id, now=clock()))
        if result is not None and result.saved:
            return result
        assert result is not None and result.status == "quality_rejected"
        await _assert_anchor_backoff_then_advance(shared, pair_id, clock)
    pytest.fail(f"anchor remained quality-rejected for {MAX_LIVE_QUALITY_CYCLES} cycles")


async def _drive_demand_until_saved(
    adapter: RuntimeSupplyAdapter,
    candidate: SupplyWorkCandidate,
    store: ServiceRepo,
    clock: _LiveClock,
):
    for _cycle in range(MAX_LIVE_QUALITY_CYCLES):
        result = await adapter(candidate)
        if result is not None and result.saved:
            return result
        assert result is not None and result.status == "quality_rejected"
        assert candidate.learning_item_id is not None
        demand = await store.get_form_supply_demand(
            candidate.pair_id,
            candidate.learning_item_id,
        )
        assert demand is not None and demand.status == "blocked"
        assert (
            demand.not_before
            == (clock() + timedelta(seconds=DEFAULT_SUPPLY_FAILURE_BACKOFF_SEC)).isoformat()
        )
        assert await store.list_dispatchable_form_demands(now=clock().isoformat()) == ()
        clock.advance_past_failure_backoff()
    pytest.fail(f"demand remained quality-rejected for {MAX_LIVE_QUALITY_CYCLES} cycles")


async def _recover(
    *,
    store: ServiceRepo,
    adapter: RuntimeSupplyAdapter,
):
    recovery = StableSupplyRecoveryService(
        store=store,
        card_driver=SupplyCardWorkDriver(store),
        card_executor=adapter.card_executor,
        prerequisite_driver=SupplyPrerequisiteWorkDriver(store),
        prerequisite_executor=_NoPrerequisiteExecutor(),
        process_owner="live-restart",
    )
    return await recovery.recover_once()


async def test_live_supply_demand_generates_inventory_and_advances_frontier(
    live_llm: LLMClient,
    live_settings: Settings,
    tmp_path: Path,
    vertex_job_evidence,
):
    """One real anchor advances F; one eligible non-anchor demand becomes ready."""
    store, shared, db_manager, themes, pair, korp = await _case_repositories(
        tmp_path, live_settings
    )
    vertex_job_evidence.register("stable_supply", tmp_path / "service.sqlite")
    clock = _LiveClock()
    adapter = _runtime(
        settings=live_settings,
        store=store,
        shared=shared,
        llm=live_llm,
        themes=themes,
        korp=korp,
        clock=clock,
    )
    try:
        anchor_result = await _drive_anchor_until_saved(adapter, shared, pair.id, clock)
        assert anchor_result.saved
        await _assert_default_content_policy(store, anchor_result.work_id)
        state = await shared.get_pair_supply_state(pair.id)
        assert state.ready_anchor_frontier == 1

        rows = await shared.list_inventory_admin_rows()
        demand_row = next(
            row
            for row in rows
            if row["pair_id"] == pair.id
            and row["learning_rank"] == 1
            and not row["is_anchor"]
            and row["availability_state"] == "planned"
        )
        now = clock()
        demand = await store.upsert_form_supply_demand_source(
            pair_id=pair.id,
            learning_item_id=int(demand_row["learning_item_id"]),
            requester_key="live-requester",
            request_generation="live-generation",
            source_key="live-demand-source",
            urgency=10,
            lease_expires_at=(now + timedelta(hours=1)).isoformat(),
            now=now.isoformat(),
        )
        demand_result = await _drive_demand_until_saved(
            adapter,
            SupplyWorkCandidate(
                candidate_key=f"demand:{demand.id}",
                lane="demand",
                pair_id=pair.id,
                urgency=demand.urgency,
                requested_at=now,
                learning_item_id=int(demand_row["learning_item_id"]),
                action="generate_card_content",
            ),
            store,
            clock,
        )
        assert demand_result.saved
        await _assert_default_content_policy(store, demand_result.work_id)
        hydrated = await shared.hydrate_items([int(demand_row["learning_item_id"])])
        assert int(demand_row["learning_item_id"]) in hydrated
        persisted = await store.get_form_supply_demand(
            pair.id, int(demand_row["learning_item_id"])
        )
        assert persisted is not None and persisted.status == "satisfied"
        await _assert_no_duplicate_batch_submits(store, label="stable_supply", max_batch_jobs=2)
    finally:
        await store.close()
        await shared.close()
        await db_manager.close_all()


async def test_live_supply_sequential_restart_reuses_saved_inventory(
    live_llm: LLMClient,
    live_settings: Settings,
    tmp_path: Path,
):
    """Restart after active-version save publishes without another LLM request."""
    store, shared, db_manager, themes, pair, korp = await _case_repositories(
        tmp_path, live_settings
    )
    spy = _SpyLLM(live_llm)
    clock = _LiveClock()

    async def crash_after_activation(step, work):
        if step == "content_activated":
            raise _CrashAfterActivation(f"crash after activation work={work.id}")

    first = _runtime(
        settings=live_settings,
        store=store,
        shared=shared,
        llm=spy,
        themes=themes,
        korp=korp,
        finalization_hook=crash_after_activation,
        clock=clock,
    )
    try:
        for _cycle in range(MAX_LIVE_QUALITY_CYCLES):
            try:
                result = await first(await _next_anchor_candidate(shared, pair.id, now=clock()))
            except _CrashAfterActivation:
                break
            assert result is not None and result.status == "quality_rejected"
            await _assert_anchor_backoff_then_advance(shared, pair.id, clock)
        else:
            pytest.fail(f"anchor remained quality-rejected for {MAX_LIVE_QUALITY_CYCLES} cycles")
        calls_before = len(spy.call_log)
        assert calls_before >= 4
        await store.release_supply_work_leases(first.lease_owner)

        restarted = _runtime(
            settings=live_settings,
            store=store,
            shared=shared,
            llm=spy,
            themes=themes,
            korp=korp,
            clock=clock,
        )
        recovered = await _recover(store=store, adapter=restarted)
        assert recovered.card_results and recovered.card_results[0].saved
        await _assert_default_content_policy(store, recovered.card_results[0].work_id)
        assert len(spy.call_log) == calls_before
        state = await shared.get_pair_supply_state(pair.id)
        assert state.ready_anchor_frontier == 1
    finally:
        await store.close()
        await shared.close()
        await db_manager.close_all()


async def test_live_supply_vertex_restart_collects_recorded_job_without_resubmit(
    live_llm: LLMClient,
    live_settings: Settings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    vertex_job_evidence,
):
    """Google restart resumes the one recorded Vertex job and never submits twice."""
    if live_settings.llm_provider != "google":
        pytest.fail("this nodeid requires LIVE_PROVIDER=google")
    store, shared, db_manager, themes, pair, korp = await _case_repositories(
        tmp_path, live_settings
    )
    service_path = tmp_path / "service.sqlite"
    vertex_job_evidence.register("vertex_restart", service_path)
    spy = _BatchOnlySpyLLM(live_llm)
    first = _runtime(
        settings=live_settings,
        store=store,
        shared=shared,
        llm=spy,
        themes=themes,
        korp=korp,
    )
    executor_type = type(first.card_executor._batch._transport)
    original_resume = executor_type.resume
    crashed = False

    async def crash_once(self, **kwargs):
        nonlocal crashed
        if not crashed:
            crashed = True
            raise _CrashDuringRecordedBatchResume("simulated process crash")
        return await original_resume(self, **kwargs)

    monkeypatch.setattr(executor_type, "resume", crash_once)
    try:
        with pytest.raises(_CrashDuringRecordedBatchResume):
            await first(_anchor_candidate(pair.id))
        jobs = []
        for run in await store.list_supply_runs():
            jobs.extend(await store.find_batch_jobs_for_run(run.id))
        assert len(jobs) == 1
        assert jobs[0].vertex_job_name
        await store.release_supply_work_leases(first.lease_owner)

        monkeypatch.setattr(executor_type, "resume", original_resume)
        restarted = _runtime(
            settings=live_settings,
            store=store,
            shared=shared,
            llm=spy,
            themes=themes,
            korp=korp,
        )
        recovered = await _recover(store=store, adapter=restarted)
        assert recovered.card_results and recovered.card_results[0].saved
        assert len(spy.resume_log) == 1
        await _assert_no_duplicate_batch_submits(
            store,
            label="vertex_restart",
            max_batch_jobs=1,
        )
    finally:
        await store.close()
        await shared.close()
        await db_manager.close_all()
