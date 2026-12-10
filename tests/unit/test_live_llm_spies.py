"""Offline guards for the LLM wrappers used by stable-supply live tests."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from tests.live_support.prefetch_helpers import _BatchOnlySpyLLM
from yki.llm.client import LLMProviderCapabilities


class TestBatchOnlySpyLLM:
    def _make_mock_inner(self) -> MagicMock:
        inner = MagicMock()
        inner.provider_label = "google"
        inner.capabilities = LLMProviderCapabilities(
            native_developer_instructions=True,
            strict_structured_output=True,
            output_token_limit="hard",
            explicit_response_chaining=False,
            implicit_thread_history=False,
            prompt_cache_key="none",
            typed_terminal_status=False,
            typed_refusal=False,
            tool_disablement=True,
            turn_item_attestation=False,
            thread_archiving=False,
        )
        inner.create_batch_collector = MagicMock(return_value="collector")
        inner.resume_batch_job = AsyncMock(return_value=("parsed", "raw"))
        inner.generate = AsyncMock(return_value=("result", "raw"))
        return inner

    def test_provider_label_delegated(self):
        inner = self._make_mock_inner()
        spy = _BatchOnlySpyLLM(inner)
        assert spy.provider_label == "google"

    def test_capabilities_delegated(self):
        inner = self._make_mock_inner()
        spy = _BatchOnlySpyLLM(inner)
        assert spy.capabilities is inner.capabilities

    def test_create_batch_collector_delegated(self):
        inner = self._make_mock_inner()
        spy = _BatchOnlySpyLLM(inner)
        result = spy.create_batch_collector(gcs_bucket_name="test")
        assert result == "collector"
        inner.create_batch_collector.assert_called_once_with(gcs_bucket_name="test")

    @pytest.mark.asyncio
    async def test_resume_batch_job_logged(self):
        inner = self._make_mock_inner()
        spy = _BatchOnlySpyLLM(inner)
        result = await spy.resume_batch_job(vertex_job_name="job1", schema=str, custom_ids=["a"])
        assert result == ("parsed", "raw")
        assert len(spy.resume_log) == 1
        assert spy.resume_log[0]["kwargs"]["vertex_job_name"] == "job1"

    @pytest.mark.asyncio
    async def test_generate_logged_and_delegated(self):
        inner = self._make_mock_inner()
        spy = _BatchOnlySpyLLM(inner)
        mock_schema = type("MockSchema", (), {"__name__": "MockSchema"})

        result = await spy.generate(
            system_prompt="sys",
            user_prompt="usr",
            schema=mock_schema,
            max_tokens=100,
        )
        assert result == ("result", "raw")
        assert len(spy.call_log) == 1
        assert spy.call_log[0]["schema"] == "MockSchema"

    @pytest.mark.asyncio
    async def test_multiple_generate_calls_logged(self):
        inner = self._make_mock_inner()
        spy = _BatchOnlySpyLLM(inner)
        schema_one = type("Schema1", (), {"__name__": "Schema1"})
        schema_two = type("Schema2", (), {"__name__": "Schema2"})

        await spy.generate("s", "u", schema_one, max_tokens=10)
        await spy.generate("s", "u", schema_two, max_tokens=20)

        assert [entry["schema"] for entry in spy.call_log] == ["Schema1", "Schema2"]

    def test_create_batch_collector_raises_if_not_supported(self):
        spy = _BatchOnlySpyLLM(MagicMock(spec=[]))
        with pytest.raises(AttributeError, match="create_batch_collector"):
            spy.create_batch_collector()

    @pytest.mark.asyncio
    async def test_check_batch_job_state_logged_and_delegated(self):
        inner = self._make_mock_inner()
        inner.check_batch_job_state = AsyncMock(return_value="JOB_STATE_SUCCEEDED")
        spy = _BatchOnlySpyLLM(inner)
        result = await spy.check_batch_job_state("job-1")
        assert result == "JOB_STATE_SUCCEEDED"
        assert spy.check_log[0]["args"] == ("job-1",)
        inner.check_batch_job_state.assert_awaited_once_with("job-1")

    @pytest.mark.asyncio
    async def test_cancel_batch_job_logged_and_delegated(self):
        inner = self._make_mock_inner()
        inner.cancel_batch_job = AsyncMock(return_value=None)
        spy = _BatchOnlySpyLLM(inner)
        await spy.cancel_batch_job("job-2")
        assert spy.cancel_log[0]["args"] == ("job-2",)
        inner.cancel_batch_job.assert_awaited_once_with("job-2")
