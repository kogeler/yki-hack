"""Recorded-job and single-submit tests for stable supply batch generation."""

from __future__ import annotations

import asyncio
import json

import pytest

from tests.supply_support import (
    FakeSupplyBatchTransport,
    create_card_work,
    prepared_supply_target,
    supply_repos,
)
from yki.core.prefetch.supply_batch import (
    StableBatchGenerationCoordinator,
    SupplyBatchTerminalError,
)
from yki.core.prefetch.supply_work import SupplyWorkRetryLater


class SimulatedCrash(BaseException):
    pass


async def _setup(tmp_path, transport=None):
    repos = supply_repos(tmp_path)
    target = await prepared_supply_target(repos.shared)
    acquired = await create_card_work(repos.store, target)
    transport = transport or FakeSupplyBatchTransport()
    coordinator = StableBatchGenerationCoordinator(
        store=repos.store,
        transport=transport,
    )
    return repos, acquired.row, transport, coordinator


async def test_numeric_custom_id_and_fingerprint_are_persisted_for_batch_echo(tmp_path):
    repos, work, transport, coordinator = await _setup(tmp_path)
    try:
        assert (await coordinator.execute_generate(work)).error is None
        call = await repos.store.get_stage_call(
            run_id=work.owner_run_id,
            stage_key=f"supply_card:{work.id}:generate",
            attempt_no=1,
        )
        keys = json.loads(call.request_keys_json)
        assert keys["custom_ids"] == [f"scw:{work.id}:1"]
        assert keys["work_ids"] == [work.id]
        assert keys["request_fingerprints"] == [work.request_fingerprint]
        assert len(work.request_fingerprint) == 64
        assert "hei" not in call.request_keys_json
        assert transport.submit_calls == 1
    finally:
        await repos.close()


async def test_crash_after_submit_registration_reuses_same_job_without_resubmit(tmp_path):
    transport = FakeSupplyBatchTransport(crash_after_registration=SimulatedCrash())
    repos, work, _, coordinator = await _setup(tmp_path, transport)
    try:
        with pytest.raises(SimulatedCrash):
            await coordinator.execute_generate(work)
        jobs = await repos.store.find_batch_jobs_for_card_work(work.id)
        assert len(jobs) == 1
        assert jobs[0].vertex_job_name == transport.job_name
        assert jobs[0].status == "submitted"

        transport.crash_after_registration = None
        assert (await coordinator.execute_generate(work)).error is None
        assert transport.submit_calls == 1
        assert transport.resume_calls == 1
    finally:
        await repos.close()


async def test_transient_resume_keeps_paid_job_recoverable(tmp_path):
    transport = FakeSupplyBatchTransport(resume_error=RuntimeError("download unavailable"))
    repos, work, _, coordinator = await _setup(tmp_path, transport)
    try:
        with pytest.raises(SupplyWorkRetryLater):
            await coordinator.execute_generate(work)
        job = (await repos.store.find_batch_jobs_for_card_work(work.id))[0]
        assert job.status == "submitted"
        assert job.finished_at is None
        transport.resume_error = None
        assert (await coordinator.execute_generate(work)).error is None
        assert transport.submit_calls == 1
        assert transport.resume_calls == 2
    finally:
        await repos.close()


async def test_terminal_provider_job_fails_attempt_without_resubmit(tmp_path):
    transport = FakeSupplyBatchTransport(
        terminal_error=SupplyBatchTerminalError("JOB_STATE_FAILED")
    )
    repos, work, _, coordinator = await _setup(tmp_path, transport)
    try:
        result = await coordinator.execute_generate(work)
        assert result.error == "JOB_STATE_FAILED"
        job = (await repos.store.find_batch_jobs_for_card_work(work.id))[0]
        assert job.status == "failed"
        assert job.finished_at is not None
        assert transport.submit_calls == 1
    finally:
        await repos.close()


async def test_batch_cancellation_preserves_submitted_job(tmp_path):
    transport = FakeSupplyBatchTransport(resume_error=asyncio.CancelledError())
    repos, work, _, coordinator = await _setup(tmp_path, transport)
    try:
        with pytest.raises(asyncio.CancelledError):
            await coordinator.execute_generate(work)
        job = (await repos.store.find_batch_jobs_for_card_work(work.id))[0]
        assert job.status == "submitted"
        assert job.vertex_job_name == transport.job_name
    finally:
        await repos.close()
