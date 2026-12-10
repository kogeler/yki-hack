"""Unit tests for OpenAILLMClient request wiring.

Mirror of the Google-side chaining test (``test_llm_google_client.py`` asserts
``previous_response_id`` is absent from the Vertex request): OpenAI chaining is
wire-level, so the id must land in the Responses API request kwargs.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from openai import AsyncOpenAI
from pydantic import ValidationError

from tests.llm_support import make_correct_feedback
from yki.llm.client import (
    LLM_TRANSPORT_BATCH,
    LLMAttemptOutcome,
    LLMTerminalError,
    OpenAILLMClient,
)
from yki.llm.prompt_spec import LEARNER_FEEDBACK, get_prompt_spec
from yki.llm.prompts import FEEDBACK_SYSTEM_PROMPT, build_feedback_user_prompt
from yki.llm.schemas import FeedbackOutput


def _make_client() -> OpenAILLMClient:
    return OpenAILLMClient(api_key="test-key", max_output_tokens_retry_ceiling=2048)


def _make_feedback() -> FeedbackOutput:
    return make_correct_feedback()


def _make_response(parsed: FeedbackOutput):
    return SimpleNamespace(
        id="resp_validate_1",
        output_parsed=parsed,
        output_text=parsed.model_dump_json(),
        status="completed",
        usage=None,
    )


def _feedback_request(*, learner_answer: str = "Mitä kuuluu?") -> str:
    return build_feedback_user_prompt(
        mode="yki",
        exercise_type="fill_blank",
        exercise_prompt="Вставь нужную форму: ___?",
        correct_answer="Mitä kuuluu?",
        learner_answer=learner_answer,
        target_lemma="kuulua",
        target_form_fi="kuuluu",
        form_focus="present_3sg",
    )


def _feedback_call_kwargs() -> dict[str, object]:
    return {
        "system_prompt": FEEDBACK_SYSTEM_PROMPT,
        "user_prompt": _feedback_request(),
        "schema": FeedbackOutput,
        "max_tokens": 256,
        "prompt_spec": get_prompt_spec(LEARNER_FEEDBACK),
    }


async def test_generate_forwards_previous_response_id_to_api():
    """Plan 11 / A6: chaining must be provable on the wire — the validate call's
    request payload carries the generation response id."""
    client = _make_client()
    feedback = _make_feedback()
    parse_stub = AsyncMock(return_value=_make_response(feedback))
    client._client = SimpleNamespace(responses=SimpleNamespace(parse=parse_stub))

    parsed, response_id = await client.generate(
        **_feedback_call_kwargs(),
        previous_response_id="resp_gen_1",
    )

    assert parsed == feedback
    assert response_id == "resp_validate_1"
    request = parse_stub.await_args.kwargs
    assert request["previous_response_id"] == "resp_gen_1"


async def test_generate_omits_previous_response_id_when_not_chaining():
    client = _make_client()
    parse_stub = AsyncMock(return_value=_make_response(_make_feedback()))
    client._client = SimpleNamespace(responses=SimpleNamespace(parse=parse_stub))

    await client.generate(**_feedback_call_kwargs())

    request = parse_stub.await_args.kwargs
    assert "previous_response_id" not in request


def test_capabilities_describe_native_openai_chaining():
    capabilities = _make_client().capabilities
    assert capabilities.explicit_response_chaining is True
    assert capabilities.implicit_thread_history is False
    assert capabilities.prompt_cache_key == "native"
    assert capabilities.typed_terminal_status is True
    assert capabilities.typed_refusal is True
    assert capabilities.tool_disablement is True


def test_parsed_output_does_not_coerce_json_scalar_types():
    coerced = FeedbackOutput(
        is_correct=False,
        correction="Mitä kuuluu?",
        explanation_ru="Нужен полный ответ.",
    )
    response = SimpleNamespace(
        output_parsed=coerced,
        output_text='"false"',
    )

    assert OpenAILLMClient._coerce_parsed_output(response=response, schema=FeedbackOutput) is None


def test_parsed_mapping_without_raw_provider_json_fails_closed():
    response = SimpleNamespace(
        output_parsed={
            "is_correct": True,
            "correction": "",
            "explanation_ru": "",
        },
        output_text="",
    )

    assert OpenAILLMClient._coerce_parsed_output(response=response, schema=FeedbackOutput) is None


def test_api_error_message_mentioning_invalid_json_is_not_schema_parse_error():
    class ProviderStatusError(Exception):
        status_code = 500

    error = ProviderStatusError("provider rejected invalid JSON request")

    assert OpenAILLMClient._is_transient_json_parse_error(error) is False
    assert OpenAILLMClient._is_transient_api_error(error) is True


async def test_openai_rejects_codex_only_minimal_effort():
    client = _make_client()

    with pytest.raises(ValueError, match="Unsupported OpenAI reasoning effort"):
        await client.generate(**_feedback_call_kwargs(), effort="minimal")


async def test_prompt_spec_mismatch_fails_before_provider_io():
    client = _make_client()
    parse_stub = AsyncMock()
    client._client = SimpleNamespace(responses=SimpleNamespace(parse=parse_stub))

    call = _feedback_call_kwargs()
    call["system_prompt"] = f"{FEEDBACK_SYSTEM_PROMPT}\nContradictory policy."
    with pytest.raises(ValueError, match="does not match the supplied developer policy"):
        await client.generate(**call)

    parse_stub.assert_not_awaited()


async def test_missing_prompt_spec_fails_before_provider_io():
    client = _make_client()
    parse_stub = AsyncMock()
    client._client = SimpleNamespace(responses=SimpleNamespace(parse=parse_stub))

    call = _feedback_call_kwargs()
    call.pop("prompt_spec")
    with pytest.raises(ValueError, match="requires an explicit PromptSpec"):
        await client.generate(**call)

    parse_stub.assert_not_awaited()


async def test_batch_transport_is_rejected_before_provider_io():
    client = _make_client()
    parse_stub = AsyncMock()
    client._client = SimpleNamespace(responses=SimpleNamespace(parse=parse_stub))

    with pytest.raises(ValueError, match="does not support batch transport"):
        await client.generate(**_feedback_call_kwargs(), transport=LLM_TRANSPORT_BATCH)

    parse_stub.assert_not_awaited()


@pytest.mark.parametrize(
    ("response", "expected_outcome"),
    [
        (
            SimpleNamespace(
                id="resp_refused",
                output_parsed=None,
                output_text="",
                output=[
                    SimpleNamespace(
                        content=[SimpleNamespace(type="refusal", refusal="Safety policy")]
                    )
                ],
                status="completed",
                usage=None,
            ),
            LLMAttemptOutcome.REFUSED,
        ),
        (
            SimpleNamespace(
                id="resp_filtered",
                output_parsed=None,
                output_text="",
                output=[],
                status="incomplete",
                incomplete_details=SimpleNamespace(reason="content_filter"),
                usage=None,
            ),
            LLMAttemptOutcome.REFUSED,
        ),
        (
            SimpleNamespace(
                id="resp_timeout",
                output_parsed=None,
                output_text="",
                output=[],
                status="incomplete",
                incomplete_details=SimpleNamespace(reason="timeout"),
                usage=None,
            ),
            LLMAttemptOutcome.TIMED_OUT,
        ),
        (
            SimpleNamespace(
                id="resp_incomplete",
                output_parsed=None,
                output_text="",
                output=[],
                status="incomplete",
                incomplete_details=SimpleNamespace(reason="provider_limit"),
                usage=None,
            ),
            LLMAttemptOutcome.INCOMPLETE,
        ),
        (
            SimpleNamespace(
                id="resp_missing_status",
                output_parsed=_make_feedback(),
                output_text=_make_feedback().model_dump_json(),
                output=[],
                status="",
                usage=None,
            ),
            LLMAttemptOutcome.PROVIDER_ERROR,
        ),
    ],
)
async def test_terminal_provider_outcomes_do_not_trigger_schema_retries(
    response: SimpleNamespace,
    expected_outcome: LLMAttemptOutcome,
):
    client = _make_client()
    parse_stub = AsyncMock(return_value=response)
    client._client = SimpleNamespace(responses=SimpleNamespace(parse=parse_stub))

    with pytest.raises(LLMTerminalError) as exc_info:
        await client.generate(**_feedback_call_kwargs())

    assert exc_info.value.outcome is expected_outcome
    assert exc_info.value.retryable is False
    parse_stub.assert_awaited_once()
    assert client.token_usage_totals().missing_parsed_retries == 0


async def test_terminal_token_limit_at_ceiling_is_typed_counted_and_traced():
    client = OpenAILLMClient(
        api_key="test-key",
        max_output_tokens_retry_ceiling=256,
    )
    response = SimpleNamespace(
        id="resp_limit",
        output_parsed=None,
        output_text='{"is_correct":',
        output=[],
        status="incomplete",
        incomplete_details=SimpleNamespace(reason="max_output_tokens"),
        usage=SimpleNamespace(
            input_tokens=10,
            output_tokens=256,
            total_tokens=266,
            input_tokens_details=None,
            output_tokens_details=None,
        ),
    )
    parse_stub = AsyncMock(return_value=response)
    client._client = SimpleNamespace(responses=SimpleNamespace(parse=parse_stub))
    trace_sink = SimpleNamespace(
        clear_last_trace_id=Mock(),
        record_online_call=AsyncMock(),
    )
    client._trace_sink = trace_sink

    with pytest.raises(LLMTerminalError) as exc_info:
        await client.generate(**_feedback_call_kwargs())

    assert exc_info.value.outcome is LLMAttemptOutcome.INCOMPLETE
    assert exc_info.value.retryable is False
    parse_stub.assert_awaited_once()
    assert client.token_usage_totals().token_limit_retries == 1
    trace_sink.record_online_call.assert_awaited_once()
    trace = trace_sink.record_online_call.await_args.kwargs
    assert trace["provider_outcome"] == "incomplete"
    assert trace["prompt_task_id"] == LEARNER_FEEDBACK
    assert trace["schema_hash"] == get_prompt_spec(LEARNER_FEEDBACK).schema_hash
    assert trace["output_text"] == '{"is_correct":'
    assert trace["usage"]["output_tokens"] == 256


async def test_sdk_schema_validation_error_is_typed_without_transport_retry():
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
    parse_stub = AsyncMock(side_effect=validation_exc.value)
    client._client = SimpleNamespace(responses=SimpleNamespace(parse=parse_stub))
    trace_sink = SimpleNamespace(
        clear_last_trace_id=Mock(),
        record_online_call=AsyncMock(),
    )
    client._trace_sink = trace_sink

    with pytest.raises(LLMTerminalError) as exc_info:
        await client.generate(**_feedback_call_kwargs())

    assert exc_info.value.outcome is LLMAttemptOutcome.SCHEMA_INVALID
    assert exc_info.value.retryable is False
    parse_stub.assert_awaited_once()
    totals = client.token_usage_totals()
    assert totals.transient_api_retries == 0
    assert totals.missing_parsed_retries == 0
    trace_sink.record_online_call.assert_awaited_once()
    assert trace_sink.record_online_call.await_args.kwargs["provider_outcome"] == "schema_invalid"


async def test_transient_invalid_json_exhaustion_has_one_schema_terminal_trace(monkeypatch):
    client = _make_client()
    with pytest.raises(ValidationError) as validation_exc:
        FeedbackOutput.model_validate_json('{"is_correct":', strict=True)
    parse_stub = AsyncMock(side_effect=validation_exc.value)
    client._client = SimpleNamespace(responses=SimpleNamespace(parse=parse_stub))
    trace_sink = SimpleNamespace(
        clear_last_trace_id=Mock(),
        record_online_call=AsyncMock(),
    )
    client._trace_sink = trace_sink
    monkeypatch.setattr("yki.llm.client.TRANSIENT_JSON_RETRY_BASE_DELAY_SEC", 0)

    with pytest.raises(LLMTerminalError) as exc_info:
        await client.generate(**_feedback_call_kwargs())

    assert exc_info.value.outcome is LLMAttemptOutcome.SCHEMA_INVALID
    assert parse_stub.await_count == 5
    assert client.token_usage_totals().transient_json_retries == 4
    trace_sink.record_online_call.assert_awaited_once()
    assert trace_sink.record_online_call.await_args.kwargs["provider_outcome"] == "schema_invalid"


async def test_real_async_openai_serializes_responses_request_without_network():
    captured: list[dict[str, object]] = []
    feedback = _make_feedback()

    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/responses"
        captured.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "id": "resp_http_mock",
                "object": "response",
                "created_at": 1,
                "status": "completed",
                "error": None,
                "incomplete_details": None,
                "instructions": FEEDBACK_SYSTEM_PROMPT,
                "max_output_tokens": 256,
                "model": "gpt-5.6-sol",
                "output": [
                    {
                        "id": "msg_http_mock",
                        "type": "message",
                        "status": "completed",
                        "role": "assistant",
                        "content": [
                            {
                                "type": "output_text",
                                "annotations": [],
                                "logprobs": [],
                                "text": feedback.model_dump_json(),
                            }
                        ],
                    }
                ],
                "parallel_tool_calls": True,
                "previous_response_id": None,
                "reasoning": {"effort": "medium", "summary": None},
                "store": True,
                "temperature": 1.0,
                "text": {"format": {"type": "text"}},
                "tool_choice": "auto",
                "tools": [],
                "top_p": 1.0,
                "truncation": "disabled",
                "usage": {
                    "input_tokens": 10,
                    "input_tokens_details": {"cached_tokens": 0},
                    "output_tokens": 5,
                    "output_tokens_details": {"reasoning_tokens": 0},
                    "total_tokens": 15,
                },
                "metadata": {},
            },
        )

    http_client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        base_url="https://mock.openai.test",
    )
    sdk = AsyncOpenAI(
        api_key="test-key",
        base_url="https://mock.openai.test/v1",
        http_client=http_client,
        max_retries=0,
    )
    client = _make_client()
    client._client = sdk
    try:
        parsed, response_id = await client.generate(
            **_feedback_call_kwargs(),
            effort="medium",
            prompt_cache_key="feedback:test",
        )
    finally:
        await client.close()

    assert parsed == feedback
    assert response_id == "resp_http_mock"
    assert len(captured) == 1
    payload = captured[0]
    assert payload["instructions"] == FEEDBACK_SYSTEM_PROMPT
    assert payload["input"] == [{"role": "user", "content": _feedback_request()}]
    assert payload["max_output_tokens"] == 256
    assert payload["reasoning"] == {"effort": "medium"}
    assert payload["text"]["format"]["type"] == "json_schema"
    assert payload["text"]["format"]["strict"] is True
    assert payload["text"]["format"]["name"] == "FeedbackOutput"
