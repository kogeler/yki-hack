"""Tests for stable supply runs, provider jobs, leases, and recovery queries."""

from __future__ import annotations

import asyncio

import pytest

from yki.db.service_repo import ServiceRepo


@pytest.fixture
async def repo(tmp_path):
    instance = ServiceRepo(tmp_path / "service.sqlite")
    yield instance
    await instance.close()


@pytest.mark.asyncio
async def test_supply_run_create_update_and_terminal_timestamp(repo):
    run_id = await repo.create_supply_run(
        run_kind="supply_round",
        pair_id=17,
        lane="demand",
        stage="reserve",
    )
    row = await repo.get_supply_run(run_id)
    assert row is not None
    assert (row.pair_id, row.lane, row.status) == (17, "demand", "queued")
    assert await repo.update_supply_run(
        run_id, status="completed", stage="done", context_json='{"count":1}'
    )
    finished = await repo.get_supply_run(run_id)
    assert finished.status == "completed"
    assert finished.finished_at is not None
    assert finished.context_json == '{"count":1}'


@pytest.mark.asyncio
async def test_supply_run_updates_are_lease_fenced_and_terminal_state_is_immutable(repo):
    run_id = await repo.create_supply_run(
        run_kind="supply_round",
        pair_id=17,
        lane="demand",
        stage="reserve",
        status="running",
    )
    assert await repo.try_acquire_run_lease(run_id, "worker:a")
    assert not await repo.update_supply_run(
        run_id,
        status="failed",
        expected_lease_owner="worker:b",
    )
    assert (await repo.get_supply_run(run_id)).status == "running"

    assert await repo.update_supply_run(
        run_id,
        stage="terminal",
        status="completed",
        expected_lease_owner="worker:a",
    )
    assert not await repo.update_supply_run(run_id, status="running")
    terminal = await repo.get_supply_run(run_id)
    assert terminal.status == "completed"
    assert terminal.finished_at is not None


@pytest.mark.asyncio
async def test_supply_run_rejects_invalid_status_and_context(repo):
    with pytest.raises(ValueError, match="status"):
        await repo.create_supply_run(
            run_kind="supply_round",
            pair_id=17,
            lane="demand",
            stage="reserve",
            status="mystery",
        )
    with pytest.raises(ValueError, match="JSON object"):
        await repo.create_supply_run(
            run_kind="supply_round",
            pair_id=17,
            lane="demand",
            stage="reserve",
            context_json="[]",
        )


@pytest.mark.asyncio
async def test_active_supply_run_get_or_create_is_idempotent(repo):
    first, created = await repo.get_or_create_active_supply_run(
        run_kind="supply_round",
        pair_id=17,
        lane="anchor",
        stage="reserve",
    )
    second, reused = await repo.get_or_create_active_supply_run(
        run_kind="supply_round",
        pair_id=17,
        lane="anchor",
        stage="ignored",
    )
    assert created is True
    assert reused is False
    assert first.id == second.id


@pytest.mark.asyncio
async def test_active_supply_runs_are_partitioned_by_stable_work_key(repo):
    first, first_created = await repo.get_or_create_active_supply_run(
        run_kind="supply_round",
        pair_id=17,
        lane="demand",
        work_key="demand:17:101",
        stage="reserve",
    )
    second, second_created = await repo.get_or_create_active_supply_run(
        run_kind="supply_round",
        pair_id=17,
        lane="demand",
        work_key="demand:17:102",
        stage="reserve",
    )
    replay, replay_created = await repo.get_or_create_active_supply_run(
        run_kind="supply_round",
        pair_id=17,
        lane="demand",
        work_key="demand:17:101",
        stage="ignored",
    )

    assert first_created is second_created is True
    assert first.id != second.id
    assert replay_created is False
    assert replay.id == first.id
    assert (first.work_key, second.work_key) == ("demand:17:101", "demand:17:102")


@pytest.mark.asyncio
async def test_concurrent_active_supply_run_converges(tmp_path):
    path = tmp_path / "service.sqlite"
    first = ServiceRepo(path)
    second = ServiceRepo(path)
    kwargs = {
        "run_kind": "supply_round",
        "pair_id": 17,
        "lane": "metadata",
        "stage": "reserve",
    }
    try:
        results = await asyncio.gather(
            first.get_or_create_active_supply_run(**kwargs),
            second.get_or_create_active_supply_run(**kwargs),
        )
        assert results[0][0].id == results[1][0].id
        assert sum(created for _, created in results) == 1
    finally:
        await first.close()
        await second.close()


@pytest.mark.asyncio
async def test_run_lease_heartbeat_release_and_recovery(repo):
    run_id = await repo.create_supply_run(
        run_kind="supply_round",
        pair_id=17,
        lane="demand",
        stage="dispatch",
        status="running",
    )
    assert run_id in {row.id for row in await repo.find_recoverable_supply_runs()}
    assert await repo.try_acquire_run_lease(run_id, "proc-a:run-1")
    assert not await repo.try_acquire_run_lease(run_id, "proc-b:run-1")
    assert await repo.heartbeat_run_lease(run_id, "proc-a:run-1")
    assert not await repo.heartbeat_run_lease(run_id, "wrong")
    assert run_id not in {row.id for row in await repo.find_recoverable_supply_runs()}
    await repo.release_run_lease(run_id, "proc-a:run-1")
    assert run_id in {row.id for row in await repo.find_recoverable_supply_runs()}


@pytest.mark.asyncio
async def test_recorded_vertex_job_identity_persists_across_restart(tmp_path):
    path = tmp_path / "service.sqlite"
    first = ServiceRepo(path)
    try:
        run_id = await first.create_supply_run(
            run_kind="supply_round",
            pair_id=17,
            lane="demand",
            stage="batch",
            status="waiting_children",
        )
        job_id = await first.create_batch_job(
            run_id=run_id,
            stage_key="unit_generate",
            request_count=2,
            input_gcs_uri="gs://bucket/input.jsonl",
            output_gcs_prefix="gs://bucket/output/",
        )
        await first.update_batch_job(
            job_id,
            status="submitted",
            vertex_job_name="projects/p/locations/l/batchPredictionJobs/stable-1",
        )
    finally:
        await first.close()

    restarted = ServiceRepo(path)
    try:
        job = await restarted.find_batch_job_by_vertex_job_name(
            "projects/p/locations/l/batchPredictionJobs/stable-1"
        )
        assert job is not None
        assert job.id == job_id
        assert job.status == "submitted"
        assert job.input_gcs_uri == "gs://bucket/input.jsonl"
        assert job_id in {row.id for row in await restarted.find_recoverable_batch_jobs()}
    finally:
        await restarted.close()


@pytest.mark.asyncio
async def test_batch_job_links_to_stable_work_ids(repo):
    run_id = await repo.create_supply_run(
        run_kind="supply_round",
        pair_id=17,
        lane="demand",
        stage="batch",
    )
    prerequisite = await repo.acquire_supply_prerequisite_work(
        owner_run_id=run_id,
        resource_kind="lexeme_metadata",
        lexeme_id=33,
        lexeme_form_id=None,
        catalog_content_signature="catalog-a",
        projection_signature="projection-a",
        policy_version="metadata-v1",
    )
    card = await repo.acquire_supply_card_work(
        owner_run_id=run_id,
        pair_id=17,
        pair_lemma_id=22,
        lexeme_id=33,
        lexeme_form_id=44,
        learning_item_id=55,
        lane="demand",
        pair_rank=3,
        content_policy_version="content-v1",
        projection_signature="projection-a",
    )
    job_id = await repo.create_batch_job(
        run_id=run_id,
        stage_key="unit_generate",
        request_count=1,
        prerequisite_work_id=prerequisite.row.id,
        card_work_id=card.row.id,
    )
    job = await repo.get_batch_job(job_id)
    assert job.prerequisite_work_id == prerequisite.row.id
    assert job.card_work_id == card.row.id


@pytest.mark.asyncio
async def test_batch_job_lease_and_bulk_process_release(repo):
    own_run = await repo.create_supply_run(
        run_kind="supply_round",
        pair_id=17,
        lane="demand",
        stage="batch",
        status="running",
        lease_owner="proc-a:run-1",
    )
    foreign_run = await repo.create_supply_run(
        run_kind="repair_round",
        pair_id=18,
        lane="repair",
        stage="batch",
        status="running",
        lease_owner="proc-b:run-1",
    )
    job_id = await repo.create_batch_job(
        run_id=own_run,
        stage_key="unit_generate",
        request_count=1,
    )
    assert await repo.try_acquire_job_lease(job_id, "proc-a:job-1")
    assert await repo.heartbeat_job_lease(job_id, "proc-a:job-1")
    assert not await repo.heartbeat_job_lease(job_id, "wrong")
    assert await repo.release_all_run_job_leases("proc-a") == 2
    assert (await repo.get_supply_run(own_run)).lease_owner == ""
    assert (await repo.get_supply_run(foreign_run)).lease_owner == "proc-b:run-1"
    assert (await repo.get_batch_job(job_id)).lease_owner == ""


@pytest.mark.asyncio
async def test_terminal_batch_job_is_not_recoverable(repo):
    run_id = await repo.create_supply_run(
        run_kind="supply_round",
        pair_id=17,
        lane="demand",
        stage="batch",
    )
    active = await repo.create_batch_job(
        run_id=run_id,
        stage_key="unit_generate",
        request_count=1,
        status="submitted",
    )
    terminal = await repo.create_batch_job(
        run_id=run_id,
        stage_key="unit_validate",
        request_count=1,
        status="completed",
    )
    ids = {row.id for row in await repo.find_recoverable_batch_jobs()}
    assert active in ids
    assert terminal not in ids
