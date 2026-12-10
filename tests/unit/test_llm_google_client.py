"""Unit tests for GoogleLLMClient."""

from __future__ import annotations

import json
import re
import warnings
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from openai import AsyncOpenAI, ContentFilterFinishReasonError, LengthFinishReasonError
from openai.lib._parsing._completions import parse_chat_completion
from openai.types.chat.chat_completion import ChatCompletion
from pydantic import BaseModel, ConfigDict, ValidationError

from tests.llm_support import make_correct_feedback, make_learning_unit
from yki.defaults import DEFAULT_GOOGLE_TEXT_MODEL
from yki.db.llm_trace_repo import LLMTraceRepo
from yki.llm.batch_collector import BatchJobTerminalError, BatchResult
from yki.llm.client import (
    BATCH_JOB_SUBMITTED_HOOK,
    GOOGLE_DUMMY_RESPONSE_ID_PREFIX,
    LLM_TRANSPORT_ONLINE,
    GoogleLLMClient,
    LLMAttemptOutcome,
    LLMBatchProviderError,
    LLMBatchOutputUnparseableError,
    LLMCallRetryStats,
    LLMTerminalError,
    LLMTokenLimitError,
    LLMTokenUsageTotals,
    UNTRACKED_BATCH_JOB_ATTEMPT_LIMIT,
    _trace_provider_payload,
    accumulated_retry_stats,
    clear_accumulated_retry_stats,
    expand_output_token_budget,
)
from yki.llm.prompt_spec import PromptSpec, strict_schema_hash
from yki.llm.schemas import FeedbackOutput, LearningUnitOutput
from yki.llm.trace_sink import LLMTraceSink


def _make_unit() -> LearningUnitOutput:
    return make_learning_unit()


def _make_batch_success(custom_id: str) -> BatchResult:
    unit = _make_unit()
    return BatchResult(custom_id=custom_id, parsed=unit, raw_content=unit.model_dump_json())


def _make_chat_response(
    *,
    parsed: object | None = None,
    content: str | None = None,
    finish_reason: str = "stop",
    usage: object | None = None,
    refusal: str | None = None,
):
    """Build a minimal Chat Completions-like response object."""
    if content is None:
        if isinstance(parsed, BaseModel):
            content = parsed.model_dump_json()
        elif isinstance(parsed, dict):
            content = json.dumps(parsed, ensure_ascii=False, separators=(",", ":"))
        else:
            content = ""
    message = SimpleNamespace(parsed=parsed, content=content, refusal=refusal)
    choice = SimpleNamespace(message=message, finish_reason=finish_reason)
    return SimpleNamespace(choices=[choice], usage=usage)


def _make_length_finish_reason_error(*, usage: object | None = None) -> LengthFinishReasonError:
    return LengthFinishReasonError(completion=SimpleNamespace(usage=usage))


def _make_sdk_parsed_feedback_completion():
    feedback = make_correct_feedback()
    completion = ChatCompletion.model_validate(
        {
            "id": "chatcmpl-test",
            "object": "chat.completion",
            "created": 0,
            "model": DEFAULT_GOOGLE_TEXT_MODEL,
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {
                        "role": "assistant",
                        "content": feedback.model_dump_json(),
                    },
                }
            ],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }
    )
    return parse_chat_completion(
        response_format=FeedbackOutput,
        input_tools=[],
        chat_completion=completion,
    )


TEST_MAX_OUTPUT_TOKENS = 1024


class _GoogleTestInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    value: str


def _prompt_args(
    *,
    schema: type[BaseModel] = LearningUnitOutput,
    value: str = "user",
) -> dict[str, object]:
    system_prompt = "sys"
    user_prompt = json.dumps(
        _GoogleTestInput(value=value).model_dump(mode="json"),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    prompt_spec = PromptSpec(
        task_id=f"google_test_{schema.__name__.lower()}",
        role="generator",
        semantic_version="1.0.0",
        policy_text=system_prompt,
        input_schema=_GoogleTestInput,
        output_schema_name=schema.__name__,
        schema_hash=strict_schema_hash(schema),
    )
    return {
        "system_prompt": system_prompt,
        "user_prompt": user_prompt,
        "schema": schema,
        "prompt_spec": prompt_spec,
    }


def test_google_parsed_output_does_not_coerce_json_scalar_types():
    response = _make_chat_response(
        parsed={
            "is_correct": "false",
            "correction": "Mitä kuuluu?",
            "explanation_ru": "Нужен полный ответ.",
        }
    )

    assert GoogleLLMClient._coerce_parsed_output(response=response, schema=FeedbackOutput) is None


def test_google_rejects_sdk_coerced_model_when_raw_json_is_not_strict():
    response = _make_chat_response(
        parsed=FeedbackOutput(
            is_correct=False,
            correction="Mitä kuuluu?",
            explanation_ru="Нужен полный ответ.",
        ),
        content=(
            '{"is_correct":"false","correction":"Mitä kuuluu?",'
            '"explanation_ru":"Нужен полный ответ."}'
        ),
    )

    assert GoogleLLMClient._coerce_parsed_output(response=response, schema=FeedbackOutput) is None


def test_google_rejects_parsed_mapping_without_raw_provider_json():
    response = _make_chat_response(
        parsed={
            "is_correct": True,
            "correction": "",
            "explanation_ru": "",
        },
        content="",
    )

    assert GoogleLLMClient._coerce_parsed_output(response=response, schema=FeedbackOutput) is None


class _ParseStub:
    def __init__(self, *results: object) -> None:
        self._results = list(results)
        self.calls: list[dict] = []

    async def __call__(self, **kwargs):
        self.calls.append(kwargs)
        if not self._results:
            raise AssertionError("No more stubbed responses configured")
        result = self._results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


class _StatusError(Exception):
    def __init__(self, status_code: int) -> None:
        super().__init__(f"status {status_code}")
        self.status_code = status_code


class _BatchCollectorStub:
    def __init__(
        self,
        *results: BatchResult | dict[str, BatchResult] | Exception,
        totals: LLMTokenUsageTotals | None = None,
    ) -> None:
        self._results = list(results)
        self._totals = totals or LLMTokenUsageTotals()
        self.calls: list[list[object]] = []
        self.gcs_bucket_name = "test-bucket"
        self._poll_interval_sec = 30.0

    async def submit_detached(self, requests):
        from yki.llm.batch_collector import SubmittedBatchJob

        self.calls.append(list(requests))
        if not self._results:
            raise AssertionError("No more stubbed batch results configured")
        result = self._results.pop(0)
        if isinstance(result, Exception):
            raise result
        self._last_result = result
        return SubmittedBatchJob(
            job_name="projects/test/locations/global/batchPredictionJobs/stub-123",
            input_gcs_uri="gs://test-bucket/input/stub.jsonl",
            output_gcs_prefix="gs://test-bucket/output/stub/",
            request_count=len(requests),
            request_lookup={},
        )

    async def poll_and_download(self, submitted):
        result = self._last_result
        if isinstance(result, dict):
            return result
        return {result.custom_id: result}

    async def submit_requests(self, requests):
        submitted = await self.submit_detached(requests)
        return await self.poll_and_download(submitted)

    def token_usage_totals(self) -> LLMTokenUsageTotals:
        return self._totals

    def fork(self):
        return self


def _make_client(*, retry_ceiling: int = 2048) -> GoogleLLMClient:
    """Create a GoogleLLMClient with stubbed provider internals."""
    client = GoogleLLMClient.__new__(GoogleLLMClient)
    client._model = DEFAULT_GOOGLE_TEXT_MODEL
    client._project_id = "vertex-project"
    client._location = "global"
    client._max_output_tokens_retry_ceiling = retry_ceiling
    client._response_counter = 0
    client._online_token_usage_totals = LLMTokenUsageTotals()
    client._ensure_access_token = AsyncMock(return_value="vertex-test-token")
    client._refresh_lock = None
    client._batch_gcs_bucket_name = ""
    client._batch_poll_interval_sec = 30.0
    client._shared_batch_collector = None
    client._trace_sink = None
    return client


def _attach_parse_stub(client: GoogleLLMClient, parse_stub: _ParseStub) -> None:
    client._client = SimpleNamespace(
        beta=SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(parse=parse_stub)))
    )


def test_capabilities_describe_google_without_response_chaining():
    capabilities = _make_client().capabilities
    assert capabilities.explicit_response_chaining is False
    assert capabilities.implicit_thread_history is False
    assert capabilities.prompt_cache_key == "none"
    assert capabilities.typed_terminal_status is True
    assert capabilities.typed_refusal is True
    assert capabilities.tool_disablement is True


async def test_close_releases_online_and_unique_batch_provider_clients_once():
    client = _make_client()
    online_close = AsyncMock()
    client._client = SimpleNamespace(close=online_close)
    genai_close = Mock()
    gcs_close = Mock()
    shared_genai = SimpleNamespace(close=genai_close)
    shared_gcs = SimpleNamespace(close=gcs_close)
    root_collector = SimpleNamespace(
        _genai_client=shared_genai,
        _gcs_client=shared_gcs,
    )
    fork_collector = SimpleNamespace(
        _genai_client=shared_genai,
        _gcs_client=shared_gcs,
    )
    client._batch_collectors = [root_collector, fork_collector]
    client._shared_batch_collector = root_collector

    await client.close()
    await client.close()

    online_close.assert_awaited_once()
    genai_close.assert_called_once_with()
    gcs_close.assert_called_once_with()


async def test_close_attempts_every_resource_before_reraising_first_error():
    client = _make_client()
    first_error = RuntimeError("online close failed")
    online_close = AsyncMock(side_effect=first_error)
    client._client = SimpleNamespace(close=online_close)
    genai_close = Mock()
    gcs_close = Mock()
    client._batch_collectors = [
        SimpleNamespace(
            _genai_client=SimpleNamespace(close=genai_close),
            _gcs_client=SimpleNamespace(close=gcs_close),
        )
    ]

    with pytest.raises(RuntimeError, match="online close failed") as exc_info:
        await client.close()

    assert exc_info.value is first_error
    online_close.assert_awaited_once()
    genai_close.assert_called_once_with()
    gcs_close.assert_called_once_with()

    await client.close()
    online_close.assert_awaited_once()
    genai_close.assert_called_once_with()
    gcs_close.assert_called_once_with()


async def test_prompt_spec_mismatch_fails_before_auth_or_provider_io():
    client = _make_client()
    parse_stub = _ParseStub(_make_chat_response(parsed=_make_unit()))
    _attach_parse_stub(client, parse_stub)
    prompt_args = _prompt_args()
    prompt_args["system_prompt"] = "drifted policy"

    with pytest.raises(ValueError, match="PromptSpec"):
        await client.generate(
            **prompt_args,
            max_tokens=TEST_MAX_OUTPUT_TOKENS,
            transport=LLM_TRANSPORT_ONLINE,
        )

    client._ensure_access_token.assert_not_awaited()
    assert parse_stub.calls == []


async def test_generate_requires_explicit_prompt_spec_before_provider_io():
    client = _make_client()
    parse_stub = _ParseStub(_make_chat_response(parsed=_make_unit()))
    _attach_parse_stub(client, parse_stub)

    with pytest.raises(ValueError, match="explicit PromptSpec"):
        await client.generate(
            system_prompt="sys",
            user_prompt='{"value":"user"}',
            schema=LearningUnitOutput,
            max_tokens=TEST_MAX_OUTPUT_TOKENS,
            transport=LLM_TRANSPORT_ONLINE,
        )

    client._ensure_access_token.assert_not_awaited()
    assert parse_stub.calls == []


async def test_generate_uses_batch_transport_by_default():
    client = _make_client()
    batch_stub = _BatchCollectorStub(_make_batch_success("req-LearningUnitOutput-1"))
    client._get_shared_batch_collector = lambda: batch_stub
    _attach_parse_stub(client, _ParseStub(_make_chat_response(parsed=_make_unit())))

    result, response_id = await client.generate(
        **_prompt_args(),
        max_tokens=TEST_MAX_OUTPUT_TOKENS,
    )

    assert response_id == f"{GOOGLE_DUMMY_RESPONSE_ID_PREFIX}1"
    assert isinstance(result, LearningUnitOutput)
    assert len(batch_stub.calls) == 1
    assert batch_stub.calls[0][0].max_tokens == TEST_MAX_OUTPUT_TOKENS
    client._ensure_access_token.assert_not_awaited()


async def test_generate_online_transport_uses_openai_compat_path():
    client = _make_client()
    parse_stub = _ParseStub(_make_chat_response(parsed=_make_unit()))
    _attach_parse_stub(client, parse_stub)
    client._get_shared_batch_collector = lambda: _BatchCollectorStub()

    result, response_id = await client.generate(
        **_prompt_args(),
        max_tokens=TEST_MAX_OUTPUT_TOKENS,
        transport=LLM_TRANSPORT_ONLINE,
    )

    assert response_id == f"{GOOGLE_DUMMY_RESPONSE_ID_PREFIX}1"
    assert isinstance(result, LearningUnitOutput)
    client._ensure_access_token.assert_awaited_once()
    assert len(parse_stub.calls) == 1


async def test_generate_online_ignores_openai_specific_arguments():
    client = _make_client()
    parse_stub = _ParseStub(_make_chat_response(parsed=_make_unit()))
    _attach_parse_stub(client, parse_stub)

    await client.generate(
        **_prompt_args(),
        effort="high",
        max_tokens=TEST_MAX_OUTPUT_TOKENS,
        previous_response_id="resp_123",
        prompt_cache_key="prefetch:test:v1",
        transport=LLM_TRANSPORT_ONLINE,
    )

    assert len(parse_stub.calls) == 1
    request = parse_stub.calls[0]
    assert "previous_response_id" not in request
    assert "prompt_cache_key" not in request
    assert "reasoning" not in request
    assert request["reasoning_effort"] == "high"
    assert request["model"] == DEFAULT_GOOGLE_TEXT_MODEL


async def test_real_async_openai_serializes_google_online_request_without_network():
    captured: list[dict[str, object]] = []
    feedback = make_correct_feedback()

    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/chat/completions"
        captured.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-google-mock",
                "object": "chat.completion",
                "created": 1,
                "model": DEFAULT_GOOGLE_TEXT_MODEL,
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {
                            "role": "assistant",
                            "content": feedback.model_dump_json(),
                            "refusal": None,
                        },
                    }
                ],
                "usage": {
                    "prompt_tokens": 10,
                    "completion_tokens": 5,
                    "total_tokens": 15,
                },
            },
        )

    http_client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        base_url="https://mock.vertex.test",
    )
    sdk = AsyncOpenAI(
        api_key="vertex-test-token",
        base_url="https://mock.vertex.test/v1",
        http_client=http_client,
        max_retries=0,
    )
    client = _make_client()
    client._client = sdk
    try:
        parsed, response_id = await client.generate(
            **_prompt_args(schema=FeedbackOutput),
            effort="high",
            max_tokens=512,
            transport=LLM_TRANSPORT_ONLINE,
        )
    finally:
        await client.close()

    assert parsed == feedback
    assert response_id == f"{GOOGLE_DUMMY_RESPONSE_ID_PREFIX}1"
    assert len(captured) == 1
    payload = captured[0]
    assert payload["messages"] == [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": '{"value":"user"}'},
    ]
    assert payload["max_tokens"] == 512
    assert payload["reasoning_effort"] == "high"
    assert "tools" not in payload
    response_format = payload["response_format"]
    assert response_format["type"] == "json_schema"
    assert response_format["json_schema"]["name"] == "FeedbackOutput"
    assert response_format["json_schema"]["strict"] is True


async def test_generate_batch_forwards_reasoning_effort_to_batch_request():
    client = _make_client()
    batch_stub = _BatchCollectorStub(_make_batch_success("req-LearningUnitOutput-1"))
    client._get_shared_batch_collector = lambda: batch_stub

    await client.generate(
        **_prompt_args(),
        effort="high",
        max_tokens=TEST_MAX_OUTPUT_TOKENS,
    )

    assert batch_stub.calls[0][0].reasoning_effort == "high"


async def test_generate_rejects_effort_not_supported_by_google():
    client = _make_client()

    with pytest.raises(ValueError, match="Unsupported Google reasoning effort"):
        await client.generate(
            **_prompt_args(),
            effort="xhigh",
            max_tokens=TEST_MAX_OUTPUT_TOKENS,
        )


async def test_generate_batch_retries_with_expanded_max_tokens_on_finish_reason():
    client = _make_client(retry_ceiling=1024)
    batch_stub = _BatchCollectorStub(
        BatchResult(
            custom_id="req-LearningUnitOutput-1",
            error="empty response content",
            finish_reasons=("MAX_TOKENS",),
        ),
        _make_batch_success("req-LearningUnitOutput-2"),
    )
    client._get_shared_batch_collector = lambda: batch_stub

    result, response_id = await client.generate(
        **_prompt_args(),
        max_tokens=128,
    )

    assert isinstance(result, LearningUnitOutput)
    assert response_id == f"{GOOGLE_DUMMY_RESPONSE_ID_PREFIX}1"
    assert [call[0].max_tokens for call in batch_stub.calls] == [
        128,
        expand_output_token_budget(128, ceiling=1024),
    ]


async def test_generate_batch_retries_on_transient_invalid_json():
    client = _make_client()
    batch_stub = _BatchCollectorStub(
        BatchResult(custom_id="req-LearningUnitOutput-1", raw_content="not valid json"),
        _make_batch_success("req-LearningUnitOutput-2"),
    )
    client._get_shared_batch_collector = lambda: batch_stub

    result, response_id = await client.generate(
        **_prompt_args(),
        max_tokens=TEST_MAX_OUTPUT_TOKENS,
    )

    assert isinstance(result, LearningUnitOutput)
    assert response_id == f"{GOOGLE_DUMMY_RESPONSE_ID_PREFIX}1"
    assert len(batch_stub.calls) == 2


async def test_generate_batch_raises_when_structured_output_is_missing():
    client = _make_client()
    batch_stub = _BatchCollectorStub(
        BatchResult(custom_id="req-LearningUnitOutput-1", error="empty response content"),
        BatchResult(custom_id="req-LearningUnitOutput-2", error="empty response content"),
        BatchResult(custom_id="req-LearningUnitOutput-3", error="empty response content"),
    )
    client._get_shared_batch_collector = lambda: batch_stub

    with pytest.raises(RuntimeError, match="structured output"):
        await client.generate(
            **_prompt_args(),
            max_tokens=TEST_MAX_OUTPUT_TOKENS,
        )

    assert len(batch_stub.calls) == 3


async def test_generate_batch_provider_status_is_terminal_without_resubmit():
    client = _make_client()
    batch_result = BatchResult(
        custom_id="req-LearningUnitOutput-1",
        error="RESOURCE_EXHAUSTED: quota denied",
        provider_status="RESOURCE_EXHAUSTED: quota denied",
        response_payload={"status": "RESOURCE_EXHAUSTED: quota denied"},
    )
    batch_stub = _BatchCollectorStub(batch_result)
    client._get_shared_batch_collector = lambda: batch_stub
    trace_sink = SimpleNamespace(
        clear_last_trace_id=Mock(),
        record_batch_single=AsyncMock(),
    )
    client._trace_sink = trace_sink

    with pytest.raises(LLMBatchProviderError, match="RESOURCE_EXHAUSTED") as exc_info:
        await client.generate(
            **_prompt_args(),
            max_tokens=TEST_MAX_OUTPUT_TOKENS,
        )

    assert exc_info.value.provider_status == "RESOURCE_EXHAUSTED: quota denied"
    assert len(batch_stub.calls) == 1
    totals = client.token_usage_totals()
    assert totals.transient_json_retries == 0
    assert totals.missing_parsed_retries == 0
    trace_sink.record_batch_single.assert_awaited_once()
    assert (
        trace_sink.record_batch_single.await_args.kwargs["provider_outcome"]
        == LLMAttemptOutcome.PROVIDER_ERROR.value
    )


async def test_generate_batch_with_durable_hook_does_not_resubmit_missing_result():
    client = _make_client()
    batch_stub = _BatchCollectorStub({})
    client._get_shared_batch_collector = lambda: batch_stub
    submitted_jobs: list[str] = []

    async def _hook(job_name: str, input_gcs_uri: str, output_gcs_prefix: str, custom_ids):
        _ = input_gcs_uri, output_gcs_prefix, custom_ids
        submitted_jobs.append(job_name)

    token = BATCH_JOB_SUBMITTED_HOOK.set(_hook)
    try:
        with pytest.raises(
            RuntimeError,
            match="missing result after durable batch submission",
        ):
            await client.generate(
                **_prompt_args(),
                max_tokens=TEST_MAX_OUTPUT_TOKENS,
            )
    finally:
        BATCH_JOB_SUBMITTED_HOOK.reset(token)

    assert len(batch_stub.calls) == 1
    assert submitted_jobs == ["projects/test/locations/global/batchPredictionJobs/stub-123"]


def test_trace_provider_payload_strips_sdk_parsed_helper_fields_without_warning():
    parsed_completion = _make_sdk_parsed_feedback_completion()

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        payload = _trace_provider_payload(parsed_completion)

    assert caught == []
    assert payload is not None
    assert "choices" in payload
    assert "parsed" not in payload["choices"][0]["message"]


async def test_token_usage_totals_include_online_and_batch_usage():
    client = _make_client()
    online_usage = SimpleNamespace(
        prompt_tokens=120,
        completion_tokens=34,
        total_tokens=154,
        prompt_tokens_details=SimpleNamespace(cached_tokens=80),
        completion_tokens_details=SimpleNamespace(reasoning_tokens=12),
    )
    parse_stub = _ParseStub(_make_chat_response(parsed=_make_unit(), usage=online_usage))
    _attach_parse_stub(client, parse_stub)
    client._shared_batch_collector = _BatchCollectorStub(
        totals=LLMTokenUsageTotals(
            requests_with_usage=2,
            input_tokens=210,
            output_tokens=55,
            total_tokens=265,
            cached_input_tokens=40,
            reasoning_output_tokens=6,
        )
    )

    await client.generate(
        **_prompt_args(),
        max_tokens=TEST_MAX_OUTPUT_TOKENS,
        transport=LLM_TRANSPORT_ONLINE,
    )

    totals = client.token_usage_totals()
    assert totals == LLMTokenUsageTotals(
        requests_with_usage=3,
        input_tokens=330,
        output_tokens=89,
        total_tokens=419,
        cached_input_tokens=120,
        reasoning_output_tokens=18,
        online_requests=1,
    )


async def test_generate_online_retries_with_expanded_max_tokens_after_length_finish_reason():
    client = _make_client(retry_ceiling=1024)
    parse_stub = _ParseStub(
        _make_chat_response(parsed=None, content="", finish_reason="length"),
        _make_chat_response(parsed=_make_unit()),
    )
    _attach_parse_stub(client, parse_stub)

    result, response_id = await client.generate(
        **_prompt_args(),
        max_tokens=128,
        transport=LLM_TRANSPORT_ONLINE,
    )

    assert isinstance(result, LearningUnitOutput)
    assert response_id == f"{GOOGLE_DUMMY_RESPONSE_ID_PREFIX}1"
    assert [call["max_tokens"] for call in parse_stub.calls] == [
        128,
        expand_output_token_budget(128, ceiling=1024),
    ]
    assert client._ensure_access_token.await_count == 2


async def test_generate_online_retries_with_expanded_max_tokens_after_length_finish_reason_error():
    client = _make_client(retry_ceiling=1024)
    parse_stub = _ParseStub(
        _make_length_finish_reason_error(),
        _make_chat_response(parsed=_make_unit()),
    )
    _attach_parse_stub(client, parse_stub)

    result, response_id = await client.generate(
        **_prompt_args(),
        max_tokens=128,
        transport=LLM_TRANSPORT_ONLINE,
    )

    assert isinstance(result, LearningUnitOutput)
    assert response_id == f"{GOOGLE_DUMMY_RESPONSE_ID_PREFIX}1"
    assert [call["max_tokens"] for call in parse_stub.calls] == [
        128,
        expand_output_token_budget(128, ceiling=1024),
    ]
    assert client._ensure_access_token.await_count == 2


async def test_generate_online_content_filter_sdk_error_is_refused_once_and_traced():
    client = _make_client()
    parse_stub = _ParseStub(ContentFilterFinishReasonError())
    _attach_parse_stub(client, parse_stub)
    trace_sink = SimpleNamespace(
        clear_last_trace_id=Mock(),
        record_online_call=AsyncMock(),
    )
    client._trace_sink = trace_sink

    with pytest.raises(LLMTerminalError) as exc_info:
        await client.generate(
            **_prompt_args(),
            max_tokens=TEST_MAX_OUTPUT_TOKENS,
            transport=LLM_TRANSPORT_ONLINE,
        )

    assert exc_info.value.outcome is LLMAttemptOutcome.REFUSED
    assert exc_info.value.retryable is False
    assert len(parse_stub.calls) == 1
    totals = client.token_usage_totals()
    assert totals.transient_json_retries == 0
    assert totals.missing_parsed_retries == 0
    trace_sink.record_online_call.assert_awaited_once()
    trace = trace_sink.record_online_call.await_args.kwargs
    assert trace["provider_outcome"] == "refused"
    assert trace["response_payload"] is None
    assert trace["usage"] is None


async def test_generate_online_length_sdk_error_exhaustion_is_typed_counted_and_traced():
    client = _make_client(retry_ceiling=2048)
    usage = SimpleNamespace(
        prompt_tokens=30,
        completion_tokens=20,
        total_tokens=50,
        prompt_tokens_details=None,
        completion_tokens_details=None,
    )

    def length_error() -> LengthFinishReasonError:
        completion = _make_chat_response(
            content='{"dialogue":',
            finish_reason="length",
            usage=usage,
        )
        completion.id = "chatcmpl-length"
        return LengthFinishReasonError(completion=completion)

    parse_stub = _ParseStub(*(length_error() for _ in range(4)))
    _attach_parse_stub(client, parse_stub)
    trace_sink = SimpleNamespace(
        clear_last_trace_id=Mock(),
        record_online_call=AsyncMock(),
    )
    client._trace_sink = trace_sink

    with pytest.raises(LLMTerminalError) as exc_info:
        await client.generate(
            **_prompt_args(),
            max_tokens=128,
            transport=LLM_TRANSPORT_ONLINE,
        )

    assert exc_info.value.outcome is LLMAttemptOutcome.INCOMPLETE
    assert exc_info.value.retryable is False
    assert exc_info.value.provider_attempt_id == "chatcmpl-length"
    assert [call["max_tokens"] for call in parse_stub.calls] == [128, 384, 640, 960]
    totals = client.token_usage_totals()
    assert totals.requests_with_usage == 4
    assert totals.token_limit_retries == 4
    trace_sink.record_online_call.assert_awaited_once()
    trace = trace_sink.record_online_call.await_args.kwargs
    assert trace["provider_outcome"] == "incomplete"
    assert trace["output_text"] == '{"dialogue":'
    assert trace["response_payload"] is not None
    assert trace["usage"]["output_tokens"] == 20


async def test_generate_online_length_response_at_ceiling_is_typed_and_counted():
    client = _make_client(retry_ceiling=128)
    parse_stub = _ParseStub(
        _make_chat_response(parsed=None, content='{"dialogue":', finish_reason="length")
    )
    _attach_parse_stub(client, parse_stub)

    with pytest.raises(LLMTerminalError) as exc_info:
        await client.generate(
            **_prompt_args(),
            max_tokens=128,
            transport=LLM_TRANSPORT_ONLINE,
        )

    assert exc_info.value.outcome is LLMAttemptOutcome.INCOMPLETE
    assert exc_info.value.retryable is False
    assert len(parse_stub.calls) == 1
    assert client.token_usage_totals().token_limit_retries == 1


async def test_generate_online_sdk_schema_validation_error_is_typed_once():
    client = _make_client()
    with pytest.raises(ValidationError) as validation_exc:
        FeedbackOutput.model_validate(
            {
                "is_correct": "not-a-boolean",
                "correction": "",
                "explanation_ru": "",
            },
            strict=True,
        )
    parse_stub = _ParseStub(validation_exc.value)
    _attach_parse_stub(client, parse_stub)
    trace_sink = SimpleNamespace(
        clear_last_trace_id=Mock(),
        record_online_call=AsyncMock(),
    )
    client._trace_sink = trace_sink

    with pytest.raises(LLMTerminalError) as exc_info:
        await client.generate(
            **_prompt_args(schema=FeedbackOutput),
            max_tokens=TEST_MAX_OUTPUT_TOKENS,
            transport=LLM_TRANSPORT_ONLINE,
        )

    assert exc_info.value.outcome is LLMAttemptOutcome.SCHEMA_INVALID
    assert exc_info.value.retryable is False
    assert len(parse_stub.calls) == 1
    totals = client.token_usage_totals()
    assert totals.transient_api_retries == 0
    assert totals.missing_parsed_retries == 0
    trace_sink.record_online_call.assert_awaited_once()
    assert trace_sink.record_online_call.await_args.kwargs["provider_outcome"] == "schema_invalid"


async def test_generate_online_invalid_json_exhaustion_has_one_schema_terminal_trace(
    monkeypatch,
):
    client = _make_client()
    with pytest.raises(ValidationError) as validation_exc:
        FeedbackOutput.model_validate_json('{"is_correct":', strict=True)
    parse_stub = _ParseStub(*(validation_exc.value for _ in range(5)))
    _attach_parse_stub(client, parse_stub)
    trace_sink = SimpleNamespace(
        clear_last_trace_id=Mock(),
        record_online_call=AsyncMock(),
    )
    client._trace_sink = trace_sink
    monkeypatch.setattr("yki.llm.client.TRANSIENT_JSON_RETRY_BASE_DELAY_SEC", 0)

    with pytest.raises(LLMTerminalError) as exc_info:
        await client.generate(
            **_prompt_args(schema=FeedbackOutput),
            max_tokens=TEST_MAX_OUTPUT_TOKENS,
            transport=LLM_TRANSPORT_ONLINE,
        )

    assert exc_info.value.outcome is LLMAttemptOutcome.SCHEMA_INVALID
    assert len(parse_stub.calls) == 5
    assert client.token_usage_totals().transient_json_retries == 4
    trace_sink.record_online_call.assert_awaited_once()
    assert trace_sink.record_online_call.await_args.kwargs["provider_outcome"] == "schema_invalid"


@pytest.mark.parametrize(
    ("response", "expected_outcome"),
    [
        (
            _make_chat_response(refusal="I cannot provide that response."),
            LLMAttemptOutcome.REFUSED,
        ),
        (
            _make_chat_response(finish_reason="content_filter"),
            LLMAttemptOutcome.REFUSED,
        ),
        (
            _make_chat_response(finish_reason="safety_unknown"),
            LLMAttemptOutcome.INCOMPLETE,
        ),
        (
            _make_chat_response(parsed=_make_unit(), finish_reason=""),
            LLMAttemptOutcome.INCOMPLETE,
        ),
    ],
)
async def test_generate_online_terminal_provider_outcome_does_not_retry_missing_schema(
    response: object,
    expected_outcome: LLMAttemptOutcome,
):
    client = _make_client()
    parse_stub = _ParseStub(response)
    _attach_parse_stub(client, parse_stub)

    with pytest.raises(LLMTerminalError) as exc_info:
        await client.generate(
            **_prompt_args(),
            max_tokens=TEST_MAX_OUTPUT_TOKENS,
            transport=LLM_TRANSPORT_ONLINE,
        )

    assert exc_info.value.outcome is expected_outcome
    assert exc_info.value.retryable is False
    assert len(parse_stub.calls) == 1
    assert client.token_usage_totals().missing_parsed_retries == 0


async def test_generate_online_refreshes_vertex_token_once_on_401():
    client = _make_client()
    parse_stub = _ParseStub(_StatusError(401), _make_chat_response(parsed=_make_unit()))
    _attach_parse_stub(client, parse_stub)
    client._force_refresh_access_token = AsyncMock(return_value="vertex-refreshed-token")

    result, response_id = await client.generate(
        **_prompt_args(),
        max_tokens=TEST_MAX_OUTPUT_TOKENS,
        transport=LLM_TRANSPORT_ONLINE,
    )

    assert isinstance(result, LearningUnitOutput)
    assert response_id == f"{GOOGLE_DUMMY_RESPONSE_ID_PREFIX}1"
    assert len(parse_stub.calls) == 2
    assert client._ensure_access_token.await_count == 2
    client._force_refresh_access_token.assert_awaited_once()


async def test_generate_online_refresh_failure_is_typed_and_traced():
    client = _make_client()
    parse_stub = _ParseStub(_StatusError(401))
    _attach_parse_stub(client, parse_stub)
    client._force_refresh_access_token = AsyncMock(side_effect=RuntimeError("refresh failed"))
    trace_sink = SimpleNamespace(
        clear_last_trace_id=Mock(),
        record_online_call=AsyncMock(),
    )
    client._trace_sink = trace_sink

    with pytest.raises(LLMTerminalError) as exc_info:
        await client.generate(
            **_prompt_args(),
            max_tokens=TEST_MAX_OUTPUT_TOKENS,
            transport=LLM_TRANSPORT_ONLINE,
        )

    assert exc_info.value.outcome is LLMAttemptOutcome.PROVIDER_ERROR
    assert exc_info.value.retryable is True
    assert len(parse_stub.calls) == 1
    client._force_refresh_access_token.assert_awaited_once()
    trace_sink.record_online_call.assert_awaited_once()
    trace_call = trace_sink.record_online_call.await_args.kwargs
    assert trace_call["prompt_task_id"] == "google_test_learningunitoutput"
    assert trace_call["provider_outcome"] == "provider_error"
    assert "status 401" in trace_call["error"]
    assert "refresh failed" in trace_call["error"]


def test_is_incomplete_due_to_finish_reason_length():
    response = _make_chat_response(finish_reason="length")
    assert GoogleLLMClient._is_incomplete_due_to_finish_reason(response) is True


def test_is_incomplete_due_to_finish_reason_stop():
    response = _make_chat_response(finish_reason="stop")
    assert GoogleLLMClient._is_incomplete_due_to_finish_reason(response) is False


async def test_resume_batch_job_raises_token_limit_error_on_max_tokens_truncation():
    """F-03-3: MAX_TOKENS truncation on the resume path raises a typed error
    with budget metadata instead of a generic RuntimeError."""
    clear_accumulated_retry_stats()
    client = _make_client()
    prompt_args = _prompt_args()
    apparently_complete = _make_unit()
    stub = _BatchCollectorStub()
    stub.resume_job = AsyncMock(
        return_value={
            "cid-1": BatchResult(
                custom_id="cid-1",
                parsed=apparently_complete,
                raw_content=apparently_complete.model_dump_json(),
                finish_reasons=("MAX_TOKENS",),
                request_system_prompt=prompt_args["system_prompt"],
                request_user_prompt=prompt_args["user_prompt"],
            )
        }
    )
    client._get_shared_batch_collector = lambda: stub

    with pytest.raises(LLMTokenLimitError) as exc_info:
        await client.resume_batch_job(
            vertex_job_name="projects/test/jobs/tl-1",
            schema=LearningUnitOutput,
            custom_ids=["cid-1"],
            max_tokens=512,
            system_prompt=prompt_args["system_prompt"],
            user_prompt=prompt_args["user_prompt"],
            prompt_spec=prompt_args["prompt_spec"],
        )

    assert exc_info.value.max_tokens == 512
    assert exc_info.value.vertex_job_name == "projects/test/jobs/tl-1"
    stub.resume_job.assert_awaited_once_with(
        "projects/test/jobs/tl-1",
        schema=LearningUnitOutput,
        custom_ids=["cid-1"],
        max_tokens=512,
        record_item_traces=False,
    )
    # Historical review A2 (LT29): a batch-resume token-limit hit must land in the
    # persisted totals so the live persisted-retry backstop can fail the
    # session even when no log marker was captured.
    assert client.token_usage_totals().token_limit_retries == 1
    assert accumulated_retry_stats().token_limit_retries == 1


async def test_resume_batch_job_raises_typed_unparseable_error_without_token_limit():
    """F-03-3: non-truncated unparseable resume output raises the typed
    unparseable error (not the token-limit subclass)."""
    client = _make_client()
    prompt_args = _prompt_args()
    stub = _BatchCollectorStub()
    stub.resume_job = AsyncMock(
        return_value={
            "cid-1": BatchResult(
                custom_id="cid-1",
                parsed=None,
                raw_content="not json at all",
                finish_reasons=("STOP",),
                request_system_prompt=prompt_args["system_prompt"],
                request_user_prompt=prompt_args["user_prompt"],
            )
        }
    )
    client._get_shared_batch_collector = lambda: stub

    with pytest.raises(LLMBatchOutputUnparseableError) as exc_info:
        await client.resume_batch_job(
            vertex_job_name="projects/test/jobs/up-1",
            schema=LearningUnitOutput,
            custom_ids=["cid-1"],
            max_tokens=512,
            system_prompt=prompt_args["system_prompt"],
            user_prompt=prompt_args["user_prompt"],
            prompt_spec=prompt_args["prompt_spec"],
        )

    assert not isinstance(exc_info.value, LLMTokenLimitError)
    assert exc_info.value.vertex_job_name == "projects/test/jobs/up-1"
    # A non-token-limit unparseable result must NOT bump the token-limit counter.
    assert client.token_usage_totals().token_limit_retries == 0


async def test_resume_batch_job_provider_status_is_typed_terminal_provider_error():
    client = _make_client()
    prompt_args = _prompt_args()
    batch_result = BatchResult(
        custom_id="cid-1",
        error="PERMISSION_DENIED",
        provider_status="PERMISSION_DENIED",
        request_system_prompt=prompt_args["system_prompt"],
        request_user_prompt=prompt_args["user_prompt"],
        request_payload={"contents": []},
        response_payload={"status": "PERMISSION_DENIED"},
    )
    stub = _BatchCollectorStub()
    stub.resume_job = AsyncMock(return_value={"cid-1": batch_result})
    client._get_shared_batch_collector = lambda: stub
    trace_sink = SimpleNamespace(
        clear_last_trace_id=Mock(),
        record_batch_single=AsyncMock(),
    )
    client._trace_sink = trace_sink

    with pytest.raises(LLMBatchProviderError, match="PERMISSION_DENIED") as exc_info:
        await client.resume_batch_job(
            vertex_job_name="projects/test/jobs/provider-error",
            schema=LearningUnitOutput,
            custom_ids=["cid-1"],
            max_tokens=512,
            system_prompt=prompt_args["system_prompt"],
            user_prompt=prompt_args["user_prompt"],
            prompt_spec=prompt_args["prompt_spec"],
        )

    assert exc_info.value.vertex_job_name == "projects/test/jobs/provider-error"
    assert exc_info.value.provider_status == "PERMISSION_DENIED"
    trace_sink.record_batch_single.assert_awaited_once()
    trace_call = trace_sink.record_batch_single.await_args.kwargs
    assert trace_call["provider_outcome"] == LLMAttemptOutcome.PROVIDER_ERROR.value
    assert trace_call["response_payload"] == {"status": "PERMISSION_DENIED"}


async def test_resume_transient_error_does_not_occupy_terminal_trace_identity(tmp_path):
    client = _make_client()
    prompt_args = _prompt_args()
    unit = _make_unit()
    result = BatchResult(
        custom_id="cid-1",
        parsed=unit,
        raw_content=unit.model_dump_json(),
        request_system_prompt=prompt_args["system_prompt"],
        request_user_prompt=prompt_args["user_prompt"],
        request_payload={"contents": []},
        response_payload={"candidates": []},
    )
    stub = _BatchCollectorStub()
    stub.resume_job = AsyncMock(
        side_effect=[OSError("GCS temporarily unavailable"), {"cid-1": result}]
    )
    client._get_shared_batch_collector = lambda: stub
    repo = LLMTraceRepo(tmp_path / "llm_trace.sqlite", tmp_path / "llm_traces")
    sink = LLMTraceSink(repo)
    client._trace_sink = sink

    try:
        with pytest.raises(OSError, match="temporarily unavailable"):
            await client.resume_batch_job(
                vertex_job_name="projects/test/jobs/recoverable",
                schema=LearningUnitOutput,
                custom_ids=["cid-1"],
                max_tokens=512,
                system_prompt=prompt_args["system_prompt"],
                user_prompt=prompt_args["user_prompt"],
                prompt_spec=prompt_args["prompt_spec"],
            )
        assert await repo.list_traces() == []

        parsed, _response_id = await client.resume_batch_job(
            vertex_job_name="projects/test/jobs/recoverable",
            schema=LearningUnitOutput,
            custom_ids=["cid-1"],
            max_tokens=512,
            system_prompt=prompt_args["system_prompt"],
            user_prompt=prompt_args["user_prompt"],
            prompt_spec=prompt_args["prompt_spec"],
        )

        assert parsed == unit
        traces = await repo.list_traces()
        assert len(traces) == 1
        assert traces[0]["provider_outcome"] == LLMAttemptOutcome.COMPLETED.value
        assert traces[0]["prompt_task_id"] == prompt_args["prompt_spec"].task_id
        raw_trace = await repo.read_trace_file(traces[0]["trace_id"])
        assert raw_trace["request"]["system_prompt"] == prompt_args["system_prompt"]
        assert raw_trace["request"]["user_prompt"] == prompt_args["user_prompt"]
    finally:
        await sink.close()


async def test_resume_terminal_job_state_records_expected_prompt_and_typed_outcome(tmp_path):
    client = _make_client()
    prompt_args = _prompt_args()
    stub = _BatchCollectorStub()
    stub.resume_job = AsyncMock(
        side_effect=BatchJobTerminalError(
            job_name="projects/test/jobs/failed",
            state="JOB_STATE_FAILED",
            error_detail="provider rejected request",
            resumed=True,
        )
    )
    client._get_shared_batch_collector = lambda: stub
    repo = LLMTraceRepo(tmp_path / "llm_trace.sqlite", tmp_path / "llm_traces")
    sink = LLMTraceSink(repo)
    client._trace_sink = sink

    try:
        with pytest.raises(BatchJobTerminalError):
            await client.resume_batch_job(
                vertex_job_name="projects/test/jobs/failed",
                schema=LearningUnitOutput,
                custom_ids=["cid-1"],
                max_tokens=512,
                system_prompt=prompt_args["system_prompt"],
                user_prompt=prompt_args["user_prompt"],
                prompt_spec=prompt_args["prompt_spec"],
            )

        traces = await repo.list_traces()
        assert len(traces) == 1
        assert traces[0]["provider_outcome"] == LLMAttemptOutcome.PROVIDER_ERROR.value
        raw_trace = await repo.read_trace_file(traces[0]["trace_id"])
        assert raw_trace["request"]["system_prompt"] == prompt_args["system_prompt"]
        assert raw_trace["request"]["user_prompt"] == prompt_args["user_prompt"]
        assert raw_trace["prompt_identity"]["fingerprint"] == (
            prompt_args["prompt_spec"].fingerprint
        )
    finally:
        await sink.close()


async def test_resume_rejects_recovered_request_that_differs_from_expected_prompt():
    client = _make_client()
    expected = _prompt_args(value="expected")
    recovered = _prompt_args(value="different")
    unit = _make_unit()
    stub = _BatchCollectorStub()
    stub.resume_job = AsyncMock(
        return_value={
            "cid-1": BatchResult(
                custom_id="cid-1",
                parsed=unit,
                raw_content=unit.model_dump_json(),
                request_system_prompt=recovered["system_prompt"],
                request_user_prompt=recovered["user_prompt"],
            )
        }
    )
    client._get_shared_batch_collector = lambda: stub
    trace_sink = SimpleNamespace(
        clear_last_trace_id=Mock(),
        record_batch_single=AsyncMock(),
    )
    client._trace_sink = trace_sink

    with pytest.raises(LLMBatchOutputUnparseableError, match="active PromptSpec"):
        await client.resume_batch_job(
            vertex_job_name="projects/test/jobs/wrong-request",
            schema=LearningUnitOutput,
            custom_ids=["cid-1"],
            max_tokens=512,
            system_prompt=expected["system_prompt"],
            user_prompt=expected["user_prompt"],
            prompt_spec=expected["prompt_spec"],
        )

    trace_sink.record_batch_single.assert_awaited_once()
    trace_call = trace_sink.record_batch_single.await_args.kwargs
    assert trace_call["provider_outcome"] == LLMAttemptOutcome.POLICY_VIOLATION.value
    assert trace_call["prompt_fingerprint"] == expected["prompt_spec"].fingerprint


async def test_generate_batch_tracked_submit_token_limit_raises_typed_error():
    """F-03-3/F-05-1: MAX_TOKENS after a durable (tracked) batch submission
    raises the typed token-limit error without an internal resubmit."""
    client = _make_client()
    truncated = BatchResult(
        custom_id="req-LearningUnitOutput-1",
        parsed=None,
        raw_content="",
        finish_reasons=("MAX_TOKENS",),
    )
    batch_stub = _BatchCollectorStub(truncated)
    client._get_shared_batch_collector = lambda: batch_stub
    hook = AsyncMock()
    token = BATCH_JOB_SUBMITTED_HOOK.set(hook)
    try:
        with pytest.raises(LLMTokenLimitError) as exc_info:
            await client.generate(
                **_prompt_args(),
                max_tokens=TEST_MAX_OUTPUT_TOKENS,
            )
    finally:
        BATCH_JOB_SUBMITTED_HOOK.reset(token)

    assert len(batch_stub.calls) == 1, "no internal resubmit after durable tracking"
    assert exc_info.value.max_tokens == TEST_MAX_OUTPUT_TOKENS
    hook.assert_awaited_once()
    # Historical review A2 (LT29): a tracked-submit token-limit hit has no in-place
    # retry, but it must still land in the persisted totals for the live
    # persisted-retry backstop.
    assert client.token_usage_totals().token_limit_retries == 1


async def test_generate_batch_token_limit_at_ceiling_is_terminal_before_raw_parse():
    client = _make_client(retry_ceiling=128)
    unit = _make_unit()
    truncated = BatchResult(
        custom_id="req-LearningUnitOutput-1",
        parsed=unit,
        raw_content=unit.model_dump_json(),
        finish_reasons=("MAX_TOKENS",),
    )
    batch_stub = _BatchCollectorStub(truncated)
    client._get_shared_batch_collector = lambda: batch_stub

    with pytest.raises(LLMTokenLimitError) as exc_info:
        await client.generate(
            **_prompt_args(),
            max_tokens=128,
        )

    assert exc_info.value.max_tokens == 128
    assert len(batch_stub.calls) == 1
    totals = client.token_usage_totals()
    assert totals.token_limit_retries == 1
    assert totals.transient_json_retries == 0
    assert totals.missing_parsed_retries == 0


async def test_generate_batch_exhausted_token_retries_stays_typed_incomplete():
    client = _make_client(retry_ceiling=100_000)
    unit_json = _make_unit().model_dump_json()
    batch_stub = _BatchCollectorStub(
        *(
            BatchResult(
                custom_id=f"req-LearningUnitOutput-{attempt}",
                raw_content=unit_json,
                finish_reasons=("MAX_TOKENS",),
            )
            for attempt in range(1, 5)
        )
    )
    client._get_shared_batch_collector = lambda: batch_stub

    with pytest.raises(LLMTokenLimitError):
        await client.generate(
            **_prompt_args(),
            max_tokens=128,
        )

    assert len(batch_stub.calls) == 4
    totals = client.token_usage_totals()
    assert totals.token_limit_retries == 4
    assert totals.transient_json_retries == 0
    assert totals.missing_parsed_retries == 0


def test_token_usage_totals_merges_collector_retry_counters():
    """Collector-side retry counters must survive the merge into
    ``token_usage_totals()`` — they are a live failure signal (LT29)."""
    client = _make_client()

    class _RetryTotalsCollector:
        @staticmethod
        def token_usage_totals() -> LLMTokenUsageTotals:
            return LLMTokenUsageTotals(
                batch_jobs=1,
                token_limit_retries=2,
                transient_json_retries=3,
                transient_api_retries=4,
                missing_parsed_retries=5,
            )

    client._batch_collectors = [_RetryTotalsCollector()]

    totals = client.token_usage_totals()
    assert totals.batch_jobs == 1
    assert totals.token_limit_retries == 2
    assert totals.transient_json_retries == 3
    assert totals.transient_api_retries == 4
    assert totals.missing_parsed_retries == 5


def test_is_incomplete_batch_result_detects_max_tokens():
    result = BatchResult(custom_id="req-1", finish_reasons=("MAX_TOKENS",))
    assert GoogleLLMClient._is_incomplete_batch_result(result) is True


def test_is_incomplete_batch_result_detects_max_tokens_from_error():
    result = BatchResult(custom_id="req-1", error="MAX_OUTPUT_TOKENS")
    assert GoogleLLMClient._is_incomplete_batch_result(result) is True


def test_coerce_parsed_output_from_message_parsed():
    unit = _make_unit()
    response = _make_chat_response(parsed=unit)
    result = GoogleLLMClient._coerce_parsed_output(response=response, schema=LearningUnitOutput)
    assert result == unit


def test_coerce_parsed_output_from_content_fallback():
    response = _make_chat_response(parsed=None, content=_make_unit().model_dump_json())
    result = GoogleLLMClient._coerce_parsed_output(response=response, schema=LearningUnitOutput)
    assert isinstance(result, LearningUnitOutput)


def test_coerce_parsed_output_returns_none_on_empty():
    response = _make_chat_response(parsed=None, content="")
    result = GoogleLLMClient._coerce_parsed_output(response=response, schema=LearningUnitOutput)
    assert result is None


def test_coerce_batch_parsed_output_handles_code_fence():
    fenced = f"```json\n{_make_unit().model_dump_json()}\n```"
    result = GoogleLLMClient._coerce_batch_parsed_output(
        raw_content=fenced,
        schema=LearningUnitOutput,
    )
    assert isinstance(result, LearningUnitOutput)


def test_expand_max_output_tokens():
    client = _make_client(retry_ceiling=15360)
    expanded = TEST_MAX_OUTPUT_TOKENS
    for _ in range(3):
        expanded = client._expand_max_output_tokens(expanded)
    assert expanded == 3456

    prefetch_unit_budget = 12288
    assert client._expand_max_output_tokens(prefetch_unit_budget) == 15360
    assert (
        client._expand_max_output_tokens(client._max_output_tokens_retry_ceiling)
        == client._max_output_tokens_retry_ceiling
    )


def test_extract_chat_content():
    response = _make_chat_response(content="hello")
    assert GoogleLLMClient._extract_chat_content(response) == "hello"


def test_extract_chat_content_empty():
    response = _make_chat_response(content="")
    assert GoogleLLMClient._extract_chat_content(response) is None


def test_load_project_id_from_service_account_json(tmp_path):
    path = tmp_path / "service-account.json"
    path.write_text('{"project_id":"vertex-project"}', encoding="utf-8")

    assert GoogleLLMClient._load_project_id(path) == "vertex-project"


def test_load_project_id_rejects_missing_project_id(tmp_path):
    path = tmp_path / "service-account.json"
    path.write_text("{}", encoding="utf-8")

    with pytest.raises(ValueError, match="project_id"):
        GoogleLLMClient._load_project_id(path)


def test_derive_batch_bucket_name_from_project_id():
    bucket_name = GoogleLLMClient._derive_batch_bucket_name("vertex-project")

    assert bucket_name.startswith("yki-batch-vertex-project-")
    assert len(bucket_name) <= 63
    assert re.fullmatch(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]", bucket_name)


def test_derive_batch_bucket_name_truncates_long_project_id():
    project_id = "Very-Long_Project_ID_With.Mixed.Separators_" * 3

    bucket_name = GoogleLLMClient._derive_batch_bucket_name(project_id)

    assert len(bucket_name) <= 63
    assert re.fullmatch(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]", bucket_name)


# ---------------------------------------------------------------------------
# online_requests / batch_jobs field isolation
# ---------------------------------------------------------------------------


async def test_google_online_requests_increments_per_online_call():
    client = _make_client()
    usage = SimpleNamespace(
        prompt_tokens=50,
        completion_tokens=20,
        total_tokens=70,
        prompt_tokens_details=None,
        completion_tokens_details=None,
    )
    parse_stub = _ParseStub(
        _make_chat_response(parsed=_make_unit(), usage=usage),
        _make_chat_response(parsed=_make_unit(), usage=usage),
    )
    _attach_parse_stub(client, parse_stub)

    await client.generate(
        **_prompt_args(value="u1"),
        max_tokens=1024,
        transport=LLM_TRANSPORT_ONLINE,
    )
    await client.generate(
        **_prompt_args(value="u2"),
        max_tokens=1024,
        transport=LLM_TRANSPORT_ONLINE,
    )

    totals = client.token_usage_totals()
    assert totals.online_requests == 2
    assert totals.batch_jobs == 0


async def test_google_batch_jobs_comes_from_batch_collector_only():
    client = _make_client()
    usage = SimpleNamespace(
        prompt_tokens=50,
        completion_tokens=20,
        total_tokens=70,
        prompt_tokens_details=None,
        completion_tokens_details=None,
    )
    parse_stub = _ParseStub(_make_chat_response(parsed=_make_unit(), usage=usage))
    _attach_parse_stub(client, parse_stub)
    client._shared_batch_collector = _BatchCollectorStub(
        totals=LLMTokenUsageTotals(batch_jobs=3, requests_with_usage=5)
    )

    await client.generate(
        **_prompt_args(value="u1"),
        max_tokens=1024,
        transport=LLM_TRANSPORT_ONLINE,
    )

    totals = client.token_usage_totals()
    assert totals.batch_jobs == 3  # From batch collector, not incremented by online
    assert totals.online_requests == 1  # From online call only


async def test_token_usage_totals_include_custom_batch_collectors():
    client = _make_client()
    client._shared_batch_collector = _BatchCollectorStub(
        totals=LLMTokenUsageTotals(batch_jobs=1, requests_with_usage=1, input_tokens=10)
    )
    custom_collector = _BatchCollectorStub(
        totals=LLMTokenUsageTotals(batch_jobs=2, requests_with_usage=3, input_tokens=40)
    )
    client._batch_collectors = [custom_collector]

    totals = client.token_usage_totals()

    assert totals.batch_jobs == 3
    assert totals.requests_with_usage == 4
    assert totals.input_tokens == 50


def test_create_custom_batch_collector_is_tracked_without_replacing_shared(monkeypatch):
    from google import genai
    from google.cloud import storage as gcs_storage

    client = _make_client()
    client._batch_collectors = []
    client._batch_gcs_bucket_name = ""
    client._ensure_credentials = lambda: object()
    monkeypatch.setattr(genai, "Client", lambda **kwargs: SimpleNamespace())
    monkeypatch.setattr(gcs_storage, "Client", lambda **kwargs: SimpleNamespace())

    shared_fork = client.create_batch_collector()
    shared_root = client._shared_batch_collector
    assert shared_root is not None
    assert shared_fork is not shared_root

    custom = client.create_batch_collector(gcs_bucket_name="custom-bucket")
    assert custom is not shared_root
    assert client._shared_batch_collector is shared_root
    assert custom in client._batch_collectors

    custom.merge_token_usage_once(
        "projects/test/locations/global/batchPredictionJobs/custom",
        LLMTokenUsageTotals(requests_with_usage=1, input_tokens=11),
    )
    totals = client.token_usage_totals()
    assert totals.batch_jobs == 1
    assert totals.requests_with_usage == 1
    assert totals.input_tokens == 11


async def test_untracked_batch_path_caps_vertex_job_resubmits():
    client = _make_client()
    results: list[BatchResult | dict[str, BatchResult]] = [
        {},
        {},
        BatchResult(custom_id="req-LearningUnitOutput-3", raw_content="not json"),
        BatchResult(custom_id="req-LearningUnitOutput-4", raw_content="not json"),
        BatchResult(custom_id="req-LearningUnitOutput-5", raw_content="not json"),
        BatchResult(custom_id="req-LearningUnitOutput-6", raw_content="not json"),
        _make_batch_success("req-LearningUnitOutput-7"),
    ]
    batch_stub = _BatchCollectorStub(*results)
    client._get_shared_batch_collector = lambda: batch_stub

    with pytest.raises(RuntimeError, match="structured output"):
        await client.generate(
            **_prompt_args(),
            max_tokens=TEST_MAX_OUTPUT_TOKENS,
        )

    assert len(batch_stub.calls) == UNTRACKED_BATCH_JOB_ATTEMPT_LIMIT


async def test_google_merged_totals_online_requests_not_from_batch():
    """online_requests should only come from online path, not batch collector."""
    client = _make_client()
    client._online_token_usage_totals = LLMTokenUsageTotals(online_requests=2)
    client._shared_batch_collector = _BatchCollectorStub(
        totals=LLMTokenUsageTotals(online_requests=99, batch_jobs=1)
    )

    totals = client.token_usage_totals()
    assert totals.online_requests == 2  # Only from online, NOT 2 + 99
    assert totals.batch_jobs == 1  # From batch


async def test_accumulated_retry_stats_sum_across_multiple_google_calls():
    client = _make_client(retry_ceiling=2048)
    parse_stub = _ParseStub(
        _make_chat_response(parsed=None, content="", finish_reason="length"),
        _make_chat_response(parsed=_make_unit()),
    )
    _attach_parse_stub(client, parse_stub)
    batch_stub = _BatchCollectorStub(
        BatchResult(custom_id="req-LearningUnitOutput-2", raw_content="not valid json"),
        _make_batch_success("req-LearningUnitOutput-3"),
    )
    client._get_shared_batch_collector = lambda: batch_stub

    clear_accumulated_retry_stats()
    try:
        await client.generate(
            **_prompt_args(value="online retry"),
            max_tokens=128,
            transport=LLM_TRANSPORT_ONLINE,
        )
        await client.generate(
            **_prompt_args(value="batch retry"),
            max_tokens=TEST_MAX_OUTPUT_TOKENS,
        )

        assert accumulated_retry_stats() == LLMCallRetryStats(
            token_limit_retries=1,
            transient_json_retries=1,
        )
    finally:
        clear_accumulated_retry_stats()
