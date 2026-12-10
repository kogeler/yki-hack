"""Integration tests for stable-ID batch submission and recovery."""

from __future__ import annotations

import json

import pytest

from tests.supply_support import (
    FakeSupplyBatchTransport,
    FakeSupplyGenerator,
    FakeSupplyValidator,
    create_card_work,
    learning_unit,
    prepared_supply_target,
    supply_repos,
)
from yki.core.prefetch.supply_batch import (
    BatchBackedSupplyExecutor,
    StableBatchGenerationCoordinator,
)
from yki.core.prefetch.supply_executor import StableSequentialSupplyExecutor
from yki.core.prefetch.supply_work import SupplyCardWorkDriver
from yki.db.service_repo import ServiceRepo
from yki.db.shared_inventory_repo import SharedInventoryRepo
from yki.llm.prompt_spec import LEARNING_UNIT_GENERATION, get_prompt_spec


class SimulatedSubmitCrash(BaseException):
    pass


def _batch_executor(store, shared, transport):
    downstream = StableSequentialSupplyExecutor(
        store=store,
        shared=shared,
        generator=FakeSupplyGenerator(),
        validator=FakeSupplyValidator(),
        provider="google",
    )
    return BatchBackedSupplyExecutor(
        batch=StableBatchGenerationCoordinator(
            store=store,
            transport=transport,
        ),
        downstream=downstream,
    )


async def test_batch_lifecycle_persists_numeric_echo_and_trace_linkage(tmp_path):
    repos = supply_repos(tmp_path)
    target = await prepared_supply_target(repos.shared)
    acquired = await create_card_work(repos.store, target)
    transport = FakeSupplyBatchTransport()
    executor = _batch_executor(repos.store, repos.shared, transport)
    try:
        result = await SupplyCardWorkDriver(repos.store).drive(
            acquired.row.id,
            lease_owner="worker:test",
            executor=executor,
            ownership_granted=True,
        )
        assert result.status == "saved"
        assert (transport.prepare_calls, transport.submit_calls, transport.resume_calls) == (
            1,
            1,
            1,
        )
        calls = await repos.store.find_stage_calls_for_run(acquired.row.owner_run_id)
        generation = next(call for call in calls if call.stage_key.endswith(":generate"))
        request_keys = json.loads(generation.request_keys_json)
        assert generation.provider == "google"
        assert generation.actual_transport == "batch"
        assert generation.trace_id == "trace-batch"
        assert generation.card_work_id == acquired.row.id
        assert request_keys["work_ids"] == [acquired.row.id]
        assert request_keys["custom_ids"] == [acquired.row.custom_id]
        assert request_keys["request_fingerprints"] == [acquired.row.request_fingerprint]
    finally:
        await repos.close()


async def test_batch_checkpoint_replay_is_provider_neutral_but_retry_is_not(tmp_path):
    repos = supply_repos(tmp_path)
    target = await prepared_supply_target(repos.shared)
    running_work = await create_card_work(repos.store, target)
    prompt_spec = get_prompt_spec(LEARNING_UNIT_GENERATION)
    transport = FakeSupplyBatchTransport()
    coordinator = StableBatchGenerationCoordinator(store=repos.store, transport=transport)
    try:
        await repos.store.create_stage_call(
            run_id=running_work.row.owner_run_id,
            card_work_id=running_work.row.id,
            stage_key=f"supply_card:{running_work.row.id}:generate",
            attempt_no=running_work.row.attempt_no,
            provider="google",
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
        rejected = await coordinator.execute_generate(running_work.row)
        assert "stale execution identity" in rejected.error
        assert (transport.prepare_calls, transport.submit_calls, transport.resume_calls) == (
            0,
            0,
            0,
        )

        second_target = await prepared_supply_target(
            repos.shared,
            topic_id="topic.supply.second",
            rank=2,
            lemma="moi",
        )
        succeeded_work = await create_card_work(repos.store, second_target)
        await repos.store.create_stage_call(
            run_id=succeeded_work.row.owner_run_id,
            card_work_id=succeeded_work.row.id,
            stage_key=f"supply_card:{succeeded_work.row.id}:generate",
            attempt_no=succeeded_work.row.attempt_no,
            provider="codex",
            requested_transport="online",
            actual_transport="online",
            schema_name="LearningUnitOutput",
            prompt_task_id=prompt_spec.task_id,
            prompt_version=prompt_spec.semantic_version,
            prompt_fingerprint=prompt_spec.fingerprint,
            schema_hash=prompt_spec.schema_hash,
            custom_id=succeeded_work.row.custom_id,
            status="succeeded",
            checkpoint_json=learning_unit("moi").model_dump_json(),
        )
        replayed = await coordinator.execute_generate(succeeded_work.row)
        assert replayed.error is None
        assert (transport.prepare_calls, transport.submit_calls, transport.resume_calls) == (
            0,
            0,
            0,
        )
    finally:
        await repos.close()


async def test_restart_collects_registered_job_without_second_submit(tmp_path):
    repos = supply_repos(tmp_path)
    target = await prepared_supply_target(repos.shared)
    acquired = await create_card_work(repos.store, target)
    first_transport = FakeSupplyBatchTransport(
        crash_after_registration=SimulatedSubmitCrash("after registration")
    )
    with pytest.raises(SimulatedSubmitCrash):
        await SupplyCardWorkDriver(repos.store).drive(
            acquired.row.id,
            lease_owner="worker:test",
            executor=_batch_executor(repos.store, repos.shared, first_transport),
            ownership_granted=True,
        )
    jobs = await repos.store.find_batch_jobs_for_card_work(acquired.row.id)
    assert len(jobs) == 1
    assert jobs[0].status == "submitted"
    assert jobs[0].vertex_job_name == first_transport.job_name
    await repos.store.release_supply_work_leases("worker")
    await repos.close()

    restarted_store = ServiceRepo(tmp_path / "service.sqlite")
    restarted_shared = SharedInventoryRepo(tmp_path / "shared.sqlite")
    restarted_transport = FakeSupplyBatchTransport(job_name=first_transport.job_name)
    try:
        result = await SupplyCardWorkDriver(restarted_store).drive(
            acquired.row.id,
            lease_owner="restart:worker",
            executor=_batch_executor(
                restarted_store,
                restarted_shared,
                restarted_transport,
            ),
        )
        assert result.status == "saved"
        assert restarted_transport.prepare_calls == 0
        assert restarted_transport.submit_calls == 0
        assert restarted_transport.resume_calls == 1
        assert len(await restarted_store.find_batch_jobs_for_card_work(acquired.row.id)) == 1
    finally:
        await restarted_store.close()
        await restarted_shared.close()


async def test_batch_and_sequential_publish_equivalent_stable_inventory(tmp_path):
    sequential = supply_repos(tmp_path / "sequential")
    batch = supply_repos(tmp_path / "batch")
    sequential_target = await prepared_supply_target(sequential.shared)
    batch_target = await prepared_supply_target(batch.shared)
    sequential_work = await create_card_work(
        sequential.store,
        sequential_target,
        lease_owner="worker:sequential",
    )
    batch_work = await create_card_work(
        batch.store,
        batch_target,
        lease_owner="worker:batch",
    )
    try:
        sequential_result = await SupplyCardWorkDriver(sequential.store).drive(
            sequential_work.row.id,
            lease_owner="worker:sequential",
            executor=StableSequentialSupplyExecutor(
                store=sequential.store,
                shared=sequential.shared,
                generator=FakeSupplyGenerator(),
                validator=FakeSupplyValidator(),
                provider="fake",
            ),
            ownership_granted=True,
        )
        batch_result = await SupplyCardWorkDriver(batch.store).drive(
            batch_work.row.id,
            lease_owner="worker:batch",
            executor=_batch_executor(
                batch.store,
                batch.shared,
                FakeSupplyBatchTransport(),
            ),
            ownership_granted=True,
        )
        assert sequential_result.status == batch_result.status == "saved"
        sequential_card = (
            await sequential.shared.hydrate_items([sequential_target.learning_item_id])
        )[sequential_target.learning_item_id]
        batch_card = (await batch.shared.hydrate_items([batch_target.learning_item_id]))[
            batch_target.learning_item_id
        ]
        assert sequential_card.content == batch_card.content
        assert sequential_card.is_anchor is batch_card.is_anchor is True
        assert sequential_card.learning_rank == batch_card.learning_rank == 1
    finally:
        await sequential.close()
        await batch.close()
