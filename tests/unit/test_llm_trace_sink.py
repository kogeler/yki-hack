"""Tests for LLM trace sink best-effort behavior."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from yki.db.llm_trace_repo import LLMTraceRepo
from yki.llm.trace_sink import (
    CALL_KIND_BATCH_ITEM,
    CALL_KIND_BATCH_JOB,
    CALL_KIND_BATCH_SINGLE,
    CALL_KIND_ONLINE,
    LLMTraceSink,
    bind_trace_context,
)


@pytest.fixture
async def trace_sink(tmp_path):
    db_path = tmp_path / "llm_trace.sqlite"
    trace_dir = tmp_path / "llm_traces"
    repo = LLMTraceRepo(db_path, trace_dir)
    LLMTraceSink.clear_last_trace_id()
    sink = LLMTraceSink(repo)
    yield sink
    LLMTraceSink.clear_last_trace_id()
    await sink.close()


@pytest.mark.asyncio
class TestRecordOnlineCall:
    async def test_records_trace_and_returns_trace_id(self, trace_sink):
        trace_id = await trace_sink.record_online_call(
            provider="openai",
            model="gpt-5.4",
            schema_name="TestSchema",
            transport_requested="online",
            transport_actual="online",
            system_prompt="Be helpful",
            user_prompt="Hello",
            output_text="Hi there",
            parsed_output={"answer": "Hi there"},
            usage={"input_tokens": 10, "output_tokens": 5},
        )

        assert trace_id is not None
        entry = await trace_sink.repo.get_trace_entry(trace_id)
        assert entry is not None
        assert entry["call_kind"] == CALL_KIND_ONLINE
        assert entry["provider"] == "openai"

    async def test_records_error_trace(self, trace_sink):
        trace_id = await trace_sink.record_online_call(
            provider="google",
            model="gemini-2.5-pro",
            schema_name="TestSchema",
            transport_requested="online",
            transport_actual="online",
            system_prompt="test",
            user_prompt="test",
            error="parse failed",
        )

        assert trace_id is not None
        entry = await trace_sink.repo.get_trace_entry(trace_id)
        assert entry["error_text"] == "parse failed"

    async def test_records_prompt_identity_and_attempt_evidence(self, trace_sink):
        fingerprint = "a" * 64
        content_hash = "b" * 64
        schema_hash = "c" * 64
        trace_id = await trace_sink.record_online_call(
            provider="codex",
            model="gpt-5.6-sol",
            schema_name="LearningUnitOutput",
            transport_requested="online",
            transport_actual="online",
            system_prompt="policy",
            user_prompt='{"payload":"data"}',
            prompt_task_id="learning_unit_generation",
            prompt_version="1.0.0",
            prompt_fingerprint=fingerprint,
            prompt_content_hash=content_hash,
            schema_hash=schema_hash,
            provider_attempt_id="attempt-1",
            provider_attempt_no=1,
            provider_outcome="completed",
            thread_id="thread-1",
            thread_role="generator",
            tool_attestation="passed",
            sdk_version="0.147.0",
            runtime_version="0.147.0",
            cleanup_status="archived",
        )

        assert trace_id is not None
        entry = await trace_sink.repo.get_trace_entry(trace_id)
        assert entry is not None
        assert entry["prompt_fingerprint"] == fingerprint
        assert entry["provider_attempt_id"] == "attempt-1"
        assert entry["provider_outcome"] == "completed"
        assert entry["cleanup_status"] == "archived"
        content = await trace_sink.repo.read_trace_file(trace_id)
        assert content is not None
        assert content["prompt_identity"] == {
            "task_id": "learning_unit_generation",
            "version": "1.0.0",
            "fingerprint": fingerprint,
            "content_hash": content_hash,
            "schema_hash": schema_hash,
        }
        assert content["attempt"]["provider_attempt_id"] == "attempt-1"
        assert content["attempt"]["tool_attestation"] == "passed"

    async def test_online_trace_keeps_custom_id_and_batch_job_name_from_bound_context(
        self, trace_sink
    ):
        with bind_trace_context(
            workflow="prefetch",
            run_kind="top_up_round",
            run_id=7,
            stage_key="unit_validate:olla:olen",
            attempt_no=2,
            custom_id="cid-123",
            batch_job_name="job-xyz",
        ):
            trace_id = await trace_sink.record_online_call(
                provider="google",
                model="gemini-2.5-pro",
                schema_name="UnitValidationOutput",
                transport_requested="online",
                transport_actual="online",
                system_prompt="system",
                user_prompt="user",
            )

        assert trace_id is not None
        entry = await trace_sink.repo.get_trace_entry(trace_id)
        assert entry["custom_id"] == "cid-123"
        assert entry["batch_job_name"] == "job-xyz"
        content = await trace_sink.repo.read_trace_file(trace_id)
        assert content is not None
        assert content["context"]["custom_id"] == "cid-123"
        assert content["context"]["batch_job_name"] == "job-xyz"

    async def test_swallows_exception_on_repo_failure(self, trace_sink):
        LLMTraceSink.clear_last_trace_id()
        first_trace_id = await trace_sink.record_online_call(
            provider="openai",
            model="gpt-5.4",
            schema_name="WarmupSchema",
            transport_requested="online",
            transport_actual="online",
            system_prompt="warmup",
            user_prompt="warmup",
        )
        assert first_trace_id is not None
        assert LLMTraceSink.last_trace_id() == first_trace_id
        with patch.object(
            trace_sink.repo,
            "record_trace",
            new_callable=AsyncMock,
            side_effect=OSError("disk full"),
        ):
            result = await trace_sink.record_online_call(
                provider="openai",
                model="gpt-5.4",
                schema_name="TestSchema",
                transport_requested="online",
                transport_actual="online",
                system_prompt="test",
                user_prompt="test",
            )
        assert result is None
        assert LLMTraceSink.last_trace_id() == ""


@pytest.mark.asyncio
class TestRecordBatchItem:
    async def test_records_batch_item_trace(self, trace_sink):
        trace_id = await trace_sink.record_batch_item(
            provider="google",
            model="gemini-2.5-pro",
            schema_name="LearningUnitOutput",
            custom_id="unit:ostaa:ostaa",
            batch_job_name="projects/123/batchJobs/456",
            trace_group_id="group-abc",
            system_prompt="system",
            user_prompt="user",
            output_text="result text",
        )

        assert trace_id is not None
        entry = await trace_sink.repo.get_trace_entry(trace_id)
        assert entry["call_kind"] == CALL_KIND_BATCH_ITEM
        assert entry["custom_id"] == "unit:ostaa:ostaa"
        assert entry["batch_job_name"] == "projects/123/batchJobs/456"
        assert entry["trace_group_id"] == "group-abc"

    async def test_swallows_exception(self, trace_sink):
        with patch.object(
            trace_sink.repo,
            "record_trace",
            new_callable=AsyncMock,
            side_effect=RuntimeError("boom"),
        ):
            result = await trace_sink.record_batch_item(
                provider="google",
                model="gemini-2.5-pro",
                schema_name="TestSchema",
                custom_id="test",
                system_prompt="test",
                user_prompt="test",
            )
        assert result is None


@pytest.mark.asyncio
class TestRecordBatchJob:
    async def test_records_batch_job_trace(self, trace_sink):
        trace_id = await trace_sink.record_batch_job(
            provider="google",
            model="gemini-2.5-pro",
            schema_name="LearningUnitOutput",
            batch_job_name="projects/123/batchJobs/456",
            provider_payload={"request_count": 3},
        )

        assert trace_id is not None
        entry = await trace_sink.repo.get_trace_entry(trace_id)
        assert entry["call_kind"] == CALL_KIND_BATCH_JOB
        assert entry["batch_job_name"] == "projects/123/batchJobs/456"


@pytest.mark.asyncio
class TestRecordBatchSingle:
    async def test_records_batch_single_trace(self, trace_sink):
        trace_id = await trace_sink.record_batch_single(
            provider="google",
            model="gemini-2.5-pro",
            schema_name="TestSchema",
            system_prompt="system",
            user_prompt="user",
            batch_job_name="job-123",
            custom_id="req-1",
        )

        assert trace_id is not None
        entry = await trace_sink.repo.get_trace_entry(trace_id)
        assert entry["call_kind"] == CALL_KIND_BATCH_SINGLE
        assert entry["batch_job_name"] == "job-123"


@pytest.mark.asyncio
class TestTraceFileContent:
    async def test_file_contains_prompts_and_response(self, trace_sink):
        trace_id = await trace_sink.record_online_call(
            provider="openai",
            model="gpt-5.4",
            schema_name="TestSchema",
            transport_requested="online",
            transport_actual="online",
            system_prompt="Be a teacher",
            user_prompt="Teach me Finnish",
            output_text="Hei!",
            parsed_output={"greeting": "Hei!"},
            usage={"input_tokens": 20, "output_tokens": 3},
        )

        content = await trace_sink.repo.read_trace_file(trace_id)
        assert content is not None
        assert content["request"]["system_prompt"] == "Be a teacher"
        assert content["request"]["user_prompt"] == "Teach me Finnish"
        assert content["response"]["output_text"] == "Hei!"
        assert content["response"]["parsed_output"] == {"greeting": "Hei!"}
        assert content["response"]["usage"]["input_tokens"] == 20
