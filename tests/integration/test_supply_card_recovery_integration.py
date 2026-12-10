"""Crash-window and child-first recovery tests for stable supply-card work."""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from tests.supply_support import (
    FakeSupplyGenerator,
    FakeSupplyValidator,
    create_card_work,
    learning_unit,
    prepared_supply_target,
    supply_repos,
)
from yki.core.prefetch.supply_executor import (
    GeneratedPrerequisite,
    StablePrerequisiteCheckpointExecutor,
    StableSequentialSupplyExecutor,
)
from yki.core.prefetch.supply_recovery import StableSupplyRecoveryService
from yki.core.prefetch.supply_work import (
    PrerequisiteExecutionResult,
    SupplyCardWorkDriver,
    SupplyPrerequisiteWorkDriver,
)
from yki.llm.prompt_spec import LEARNING_UNIT_GENERATION, get_prompt_spec


class SimulatedCrash(BaseException):
    pass


@dataclass
class _PrerequisiteExecutor:
    async def execute_prerequisite(self, work):
        return PrerequisiteExecutionResult(checkpoint_json='{"ready":true}')


@dataclass
class _CountingPrerequisiteGenerator:
    calls: int = 0

    async def __call__(self, work):
        self.calls += 1
        return GeneratedPrerequisite(checkpoint={"ready": True})


async def test_sequential_checkpoint_replay_is_provider_neutral_but_retry_is_not(tmp_path):
    repos = supply_repos(tmp_path)
    target = await prepared_supply_target(repos.shared)
    running_work = await create_card_work(repos.store, target)
    prompt_spec = get_prompt_spec(LEARNING_UNIT_GENERATION)
    generator = FakeSupplyGenerator()
    executor = StableSequentialSupplyExecutor(
        store=repos.store,
        shared=repos.shared,
        generator=generator,
        validator=FakeSupplyValidator(),
        provider="codex",
    )
    try:
        await repos.store.create_stage_call(
            run_id=running_work.row.owner_run_id,
            card_work_id=running_work.row.id,
            stage_key=f"supply_card:{running_work.row.id}:generate",
            attempt_no=running_work.row.attempt_no,
            provider="openai",
            requested_transport="online",
            actual_transport="online",
            schema_name="LearningUnitOutput",
            prompt_task_id=prompt_spec.task_id,
            prompt_version=prompt_spec.semantic_version,
            prompt_fingerprint=prompt_spec.fingerprint,
            schema_hash=prompt_spec.schema_hash,
            custom_id=running_work.row.custom_id,
            status="running",
        )
        rejected = await executor.execute_generate(running_work.row)
        assert "stale execution identity" in rejected.error
        assert generator.calls == 0

        second_target = await prepared_supply_target(
            repos.shared,
            topic_id="topic.supply.second",
            rank=2,
            lemma="moi",
        )
        succeeded_work = await create_card_work(repos.store, second_target)
        replay_unit = learning_unit("moi")
        await repos.store.create_stage_call(
            run_id=succeeded_work.row.owner_run_id,
            card_work_id=succeeded_work.row.id,
            stage_key=f"supply_card:{succeeded_work.row.id}:generate",
            attempt_no=succeeded_work.row.attempt_no,
            provider="openai",
            requested_transport="batch",
            actual_transport="batch",
            schema_name="LearningUnitOutput",
            prompt_task_id=prompt_spec.task_id,
            prompt_version=prompt_spec.semantic_version,
            prompt_fingerprint=prompt_spec.fingerprint,
            schema_hash=prompt_spec.schema_hash,
            custom_id=succeeded_work.row.custom_id,
            status="succeeded",
            checkpoint_json=replay_unit.model_dump_json(),
        )
        replayed = await executor.execute_generate(succeeded_work.row)
        assert replayed.error is None
        assert generator.calls == 0
    finally:
        await repos.close()


async def test_prerequisite_retry_rejects_provider_drift_before_generator_io(tmp_path):
    repos = supply_repos(tmp_path)
    run_id = await repos.store.create_supply_run(
        run_kind="supply_round",
        pair_id=1,
        lane="anchor",
        stage="prepare",
        status="running",
    )
    acquired = await repos.store.acquire_supply_prerequisite_work(
        owner_run_id=run_id,
        resource_kind="lexeme_metadata",
        lexeme_id=1,
        lexeme_form_id=None,
        catalog_content_signature="catalog-v3",
        projection_signature="projection-a1-yki",
        policy_version="metadata-v1",
    )
    generator = _CountingPrerequisiteGenerator()
    executor = StablePrerequisiteCheckpointExecutor(
        store=repos.store,
        generator=generator,
        provider="codex",
    )
    try:
        assert acquired.row is not None
        await repos.store.create_stage_call(
            run_id=run_id,
            prerequisite_work_id=acquired.row.id,
            stage_key=f"supply_prerequisite:{acquired.row.id}:resolve",
            attempt_no=1,
            provider="openai",
            requested_transport="online",
            actual_transport="online",
            schema_name="SupplyPrerequisiteCheckpoint",
            status="running",
        )
        with pytest.raises(RuntimeError, match="stale execution identity"):
            await executor.execute_prerequisite(acquired.row)
        assert generator.calls == 0
    finally:
        await repos.close()


async def _recover_after_finalization_crash(tmp_path, crash_step: str):
    repos = supply_repos(tmp_path)
    target = await prepared_supply_target(repos.shared)
    acquired = await create_card_work(repos.store, target)
    generator = FakeSupplyGenerator()

    def crash(step, work):
        if step == crash_step:
            raise SimulatedCrash(step)

    crashing = StableSequentialSupplyExecutor(
        store=repos.store,
        shared=repos.shared,
        generator=generator,
        validator=FakeSupplyValidator(),
        provider="fake",
        finalization_hook=crash,
    )
    driver = SupplyCardWorkDriver(repos.store)
    with pytest.raises(SimulatedCrash):
        await driver.drive(
            acquired.row.id,
            lease_owner="worker:test",
            executor=crashing,
            ownership_granted=True,
        )
    assert (await repos.store.get_supply_card_work(acquired.row.id)).status == "finalizing"
    await repos.store.release_supply_work_leases("worker")

    restarted = StableSequentialSupplyExecutor(
        store=repos.store,
        shared=repos.shared,
        generator=generator,
        validator=FakeSupplyValidator(),
        provider="fake",
    )
    recovery = StableSupplyRecoveryService(
        store=repos.store,
        card_driver=SupplyCardWorkDriver(repos.store),
        card_executor=restarted,
        prerequisite_driver=SupplyPrerequisiteWorkDriver(repos.store),
        prerequisite_executor=_PrerequisiteExecutor(),
        process_owner="restart",
    )
    result = await recovery.recover_once(now="9999-01-01T00:00:00+00:00")
    return repos, target, acquired, generator, result


@pytest.mark.parametrize(
    "crash_step",
    ["candidate_saved", "content_activated", "anchor_published"],
)
async def test_restart_after_each_finalization_crash_reuses_saved_content(tmp_path, crash_step):
    repos, target, acquired, generator, recovery = await _recover_after_finalization_crash(
        tmp_path, crash_step
    )
    try:
        work = await repos.store.get_supply_card_work(acquired.row.id)
        assert work.status == "saved"
        assert generator.calls == 1
        assert recovery.completed_run_ids == (acquired.row.owner_run_id,)
        assert (
            await repos.shared.get_pair_supply_state(target.pair_id)
        ).ready_anchor_frontier == 1
    finally:
        await repos.close()


async def test_parent_completion_waits_for_all_owned_children(tmp_path):
    repos = supply_repos(tmp_path)
    target = await prepared_supply_target(repos.shared)
    acquired = await create_card_work(repos.store, target, lease_owner="")
    executor = StableSequentialSupplyExecutor(
        store=repos.store,
        shared=repos.shared,
        generator=FakeSupplyGenerator(),
        validator=FakeSupplyValidator(),
        provider="fake",
    )
    recovery = StableSupplyRecoveryService(
        store=repos.store,
        card_driver=SupplyCardWorkDriver(repos.store),
        card_executor=executor,
        prerequisite_driver=SupplyPrerequisiteWorkDriver(repos.store),
        prerequisite_executor=_PrerequisiteExecutor(),
        process_owner="restart",
    )
    try:
        await repos.store.claim_supply_card_work_lease(
            acquired.row.id,
            expected_version=acquired.row.state_version,
            lease_owner="foreign:worker",
        )
        first = await recovery.recover_once(now="2000-01-01T00:00:00+00:00")
        assert first.completed_run_ids == ()
        assert (
            await repos.store.get_supply_run(acquired.row.owner_run_id)
        ).status == "waiting_children"

        await repos.store.release_supply_work_leases("foreign")
        second = await recovery.recover_once(now="9999-01-01T00:00:00+00:00")
        assert second.completed_run_ids == (acquired.row.owner_run_id,)
    finally:
        await repos.close()


async def test_failed_child_terminalizes_parent_as_failed(tmp_path):
    repos = supply_repos(tmp_path)
    target = await prepared_supply_target(repos.shared)
    acquired = await create_card_work(repos.store, target, lease_owner="")
    await repos.store.fail_supply_card_work(acquired.row.id, error_text="provider failed")
    executor = StableSequentialSupplyExecutor(
        store=repos.store,
        shared=repos.shared,
        generator=FakeSupplyGenerator(),
        validator=FakeSupplyValidator(),
        provider="fake",
    )
    recovery = StableSupplyRecoveryService(
        store=repos.store,
        card_driver=SupplyCardWorkDriver(repos.store),
        card_executor=executor,
        prerequisite_driver=SupplyPrerequisiteWorkDriver(repos.store),
        prerequisite_executor=_PrerequisiteExecutor(),
        process_owner="restart",
    )
    try:
        result = await recovery.recover_once(now="9999-01-01T00:00:00+00:00")
        assert result.failed_run_ids == (acquired.row.owner_run_id,)
        run = await repos.store.get_supply_run(acquired.row.owner_run_id)
        assert run.status == "failed"
        assert run.finished_at is not None
    finally:
        await repos.close()


async def test_metadata_checkpoint_run_without_child_remains_resumable(tmp_path):
    repos = supply_repos(tmp_path)
    run_id = await repos.store.create_supply_run(
        run_kind="supply_round",
        pair_id=1,
        lane="anchor",
        work_key="anchor:1:1",
        stage="prepare",
        status="running",
    )
    await repos.store.create_stage_call(
        run_id=run_id,
        stage_key="anchor:1:lemma_type",
        attempt_no=1,
        provider="fake",
        requested_transport="online",
        actual_transport="online",
        schema_name="LemmaTypeOutput",
        status="succeeded",
        checkpoint_json='{"lemma_type":"invariant"}',
    )
    recovery = StableSupplyRecoveryService(
        store=repos.store,
        card_driver=SupplyCardWorkDriver(repos.store),
        card_executor=StableSequentialSupplyExecutor(
            store=repos.store,
            shared=repos.shared,
            generator=FakeSupplyGenerator(),
            validator=FakeSupplyValidator(),
            provider="fake",
        ),
        prerequisite_driver=SupplyPrerequisiteWorkDriver(repos.store),
        prerequisite_executor=_PrerequisiteExecutor(),
        process_owner="restart",
    )
    try:
        result = await recovery.recover_once(now="9999-01-01T00:00:00+00:00")

        assert result.failed_run_ids == ()
        run = await repos.store.get_supply_run(run_id)
        assert run is not None
        assert run.status == "running"
        assert run.finished_at is None
    finally:
        await repos.close()


async def test_parent_reconciliation_skips_run_lost_after_recovery_scan(tmp_path, monkeypatch):
    repos = supply_repos(tmp_path)
    run_id = await repos.store.create_supply_run(
        run_kind="supply_round",
        pair_id=1,
        lane="anchor",
        work_key="anchor:1:lease-race",
        stage="prepare",
        status="running",
    )
    scanned = await repos.store.get_supply_run(run_id)
    recovery = StableSupplyRecoveryService(
        store=repos.store,
        card_driver=SupplyCardWorkDriver(repos.store),
        card_executor=StableSequentialSupplyExecutor(
            store=repos.store,
            shared=repos.shared,
            generator=FakeSupplyGenerator(),
            validator=FakeSupplyValidator(),
            provider="fake",
        ),
        prerequisite_driver=SupplyPrerequisiteWorkDriver(repos.store),
        prerequisite_executor=_PrerequisiteExecutor(),
        process_owner="restart",
    )

    async def raced_scan():
        assert await repos.store.try_acquire_run_lease(run_id, "foreign:parent")
        return [scanned]

    monkeypatch.setattr(repos.store, "find_recoverable_supply_runs", raced_scan)
    try:
        result = await recovery.recover_once()
        assert result.failed_run_ids == ()
        current = await repos.store.get_supply_run(run_id)
        assert current.status == "running"
        assert current.error_text == ""
    finally:
        await repos.store.release_run_lease(run_id, "foreign:parent")
        await repos.close()
