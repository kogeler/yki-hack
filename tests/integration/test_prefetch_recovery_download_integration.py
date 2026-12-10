"""Integration tests for recoverable batch-result download boundaries."""

from __future__ import annotations

import asyncio

import pytest

from tests.llm_support import make_gradation_assessment
from tests.supply_support import (
    FakeSupplyBatchTransport,
    FakeSupplyValidator,
    create_card_work,
    prepared_supply_target,
    supply_repos,
)
from yki.core.prefetch.runtime import GoogleSupplyBatchTransport
from yki.core.prefetch.supply_batch import (
    BatchBackedSupplyExecutor,
    StableBatchGenerationCoordinator,
    SupplyBatchTerminalError,
)
from yki.core.prefetch.supply_executor import StableSequentialSupplyExecutor
from yki.core.prefetch.supply_work import SupplyCardWorkDriver, SupplyWorkRetryLater
from yki.llm.batch_collector import (
    BatchEchoMismatchError,
    BatchJobTerminalError,
    BatchOutputMissingError,
    PreparedBatch,
)
from yki.llm.client import LLMTokenLimitError
from yki.llm.prompts import LEARNING_UNIT_SYSTEM_PROMPT, build_generate_unit_user_prompt


class _RuntimePromptGenerator:
    async def build_prompt(self, _work):
        return LEARNING_UNIT_SYSTEM_PROMPT, build_generate_unit_user_prompt(
            topic_name="Kauppa",
            topic_id="shopping.grocery_store",
            cefr="A1",
            mode="yki",
            seed_vector=("kauppa", "ruoka"),
            target_lemma="hei",
            required_target_form="hei",
            required_form_focus="base",
            lemma_type="invariant",
            part_of_speech="particle",
            lexical_register="standard",
            sense_gloss_ru="привет",
            has_consonant_gradation=False,
            consonant_gradation=make_gradation_assessment("not_applicable"),
            target_form_register="standard",
        )


class _RuntimeBatchCollector:
    model = "google/test-model"

    def __init__(self) -> None:
        self.prepare_calls = 0
        self.submit_calls = 0

    async def prepare_and_upload(self, requests):
        self.prepare_calls += 1
        return PreparedBatch(
            input_gcs_uri="gs://bucket/input.jsonl",
            output_gcs_prefix="gs://bucket/output/",
            request_count=len(requests),
            request_lookup={request.custom_id: request for request in requests},
        )

    async def create_vertex_job(self, _input_gcs_uri, _output_gcs_prefix):
        self.submit_calls += 1
        return "projects/test/jobs/token-limit"


class _TokenLimitedRuntimeLLM:
    def __init__(self) -> None:
        self.resume_calls = 0

    async def resume_batch_job(self, **_kwargs):
        self.resume_calls += 1
        raise LLMTokenLimitError(
            "batch output hit MAX_TOKENS",
            vertex_job_name="projects/test/jobs/token-limit",
            max_tokens=4096,
        )


class _TerminalRuntimeLLM:
    def __init__(self, error: RuntimeError) -> None:
        self.error = error
        self.resume_calls = 0

    async def resume_batch_job(self, **_kwargs):
        self.resume_calls += 1
        raise self.error


def _executor(repos, transport):
    return BatchBackedSupplyExecutor(
        batch=StableBatchGenerationCoordinator(
            store=repos.store,
            transport=transport,
        ),
        downstream=StableSequentialSupplyExecutor(
            store=repos.store,
            shared=repos.shared,
            generator=lambda *_: None,
            validator=FakeSupplyValidator(),
            provider="google",
        ),
    )


async def test_transient_download_retries_same_recorded_job_without_resubmit(tmp_path):
    repos = supply_repos(tmp_path)
    target = await prepared_supply_target(repos.shared)
    acquired = await create_card_work(repos.store, target)
    transport = FakeSupplyBatchTransport(resume_error=OSError("GCS unavailable"))
    executor = _executor(repos, transport)
    try:
        for _ in range(3):
            with pytest.raises(SupplyWorkRetryLater):
                await SupplyCardWorkDriver(repos.store).drive(
                    acquired.row.id,
                    lease_owner="worker:test",
                    executor=executor,
                    ownership_granted=True,
                )
        assert transport.submit_calls == 1
        assert transport.resume_calls == 3
        jobs = await repos.store.find_batch_jobs_for_card_work(acquired.row.id)
        assert len(jobs) == 1
        assert jobs[0].status == "submitted"
        assert (await repos.store.get_supply_card_work(acquired.row.id)).status == (
            "unit_generating"
        )
    finally:
        await repos.close()


async def test_unclassified_resume_failure_keeps_provider_job_recoverable(tmp_path):
    repos = supply_repos(tmp_path)
    target = await prepared_supply_target(repos.shared)
    acquired = await create_card_work(repos.store, target)
    transport = FakeSupplyBatchTransport(resume_error=RuntimeError("response read interrupted"))
    try:
        with pytest.raises(SupplyWorkRetryLater, match="remains recoverable"):
            await SupplyCardWorkDriver(repos.store).drive(
                acquired.row.id,
                lease_owner="worker:test",
                executor=_executor(repos, transport),
                ownership_granted=True,
            )
        job = (await repos.store.find_batch_jobs_for_card_work(acquired.row.id))[0]
        assert job.status == "submitted"
        assert "response read interrupted" in job.error_text
        assert job.finished_at is None
    finally:
        await repos.close()


async def test_terminal_provider_result_fails_job_stage_and_work(tmp_path):
    repos = supply_repos(tmp_path)
    target = await prepared_supply_target(repos.shared)
    acquired = await create_card_work(repos.store, target)
    transport = FakeSupplyBatchTransport(
        terminal_error=SupplyBatchTerminalError("provider job failed")
    )
    try:
        result = await SupplyCardWorkDriver(repos.store).drive(
            acquired.row.id,
            lease_owner="worker:test",
            executor=_executor(repos, transport),
            ownership_granted=True,
        )
        assert result.status == "failed"
        job = (await repos.store.find_batch_jobs_for_card_work(acquired.row.id))[0]
        call = (await repos.store.find_stage_calls_for_run(acquired.row.owner_run_id))[0]
        assert job.status == call.status == "failed"
        assert job.finished_at is not None
        assert call.finished_at is not None
    finally:
        await repos.close()


async def test_typed_token_limit_terminalizes_recorded_job_without_repoll(tmp_path):
    repos = supply_repos(tmp_path)
    target = await prepared_supply_target(repos.shared)
    acquired = await create_card_work(repos.store, target)
    collector = _RuntimeBatchCollector()
    llm = _TokenLimitedRuntimeLLM()
    transport = GoogleSupplyBatchTransport(
        collector=collector,  # type: ignore[arg-type]
        llm=llm,
        generator=_RuntimePromptGenerator(),  # type: ignore[arg-type]
        effort="high",
        max_tokens=4096,
    )
    driver = SupplyCardWorkDriver(repos.store)
    try:
        result = await driver.drive(
            acquired.row.id,
            lease_owner="worker:test",
            executor=_executor(repos, transport),
            ownership_granted=True,
        )
        assert result.status == "failed"
        job = (await repos.store.find_batch_jobs_for_card_work(acquired.row.id))[0]
        call = (await repos.store.find_stage_calls_for_run(acquired.row.owner_run_id))[0]
        assert job.status == call.status == "failed"
        assert job.finished_at is not None
        assert call.finished_at is not None
        assert "MAX_TOKENS" in job.error_text

        repeated = await driver.drive(
            acquired.row.id,
            lease_owner="worker:test",
            executor=_executor(repos, transport),
            ownership_granted=True,
        )
        assert repeated.status == "failed"
        assert collector.prepare_calls == collector.submit_calls == llm.resume_calls == 1
    finally:
        await repos.close()


@pytest.mark.parametrize(
    "terminal_error",
    (
        BatchJobTerminalError(
            job_name="projects/test/jobs/terminal",
            state="JOB_STATE_FAILED",
            error_detail="provider failure",
            resumed=True,
        ),
        BatchOutputMissingError("No output JSONL files found at gs://bucket/output/"),
        BatchEchoMismatchError("Vertex request echo format has changed"),
    ),
)
async def test_immutable_batch_terminal_errors_fail_without_repoll_or_resubmit(
    tmp_path,
    terminal_error: RuntimeError,
):
    repos = supply_repos(tmp_path)
    target = await prepared_supply_target(repos.shared)
    acquired = await create_card_work(repos.store, target)
    collector = _RuntimeBatchCollector()
    llm = _TerminalRuntimeLLM(terminal_error)
    transport = GoogleSupplyBatchTransport(
        collector=collector,  # type: ignore[arg-type]
        llm=llm,
        generator=_RuntimePromptGenerator(),  # type: ignore[arg-type]
        effort="high",
        max_tokens=4096,
    )
    driver = SupplyCardWorkDriver(repos.store)
    try:
        result = await driver.drive(
            acquired.row.id,
            lease_owner="worker:test",
            executor=_executor(repos, transport),
            ownership_granted=True,
        )
        assert result.status == "failed"
        job = (await repos.store.find_batch_jobs_for_card_work(acquired.row.id))[0]
        call = (await repos.store.find_stage_calls_for_run(acquired.row.owner_run_id))[0]
        assert job.status == call.status == "failed"
        assert job.finished_at is not None
        assert call.finished_at is not None
        assert str(terminal_error) in job.error_text

        repeated = await driver.drive(
            acquired.row.id,
            lease_owner="worker:test",
            executor=_executor(repos, transport),
            ownership_granted=True,
        )
        assert repeated.status == "failed"
        assert collector.prepare_calls == collector.submit_calls == llm.resume_calls == 1
    finally:
        await repos.close()


async def test_cancelled_download_preserves_recorded_job_and_domain_state(tmp_path):
    repos = supply_repos(tmp_path)
    target = await prepared_supply_target(repos.shared)
    acquired = await create_card_work(repos.store, target)
    transport = FakeSupplyBatchTransport(resume_error=asyncio.CancelledError())
    try:
        with pytest.raises(asyncio.CancelledError):
            await SupplyCardWorkDriver(repos.store).drive(
                acquired.row.id,
                lease_owner="worker:test",
                executor=_executor(repos, transport),
                ownership_granted=True,
            )
        work = await repos.store.get_supply_card_work(acquired.row.id)
        job = (await repos.store.find_batch_jobs_for_card_work(acquired.row.id))[0]
        assert work.status == "unit_generating"
        assert work.error_text == ""
        assert job.status == "submitted"
        assert job.finished_at is None
    finally:
        await repos.close()
