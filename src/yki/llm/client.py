"""OpenAI Responses API wrapper with structured outputs."""

from __future__ import annotations

import asyncio
import contextvars
import hashlib
import inspect
import json
import logging
import math
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol, TypeVar, runtime_checkable

if TYPE_CHECKING:
    from yki.llm.batch_collector import BatchLLMCollector
    from yki.llm.trace_sink import LLMTraceSink

from google.auth.transport.requests import Request as GoogleAuthRequest
from google.oauth2 import service_account
from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AsyncOpenAI,
    ContentFilterFinishReasonError,
    InternalServerError,
    LengthFinishReasonError,
    RateLimitError,
)
from openai.lib._pydantic import to_strict_json_schema
from pydantic import BaseModel, ValidationError

from yki.defaults import (
    DEFAULT_GOOGLE_TEXT_MODEL,
    DEFAULT_GOOGLE_REASONING_EFFORT,
    DEFAULT_LLM_MAX_OUTPUT_TOKENS_RETRY_CEILING,
    DEFAULT_OPENAI_REASONING_EFFORT,
    DEFAULT_REASONING_EFFORT,
    DEFAULT_TEXT_MODEL,
    GOOGLE_REASONING_EFFORTS,
    GOOGLE_CLOUD_PLATFORM_SCOPE,
    OPENAI_REASONING_EFFORTS,
    VERTEX_OPENAI_BASE_URL_TEMPLATE,
)
from yki.llm.json_validation import validate_json_strict
from yki.llm.thread_scope import LLMThreadScope

if TYPE_CHECKING:
    from yki.llm.prompt_spec import PromptSpec

T = TypeVar("T", bound=BaseModel)
LOGGER = logging.getLogger(__name__)
TRANSIENT_JSON_RETRY_LIMIT = 4
TRANSIENT_JSON_RETRY_BASE_DELAY_SEC = 0.35
TRANSIENT_API_RETRY_LIMIT = 3
TRANSIENT_API_RETRY_BASE_DELAY_SEC = 0.6
MISSING_PARSED_RETRY_LIMIT = 2
MAX_OUTPUT_TOKENS_RETRY_LIMIT = 3
MAX_OUTPUT_TOKENS_RETRY_STEP = 256
MAX_OUTPUT_TOKENS_RETRY_MULTIPLIER = 1.5
UNTRACKED_BATCH_JOB_ATTEMPT_LIMIT = 6
GOOGLE_REASONING_EFFORT_TO_THINKING_BUDGET = {
    "low": 1024,
    "medium": 8192,
    "high": 24576,
}


def normalize_reasoning_effort(
    effort: str,
    *,
    provider: str,
    allowed: tuple[str, ...],
) -> str:
    """Normalize and strictly validate a provider-facing effort value."""
    normalized = str(effort).strip().lower()
    if normalized not in allowed:
        raise ValueError(
            f"Unsupported {provider} reasoning effort {effort!r}; "
            f"allowed values: {list(allowed)!r}"
        )
    return normalized


GOOGLE_DUMMY_RESPONSE_ID_PREFIX = "google:"
LLM_TRANSPORT_PROVIDER_DEFAULT = "provider_default"
LLM_TRANSPORT_BATCH = "batch"
LLM_TRANSPORT_ONLINE = "online"
LLM_TRANSPORT_LIVE = "live"
LLMTransport = Literal["provider_default", "batch", "online", "live"]
ALLOWED_LLM_TRANSPORTS = frozenset(
    {
        LLM_TRANSPORT_PROVIDER_DEFAULT,
        LLM_TRANSPORT_BATCH,
        LLM_TRANSPORT_ONLINE,
    }
)
ALLOWED_LLM_TRANSPORT_INPUTS = ALLOWED_LLM_TRANSPORTS | {LLM_TRANSPORT_LIVE}


@dataclass(frozen=True, slots=True)
class LLMProviderCapabilities:
    """Explicit adapter semantics that callers may safely rely on."""

    native_developer_instructions: bool
    strict_structured_output: bool
    output_token_limit: Literal["hard", "advisory", "none"]
    explicit_response_chaining: bool
    implicit_thread_history: bool
    prompt_cache_key: Literal["native", "advisory", "ignored", "none"]
    typed_terminal_status: bool
    typed_refusal: bool
    tool_disablement: bool
    turn_item_attestation: bool
    thread_archiving: bool


class LLMAttemptOutcome(str, Enum):
    """Terminal classification for one provider attempt."""

    COMPLETED = "completed"
    REFUSED = "refused"
    INCOMPLETE = "incomplete"
    TIMED_OUT = "timed_out"
    CANCELLED = "cancelled"
    SCHEMA_INVALID = "schema_invalid"
    PROVIDER_ERROR = "provider_error"
    POLICY_VIOLATION = "policy_violation"


class LLMTerminalError(RuntimeError):
    """Provider failure with a stable terminal outcome and retry decision."""

    def __init__(
        self,
        message: str,
        *,
        outcome: LLMAttemptOutcome,
        retryable: bool,
        provider_attempt_id: str = "",
        thread_id: str = "",
    ) -> None:
        super().__init__(message)
        self.outcome = outcome
        self.retryable = retryable
        self.provider_attempt_id = provider_attempt_id
        self.thread_id = thread_id


# Hook called by GoogleLLMClient after a Vertex batch job is submitted but
# before polling starts.  Used by the prefetch stage-checkpoint layer to
# persist the job name so that recovery can resume it instead of creating a
# duplicate.  The callable receives ``(vertex_job_name, input_gcs_uri,
# output_gcs_prefix, request_custom_ids)`` and may be async.
BatchSubmittedHook = Callable[[str, str, str, list[str]], Awaitable[None]]
BATCH_JOB_SUBMITTED_HOOK: contextvars.ContextVar[BatchSubmittedHook | None] = (
    contextvars.ContextVar("BATCH_JOB_SUBMITTED_HOOK", default=None)
)
_TRACE_PROVIDER_HELPER_FIELDS = frozenset({"parsed", "output_parsed", "parsed_arguments"})


def _trace_model_dump(value: Any) -> Any:
    model_dump = getattr(value, "model_dump", None)
    if not callable(model_dump):
        raise TypeError("value does not expose model_dump()")
    for kwargs in (
        {"mode": "json", "warnings": False},
        {"mode": "json", "warnings": "none"},
        {"mode": "json"},
        {"warnings": False},
        {"warnings": "none"},
        {},
    ):
        try:
            return model_dump(**kwargs)
        except TypeError:
            continue
    return model_dump()


def _trace_provider_payload(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    normalized = _trace_json_value(value)
    if isinstance(normalized, dict):
        return normalized
    return {"value": normalized}


def _trace_error_text(exc: BaseException) -> str:
    message = str(exc).strip()
    if message:
        return f"{type(exc).__name__}: {message}"
    return type(exc).__name__


def _trace_exception_response_payload(exc: BaseException) -> dict[str, Any] | None:
    for attr_name in ("response", "completion"):
        payload = _trace_provider_payload(getattr(exc, attr_name, None))
        if payload is not None:
            return payload
    return None


def _provider_field(value: object, name: str, default: Any = None) -> Any:
    """Read one provider field from an SDK model or decoded mapping."""
    if isinstance(value, dict):
        return value.get(name, default)
    return getattr(value, name, default)


def _provider_text(value: object, name: str) -> str:
    candidate = _provider_field(value, name)
    return candidate.strip() if isinstance(candidate, str) else ""


def _trace_json_value(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, BaseModel):
        return _trace_json_value(_trace_model_dump(value))
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {
            str(key): _trace_json_value(item)
            for key, item in value.items()
            if str(key) not in _TRACE_PROVIDER_HELPER_FIELDS
        }
    if isinstance(value, (list, tuple, set)):
        return [_trace_json_value(item) for item in value]
    if isinstance(value, type) and issubclass(value, BaseModel):
        return {
            "schema_name": value.__name__,
            "json_schema": to_strict_json_schema(value),
        }
    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        try:
            return _trace_json_value(_trace_model_dump(value))
        except Exception:
            pass
    if hasattr(value, "__dict__"):
        return {
            key: _trace_json_value(item)
            for key, item in vars(value).items()
            if not key.startswith("_") and key not in _TRACE_PROVIDER_HELPER_FIELDS
        }
    return str(value)


@dataclass
class LLMTokenUsageTotals:
    """Aggregate token usage counters collected from provider responses."""

    requests_with_usage: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    cached_input_tokens: int = 0
    reasoning_output_tokens: int = 0
    batch_jobs: int = 0
    online_requests: int = 0
    token_limit_retries: int = 0
    transient_json_retries: int = 0
    transient_api_retries: int = 0
    missing_parsed_retries: int = 0


@dataclass(frozen=True)
class LLMCallRetryStats:
    """Context-local retry counters for one logical higher-level LLM workflow."""

    token_limit_retries: int = 0
    transient_json_retries: int = 0
    transient_api_retries: int = 0
    missing_parsed_retries: int = 0


_ACCUMULATED_RETRY_STATS: contextvars.ContextVar[LLMCallRetryStats] = contextvars.ContextVar(
    "_ACCUMULATED_RETRY_STATS",
    default=LLMCallRetryStats(),
)


def clear_accumulated_retry_stats() -> None:
    """Reset context-local accumulated retry counters for a new logical operation."""
    _ACCUMULATED_RETRY_STATS.set(LLMCallRetryStats())


def accumulated_retry_stats() -> LLMCallRetryStats:
    """Return accumulated retry counters for the current async context."""
    return _ACCUMULATED_RETRY_STATS.get()


def _accumulate_retry_stats(stats: LLMCallRetryStats) -> None:
    current = _ACCUMULATED_RETRY_STATS.get()
    _ACCUMULATED_RETRY_STATS.set(
        LLMCallRetryStats(
            token_limit_retries=current.token_limit_retries + stats.token_limit_retries,
            transient_json_retries=current.transient_json_retries + stats.transient_json_retries,
            transient_api_retries=current.transient_api_retries + stats.transient_api_retries,
            missing_parsed_retries=current.missing_parsed_retries + stats.missing_parsed_retries,
        )
    )


def expand_output_token_budget(
    current: int,
    *,
    ceiling: int = DEFAULT_LLM_MAX_OUTPUT_TOKENS_RETRY_CEILING,
) -> int:
    """Next output-token budget after a token-limit hit (proportional step/clamp)."""
    if current >= ceiling:
        return current
    proportional = math.ceil(current * MAX_OUTPUT_TOKENS_RETRY_MULTIPLIER)
    minimum_step = current + MAX_OUTPUT_TOKENS_RETRY_STEP
    return min(ceiling, max(proportional, minimum_step))


class LLMBatchOutputUnparseableError(RuntimeError):
    """Downloaded output of a terminal batch job contains no parseable result.

    Unlike a transient download/API failure, the output is already in hand and
    re-downloading cannot change the outcome: the stage attempt that owns the
    batch is unusable and must be terminalized. Re-submitting inside the same
    attempt is forbidden (single-submit, P27/C16), so the typed error lets the
    stage-checkpoint layer fail the attempt loudly and move orchestration to
    the next durable attempt.
    """

    def __init__(self, message: str, *, vertex_job_name: str = "") -> None:
        super().__init__(message)
        self.vertex_job_name = vertex_job_name


class LLMBatchProviderError(RuntimeError):
    """A terminal batch item contains an explicit provider failure status."""

    def __init__(
        self,
        message: str,
        *,
        vertex_job_name: str = "",
        provider_status: str = "",
    ) -> None:
        super().__init__(message)
        self.vertex_job_name = vertex_job_name
        self.provider_status = provider_status


class LLMTokenLimitError(LLMBatchOutputUnparseableError):
    """Batch output is unusable because generation hit the output-token limit.

    Carries the budget that was hit so the consumer can start the next durable
    attempt with an expanded ``max_tokens`` (token-budget expansion contract,
    AGENTS §16) instead of retrying with the same losing budget.
    """

    def __init__(self, message: str, *, vertex_job_name: str = "", max_tokens: int = 0) -> None:
        super().__init__(message, vertex_job_name=vertex_job_name)
        self.max_tokens = max_tokens


@runtime_checkable
class LLMClient(Protocol):
    """Protocol for LLM clients (real and fake)."""

    @property
    def capabilities(self) -> LLMProviderCapabilities:
        """Return the provider semantics implemented by this adapter."""
        ...

    async def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        schema: type[T],
        *,
        max_tokens: int,
        effort: str = DEFAULT_REASONING_EFFORT,
        previous_response_id: str | None = None,
        prompt_cache_key: str | None = None,
        transport: LLMTransport = LLM_TRANSPORT_PROVIDER_DEFAULT,
        thread_scope: LLMThreadScope | None = None,
        prompt_spec: PromptSpec | None = None,
    ) -> tuple[T, str]:
        """Generate a structured output.

        Returns (parsed_output, response_id) for prompt caching chain.
        """
        ...


class OpenAILLMClient:
    """Real OpenAI client using the Responses API with structured outputs."""

    def __init__(
        self,
        api_key: str,
        max_output_tokens_retry_ceiling: int,
        model: str = DEFAULT_TEXT_MODEL,
        trace_sink: LLMTraceSink | None = None,
    ) -> None:
        self._client = AsyncOpenAI(api_key=api_key, max_retries=0)
        self._model = model
        self._max_output_tokens_retry_ceiling = max(64, int(max_output_tokens_retry_ceiling))
        self._token_usage_totals = LLMTokenUsageTotals()
        self._trace_sink = trace_sink
        LOGGER.debug(
            "OpenAILLMClient initialized model=%s retry_ceiling=%d",
            model,
            self._max_output_tokens_retry_ceiling,
        )

    @property
    def capabilities(self) -> LLMProviderCapabilities:
        return LLMProviderCapabilities(
            native_developer_instructions=True,
            strict_structured_output=True,
            output_token_limit="hard",
            explicit_response_chaining=True,
            implicit_thread_history=False,
            prompt_cache_key="native",
            typed_terminal_status=True,
            typed_refusal=True,
            tool_disablement=True,
            turn_item_attestation=False,
            thread_archiving=False,
        )

    @property
    def max_output_tokens_retry_ceiling(self) -> int:
        """Effective ceiling for output-token budget expansion after token-limit hits."""
        return self._max_output_tokens_retry_ceiling

    def token_usage_totals(self) -> LLMTokenUsageTotals:
        """Return a snapshot of accumulated token usage counters."""
        return replace(self._token_usage_totals)

    async def close(self) -> None:
        """Close underlying OpenAI HTTP resources if supported by SDK/client mock."""
        close_method = getattr(self._client, "close", None)
        if close_method is None:
            return
        maybe_awaitable = close_method()
        if inspect.isawaitable(maybe_awaitable):
            await maybe_awaitable

    async def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        schema: type[T],
        *,
        max_tokens: int,
        effort: str = DEFAULT_OPENAI_REASONING_EFFORT,
        previous_response_id: str | None = None,
        prompt_cache_key: str | None = None,
        transport: LLMTransport = LLM_TRANSPORT_PROVIDER_DEFAULT,
        thread_scope: LLMThreadScope | None = None,
        prompt_spec: PromptSpec | None = None,
    ) -> tuple[T, str]:
        if prompt_spec is None:
            raise ValueError("OpenAI generation requires an explicit PromptSpec")
        if max_tokens < 1:
            raise ValueError("max_tokens must be positive")
        prompt_spec.assert_call_contract(
            system_prompt=system_prompt,
            rendered_request=user_prompt,
            schema=schema,
        )
        effort = normalize_reasoning_effort(
            effort,
            provider="OpenAI",
            allowed=OPENAI_REASONING_EFFORTS,
        )
        if self._trace_sink is not None:
            self._trace_sink.clear_last_trace_id()
        requested_transport, resolved_transport = self._split_transport_request(transport)
        if resolved_transport == LLM_TRANSPORT_BATCH:
            raise ValueError("OpenAI text generation does not support batch transport")
        local_retry_stats = LLMCallRetryStats()
        try:
            LOGGER.debug(
                "OpenAI generate start model=%s schema=%s effort=%s max_tokens=%s transport=%s prev_response=%s cache_key=%s prompt_lens=%s/%s",
                self._model,
                schema.__name__,
                effort,
                max_tokens,
                requested_transport,
                bool(previous_response_id),
                prompt_cache_key,
                len(system_prompt),
                len(user_prompt),
            )
            kwargs: dict = {
                "model": self._model,
                "instructions": system_prompt,
                "input": [{"role": "user", "content": user_prompt}],
                "text_format": schema,
                "max_output_tokens": max_tokens,
                "reasoning": {"effort": effort},
            }
            if previous_response_id:
                kwargs["previous_response_id"] = previous_response_id
            if prompt_cache_key:
                kwargs["prompt_cache_key"] = hashlib.sha256(prompt_cache_key.encode()).hexdigest()

            retries_left = TRANSIENT_JSON_RETRY_LIMIT
            transient_api_retries_left = TRANSIENT_API_RETRY_LIMIT
            missing_parsed_retries_left = MISSING_PARSED_RETRY_LIMIT
            max_tokens_retries_left = MAX_OUTPUT_TOKENS_RETRY_LIMIT
            token_limit_hit_count = 0
            token_limit_start_tokens: int | None = None
            token_limit_last_tokens: int | None = None
            attempt = 1
            response: object | None = None
            while True:
                try:
                    response = await self._client.responses.parse(**kwargs)
                except Exception as exc:
                    # Structured-output parsing may occasionally receive truncated JSON.
                    # Retry a few times to recover from transient transport/model truncation.
                    if retries_left > 0 and self._is_transient_json_parse_error(exc):
                        LOGGER.warning(
                            "OpenAI structured parse returned transient invalid JSON; retrying schema=%s attempt=%d retries_left=%d exc_type=%s",
                            schema.__name__,
                            attempt,
                            retries_left,
                            type(exc).__name__,
                        )
                        retries_left -= 1
                        attempt += 1
                        self._token_usage_totals.transient_json_retries += 1
                        local_retry_stats = replace(
                            local_retry_stats,
                            transient_json_retries=local_retry_stats.transient_json_retries + 1,
                        )
                        await asyncio.sleep(TRANSIENT_JSON_RETRY_BASE_DELAY_SEC * (attempt - 1))
                        continue
                    if isinstance(exc, ValidationError) or self._is_transient_json_parse_error(
                        exc
                    ):
                        terminal_error = LLMTerminalError(
                            "OpenAI response failed structured-output validation",
                            outcome=LLMAttemptOutcome.SCHEMA_INVALID,
                            retryable=False,
                        )
                        await self._trace_online_call(
                            prompt_spec=prompt_spec,
                            system_prompt=system_prompt,
                            user_prompt=user_prompt,
                            schema=schema,
                            transport=requested_transport,
                            provider_payload=_trace_provider_payload(kwargs),
                            response_payload=_trace_exception_response_payload(exc),
                            error=_trace_error_text(exc),
                            provider_outcome=terminal_error.outcome,
                        )
                        raise terminal_error from exc
                    if transient_api_retries_left > 0 and self._is_transient_api_error(exc):
                        status_code = getattr(exc, "status_code", None)
                        log_level = (
                            logging.ERROR
                            if isinstance(exc, RateLimitError) or status_code == 429
                            else logging.WARNING
                        )
                        LOGGER.log(
                            log_level,
                            "OpenAI request failed with transient API error; retrying schema=%s attempt=%d retries_left=%d status_code=%s exc_type=%s",
                            schema.__name__,
                            attempt,
                            transient_api_retries_left,
                            status_code,
                            type(exc).__name__,
                        )
                        transient_api_retries_left -= 1
                        attempt += 1
                        self._token_usage_totals.transient_api_retries += 1
                        local_retry_stats = replace(
                            local_retry_stats,
                            transient_api_retries=local_retry_stats.transient_api_retries + 1,
                        )
                        retry_step = TRANSIENT_API_RETRY_LIMIT - transient_api_retries_left
                        await asyncio.sleep(TRANSIENT_API_RETRY_BASE_DELAY_SEC * retry_step)
                        continue
                    if isinstance(exc, RateLimitError) or getattr(exc, "status_code", None) == 429:
                        LOGGER.error(
                            "OpenAI rate limit exceeded; all retries exhausted schema=%s attempts=%d status_code=%s exc_type=%s",
                            schema.__name__,
                            attempt,
                            getattr(exc, "status_code", None),
                            type(exc).__name__,
                        )
                    await self._trace_online_call(
                        prompt_spec=prompt_spec,
                        system_prompt=system_prompt,
                        user_prompt=user_prompt,
                        schema=schema,
                        transport=requested_transport,
                        provider_payload=_trace_provider_payload(kwargs),
                        response_payload=_trace_exception_response_payload(exc),
                        error=_trace_error_text(exc),
                        provider_outcome=LLMAttemptOutcome.PROVIDER_ERROR,
                    )
                    raise
                self._record_token_usage(self._extract_responses_api_usage(response))
                if self._is_incomplete_due_to_max_output_tokens(response):
                    current_max_tokens = int(kwargs.get("max_output_tokens", max_tokens))
                    expanded_max_tokens = self._expand_max_output_tokens(current_max_tokens)
                    token_limit_hit_count += 1
                    if token_limit_start_tokens is None:
                        token_limit_start_tokens = current_max_tokens
                    token_limit_last_tokens = current_max_tokens
                    LOGGER.error(
                        "LLM_TOKEN_LIMIT_HIT schema=%s attempt=%d hit_count=%d max_tokens=%d prompt_cache_key=%s previous_response_id=%s",
                        schema.__name__,
                        attempt,
                        token_limit_hit_count,
                        current_max_tokens,
                        prompt_cache_key,
                        previous_response_id,
                    )
                    if max_tokens_retries_left > 0 and expanded_max_tokens > current_max_tokens:
                        kwargs["max_output_tokens"] = expanded_max_tokens
                        LOGGER.warning(
                            "OpenAI response incomplete (max_output_tokens); retrying schema=%s attempt=%d retries_left=%d max_tokens=%d->%d",
                            schema.__name__,
                            attempt,
                            max_tokens_retries_left,
                            current_max_tokens,
                            expanded_max_tokens,
                        )
                        max_tokens_retries_left -= 1
                        attempt += 1
                        self._token_usage_totals.token_limit_retries += 1
                        local_retry_stats = replace(
                            local_retry_stats,
                            token_limit_retries=local_retry_stats.token_limit_retries + 1,
                        )
                        continue

                    self._token_usage_totals.token_limit_retries += 1
                    local_retry_stats = replace(
                        local_retry_stats,
                        token_limit_retries=local_retry_stats.token_limit_retries + 1,
                    )

                terminal_error = self._responses_terminal_error(response)
                if terminal_error is not None:
                    await self._trace_online_call(
                        prompt_spec=prompt_spec,
                        system_prompt=system_prompt,
                        user_prompt=user_prompt,
                        schema=schema,
                        transport=requested_transport,
                        provider_payload=_trace_provider_payload(kwargs),
                        response_payload=_trace_provider_payload(response),
                        output_text=self._extract_output_text(response),
                        usage=self._extract_responses_api_usage(response),
                        error=str(terminal_error),
                        provider_outcome=terminal_error.outcome,
                    )
                    raise terminal_error

                parsed = self._coerce_parsed_output(response=response, schema=schema)
                if parsed is not None:
                    if not isinstance(response.id, str) or not response.id:
                        LOGGER.error(
                            "OpenAI parse failed: missing response_id schema=%s", schema.__name__
                        )
                        error_msg = "OpenAI response is missing response_id"
                        await self._trace_online_call(
                            prompt_spec=prompt_spec,
                            system_prompt=system_prompt,
                            user_prompt=user_prompt,
                            schema=schema,
                            transport=requested_transport,
                            provider_payload=_trace_provider_payload(kwargs),
                            response_payload=_trace_provider_payload(response),
                            output_text=self._extract_output_text(response),
                            parsed=parsed,
                            usage=self._extract_responses_api_usage(response),
                            error=error_msg,
                            provider_outcome=LLMAttemptOutcome.PROVIDER_ERROR,
                        )
                        raise LLMTerminalError(
                            error_msg,
                            outcome=LLMAttemptOutcome.PROVIDER_ERROR,
                            retryable=False,
                        )
                    if token_limit_hit_count > 0:
                        LOGGER.error(
                            "LLM_TOKEN_LIMIT_RECOVERED schema=%s hits=%d max_tokens_start=%s max_tokens_last=%s max_tokens_final=%s response_id=%s prompt_cache_key=%s",
                            schema.__name__,
                            token_limit_hit_count,
                            token_limit_start_tokens,
                            token_limit_last_tokens,
                            kwargs.get("max_output_tokens"),
                            response.id,
                            prompt_cache_key,
                        )
                    LOGGER.debug(
                        "OpenAI generate done schema=%s response_id=%s",
                        schema.__name__,
                        response.id,
                    )
                    await self._trace_online_call(
                        prompt_spec=prompt_spec,
                        system_prompt=system_prompt,
                        user_prompt=user_prompt,
                        schema=schema,
                        transport=requested_transport,
                        provider_payload=_trace_provider_payload(kwargs),
                        response_payload=_trace_provider_payload(response),
                        output_text=self._extract_output_text(response),
                        parsed=parsed,
                        usage=self._extract_responses_api_usage(response),
                        provider_outcome=LLMAttemptOutcome.COMPLETED,
                    )
                    return parsed, response.id

                if missing_parsed_retries_left > 0:
                    LOGGER.warning(
                        "OpenAI parse missing structured output; retrying schema=%s attempt=%d retries_left=%d",
                        schema.__name__,
                        attempt,
                        missing_parsed_retries_left,
                    )
                    missing_parsed_retries_left -= 1
                    attempt += 1
                    self._token_usage_totals.missing_parsed_retries += 1
                    local_retry_stats = replace(
                        local_retry_stats,
                        missing_parsed_retries=local_retry_stats.missing_parsed_retries + 1,
                    )
                    continue
                break

            error_msg = "OpenAI response did not contain parsed structured output"
            if response is not None:
                status = getattr(response, "status", None)
                incomplete = getattr(response, "incomplete_details", None)
                output_text = self._extract_output_text(response)
                snippet = (output_text or "").strip()
                if len(snippet) > 280:
                    snippet = f"{snippet[:280]}..."
                LOGGER.error(
                    "OpenAI parse failed: missing structured output schema=%s status=%s incomplete=%s output_text=%r",
                    schema.__name__,
                    status,
                    incomplete,
                    snippet,
                )
            await self._trace_online_call(
                prompt_spec=prompt_spec,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                schema=schema,
                transport=requested_transport,
                provider_payload=_trace_provider_payload(kwargs),
                response_payload=_trace_provider_payload(response),
                output_text=self._extract_output_text(response) if response else None,
                error=error_msg,
                provider_outcome=LLMAttemptOutcome.SCHEMA_INVALID,
            )
            raise LLMTerminalError(
                error_msg,
                outcome=LLMAttemptOutcome.SCHEMA_INVALID,
                retryable=False,
            )
        finally:
            _accumulate_retry_stats(local_retry_stats)

    async def _trace_online_call(
        self,
        *,
        prompt_spec: PromptSpec,
        system_prompt: str,
        user_prompt: str,
        schema: type,
        transport: str,
        provider_payload: dict[str, Any] | None = None,
        response_payload: dict[str, Any] | None = None,
        output_text: str | None = None,
        parsed: object | None = None,
        usage: LLMTokenUsageTotals | None = None,
        error: str | None = None,
        provider_outcome: LLMAttemptOutcome | str = "",
    ) -> None:
        if self._trace_sink is None:
            return
        try:
            usage_dict = None
            if usage is not None:
                usage_dict = {
                    "input_tokens": usage.input_tokens,
                    "output_tokens": usage.output_tokens,
                    "total_tokens": usage.total_tokens,
                    "cached_input_tokens": usage.cached_input_tokens,
                    "reasoning_output_tokens": usage.reasoning_output_tokens,
                }
            parsed_dict = None
            if parsed is not None and hasattr(parsed, "model_dump"):
                parsed_dict = parsed.model_dump()
            await self._trace_sink.record_online_call(
                provider="openai",
                model=self._model,
                schema_name=schema.__name__,
                transport_requested=transport,
                transport_actual="online",
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                provider_payload=provider_payload,
                response_payload=response_payload,
                output_text=output_text,
                parsed_output=parsed_dict,
                usage=usage_dict,
                error=error,
                prompt_task_id=prompt_spec.task_id,
                prompt_version=prompt_spec.semantic_version,
                prompt_fingerprint=prompt_spec.fingerprint,
                prompt_content_hash=prompt_spec.content_hash,
                schema_hash=prompt_spec.schema_hash,
                provider_outcome=(
                    provider_outcome.value
                    if isinstance(provider_outcome, LLMAttemptOutcome)
                    else provider_outcome
                ),
            )
        except Exception:
            LOGGER.debug("OpenAI trace recording failed", exc_info=True)

    @staticmethod
    def _normalize_transport(transport: str) -> str:
        normalized = str(transport).strip().lower()
        if normalized == LLM_TRANSPORT_LIVE:
            return LLM_TRANSPORT_PROVIDER_DEFAULT
        if normalized not in ALLOWED_LLM_TRANSPORTS:
            raise ValueError(
                f"Unsupported LLM transport '{transport}'. Allowed: {sorted(ALLOWED_LLM_TRANSPORT_INPUTS)}"
            )
        return normalized

    @classmethod
    def _split_transport_request(cls, transport: str) -> tuple[str, str]:
        requested = str(transport).strip().lower()
        resolved = cls._normalize_transport(requested)
        if requested == LLM_TRANSPORT_LIVE:
            return LLM_TRANSPORT_LIVE, resolved
        return resolved, resolved

    def _expand_max_output_tokens(self, current: int) -> int:
        return expand_output_token_budget(
            current,
            ceiling=self._max_output_tokens_retry_ceiling,
        )

    @staticmethod
    def _is_incomplete_due_to_max_output_tokens(response: object) -> bool:
        status = _provider_text(response, "status").lower()
        if status != "incomplete":
            return False
        incomplete = _provider_field(response, "incomplete_details")
        return _provider_text(incomplete, "reason").lower() == "max_output_tokens"

    @staticmethod
    def _extract_responses_refusal(response: object) -> str:
        for item in _provider_field(response, "output", []) or []:
            for content in _provider_field(item, "content", []) or []:
                refusal = _provider_text(content, "refusal")
                content_type = _provider_text(content, "type").lower()
                if refusal:
                    return refusal
                if content_type == "refusal":
                    return "provider returned a refusal"
        return ""

    @classmethod
    def _responses_terminal_error(cls, response: object) -> LLMTerminalError | None:
        refusal = cls._extract_responses_refusal(response)
        if refusal:
            return LLMTerminalError(
                f"OpenAI refused the structured request: {refusal}",
                outcome=LLMAttemptOutcome.REFUSED,
                retryable=False,
            )

        status = _provider_text(response, "status").lower()
        if status == "completed":
            return None
        if not status:
            return LLMTerminalError(
                "OpenAI response is missing terminal status",
                outcome=LLMAttemptOutcome.PROVIDER_ERROR,
                retryable=False,
            )
        if status == "cancelled":
            return LLMTerminalError(
                "OpenAI response was cancelled",
                outcome=LLMAttemptOutcome.CANCELLED,
                retryable=False,
            )
        if status == "incomplete":
            incomplete = _provider_field(response, "incomplete_details")
            reason = _provider_text(incomplete, "reason").lower()
            if reason in {"content_filter", "safety"}:
                outcome = LLMAttemptOutcome.REFUSED
            elif reason in {"timeout", "timed_out"}:
                outcome = LLMAttemptOutcome.TIMED_OUT
            else:
                outcome = LLMAttemptOutcome.INCOMPLETE
            return LLMTerminalError(
                f"OpenAI response was incomplete: {reason or 'unknown reason'}",
                outcome=outcome,
                retryable=False,
            )
        if status == "failed":
            provider_error = _provider_field(response, "error")
            detail = _provider_text(provider_error, "message") or _provider_text(
                provider_error, "code"
            )
            return LLMTerminalError(
                f"OpenAI response failed: {detail or 'provider error'}",
                outcome=LLMAttemptOutcome.PROVIDER_ERROR,
                retryable=False,
            )
        return LLMTerminalError(
            f"OpenAI returned non-terminal response status {status!r}",
            outcome=LLMAttemptOutcome.PROVIDER_ERROR,
            retryable=True,
        )

    @staticmethod
    def _is_transient_json_parse_error(exc: Exception) -> bool:
        # An HTTP/API failure remains a provider/transport outcome even when
        # its diagnostic message happens to mention invalid JSON. Reclassifying
        # it as model output would apply the wrong retry budget and terminal
        # taxonomy.
        if isinstance(exc, (APIStatusError, APIConnectionError, APITimeoutError)) or isinstance(
            getattr(exc, "status_code", None), int
        ):
            return False
        if isinstance(exc, ValidationError):
            text = str(exc).lower()
            return "json_invalid" in text or "invalid json" in text or "eof while parsing" in text
        text = str(exc).lower()
        return "json_invalid" in text or "invalid json" in text or "eof while parsing" in text

    @staticmethod
    def _is_transient_api_error(exc: Exception) -> bool:
        if isinstance(
            exc,
            (APIConnectionError, APITimeoutError, InternalServerError, RateLimitError),
        ):
            return True
        if isinstance(exc, APIStatusError):
            status = getattr(exc, "status_code", None)
            if isinstance(status, int):
                return status in {408, 429, 499} or 500 <= status < 600
        status = getattr(exc, "status_code", None)
        if isinstance(status, int):
            return status in {408, 429, 499} or 500 <= status < 600
        return False

    @staticmethod
    def _strip_code_fence(text: str) -> str:
        stripped = text.strip()
        if not stripped.startswith("```"):
            return stripped
        stripped = re.sub(r"^```(?:json)?\s*", "", stripped, flags=re.IGNORECASE)
        stripped = re.sub(r"\s*```$", "", stripped)
        return stripped.strip()

    @staticmethod
    def _extract_output_text(response: object) -> str | None:
        direct = _provider_field(response, "output_text")
        if isinstance(direct, str) and direct.strip():
            return direct

        output_blocks = _provider_field(response, "output")
        if not isinstance(output_blocks, list):
            return None

        pieces: list[str] = []
        for item in output_blocks:
            contents = _provider_field(item, "content")
            if not isinstance(contents, list):
                continue
            for content in contents:
                text = _provider_field(content, "text")
                if isinstance(text, str) and text.strip():
                    pieces.append(text.strip())
        if not pieces:
            return None
        return "\n".join(pieces)

    def _record_token_usage(self, usage: LLMTokenUsageTotals | None) -> None:
        if usage is None:
            return
        self._token_usage_totals.requests_with_usage += usage.requests_with_usage
        self._token_usage_totals.input_tokens += usage.input_tokens
        self._token_usage_totals.output_tokens += usage.output_tokens
        self._token_usage_totals.total_tokens += usage.total_tokens
        self._token_usage_totals.cached_input_tokens += usage.cached_input_tokens
        self._token_usage_totals.reasoning_output_tokens += usage.reasoning_output_tokens
        self._token_usage_totals.online_requests += 1

    @staticmethod
    def _extract_responses_api_usage(response: object) -> LLMTokenUsageTotals | None:
        usage = getattr(response, "usage", None)
        if usage is None:
            return None
        input_tokens = int(getattr(usage, "input_tokens", 0) or 0)
        output_tokens = int(getattr(usage, "output_tokens", 0) or 0)
        total_tokens = int(getattr(usage, "total_tokens", input_tokens + output_tokens) or 0)
        input_details = getattr(usage, "input_tokens_details", None)
        output_details = getattr(usage, "output_tokens_details", None)
        cached_input_tokens = int(getattr(input_details, "cached_tokens", 0) or 0)
        reasoning_output_tokens = int(getattr(output_details, "reasoning_tokens", 0) or 0)
        return LLMTokenUsageTotals(
            requests_with_usage=1,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            total_tokens=total_tokens,
            cached_input_tokens=cached_input_tokens,
            reasoning_output_tokens=reasoning_output_tokens,
        )

    @classmethod
    def _coerce_parsed_output(cls, *, response: object, schema: type[T]) -> T | None:
        # The SDK's convenience parser may coerce JSON scalars before exposing
        # ``output_parsed``.  The provider's raw JSON text is therefore the
        # authoritative validation boundary whenever it is available.
        output_text = cls._extract_output_text(response)
        if output_text:
            candidate = cls._strip_code_fence(output_text)
            try:
                return validate_json_strict(schema, candidate)
            except ValidationError as exc:
                LOGGER.debug(
                    "OpenAI raw output failed strict validation schema=%s exc=%s",
                    schema.__name__,
                    type(exc).__name__,
                )
                return None

        # SDK-parsed values are advisory regardless of whether a helper exposes
        # them as a Pydantic model or a decoded mapping. Without the provider's
        # raw JSON text there is no independent evidence that helper-side
        # coercion or normalization did not occur.
        return None


class GoogleLLMClient:
    """Google Vertex client with batch-by-default structured generation.

    Non-interactive requests use the native Vertex Batch API with GCS staging.
    Realtime interactive feedback may opt into the OpenAI-compatible Chat
    Completions endpoint via ``transport="online"``. OpenAI-specific features
    (``previous_response_id``, ``prompt_cache_key``) are silently ignored and
    the returned response_id is always a synthetic local string.
    """

    def __init__(
        self,
        service_account_key_path: str | Path,
        max_output_tokens_retry_ceiling: int,
        location: str,
        model: str = DEFAULT_GOOGLE_TEXT_MODEL,
        batch_gcs_bucket_name: str = "",
        batch_poll_interval_sec: float = 30.0,
        trace_sink: LLMTraceSink | None = None,
    ) -> None:
        self._service_account_key_path = Path(service_account_key_path).expanduser().resolve()
        self._project_id = self._load_project_id(self._service_account_key_path)
        self._location = location.strip().lower()
        self._client = AsyncOpenAI(
            api_key="vertex-access-token-pending",
            base_url=self._build_base_url(project_id=self._project_id, location=self._location),
            max_retries=0,
        )
        self._model = model
        self._max_output_tokens_retry_ceiling = max(64, int(max_output_tokens_retry_ceiling))
        self._response_counter = 0
        self._online_token_usage_totals = LLMTokenUsageTotals()
        self._credentials: service_account.Credentials | None = None
        self._auth_request: GoogleAuthRequest | None = None
        self._refresh_lock = asyncio.Lock()
        self._batch_gcs_bucket_name = batch_gcs_bucket_name.strip()
        self._batch_poll_interval_sec = max(0.1, float(batch_poll_interval_sec))
        self._shared_batch_collector: BatchLLMCollector | None = None
        self._batch_collectors: list[BatchLLMCollector] = []
        self._trace_sink = trace_sink
        LOGGER.debug(
            "GoogleLLMClient initialized model=%s project_id=%s location=%s retry_ceiling=%d batch_bucket=%s batch_poll=%.1fs",
            model,
            self._project_id,
            self._location,
            self._max_output_tokens_retry_ceiling,
            self._batch_gcs_bucket_name or "<auto>",
            self._batch_poll_interval_sec,
        )

    @staticmethod
    def _load_project_id(service_account_key_path: Path) -> str:
        try:
            payload = json.loads(service_account_key_path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise ValueError(
                f"Google service-account key file does not exist: {service_account_key_path}"
            ) from exc
        except json.JSONDecodeError as exc:
            raise ValueError(
                "Google service-account key file must contain valid JSON: "
                f"{service_account_key_path}"
            ) from exc

        project_id = payload.get("project_id")
        if not isinstance(project_id, str) or not project_id.strip():
            raise ValueError(
                "Google service-account key JSON must contain non-empty project_id: "
                f"{service_account_key_path}"
            )
        return project_id.strip()

    @staticmethod
    def _build_base_url(*, project_id: str, location: str) -> str:
        return VERTEX_OPENAI_BASE_URL_TEMPLATE.format(project_id=project_id, location=location)

    @staticmethod
    def _derive_batch_bucket_name(project_id: str) -> str:
        normalized = re.sub(r"[^a-z0-9-]+", "-", project_id.strip().lower())
        normalized = re.sub(r"-{2,}", "-", normalized).strip("-")
        if not normalized:
            raise ValueError("Cannot derive Google Batch bucket name from empty project_id")

        suffix = hashlib.sha1(project_id.encode("utf-8")).hexdigest()[:8]
        max_project_len = 63 - len("yki-batch--") - len(suffix)
        project_segment = normalized[:max_project_len].rstrip("-")
        if not project_segment:
            project_segment = "project"
        bucket_name = f"yki-batch-{project_segment}-{suffix}"
        if not bucket_name[-1].isalnum():
            bucket_name = f"{bucket_name[:-1]}0"
        return bucket_name

    def _ensure_credentials(self) -> service_account.Credentials:
        if self._credentials is None:
            self._credentials = service_account.Credentials.from_service_account_file(
                str(self._service_account_key_path),
                scopes=[GOOGLE_CLOUD_PLATFORM_SCOPE],
            )
        if self._auth_request is None:
            self._auth_request = GoogleAuthRequest()
        return self._credentials

    def _current_access_token(self) -> str | None:
        if self._credentials is None:
            return None
        token = getattr(self._credentials, "token", None)
        if getattr(self._credentials, "valid", False) and isinstance(token, str) and token:
            return token
        return None

    def _refresh_access_token_sync(self) -> str:
        credentials = self._ensure_credentials()
        assert self._auth_request is not None
        credentials.refresh(self._auth_request)
        token = getattr(credentials, "token", None)
        if not isinstance(token, str) or not token:
            raise RuntimeError("Vertex credentials refresh did not produce an access token")
        return token

    async def _ensure_access_token(self) -> str:
        token = self._current_access_token()
        if token is not None:
            self._client.api_key = token
            return token

        async with self._refresh_lock:
            token = self._current_access_token()
            if token is None:
                token = await asyncio.to_thread(self._refresh_access_token_sync)
                LOGGER.debug(
                    "GoogleLLMClient refreshed Vertex access token project_id=%s location=%s",
                    self._project_id,
                    self._location,
                )
            self._client.api_key = token
            return token

    async def _force_refresh_access_token(self) -> str:
        async with self._refresh_lock:
            token = await asyncio.to_thread(self._refresh_access_token_sync)
            LOGGER.debug(
                "GoogleLLMClient force-refreshed Vertex access token project_id=%s location=%s",
                self._project_id,
                self._location,
            )
            self._client.api_key = token
            return token

    @property
    def capabilities(self) -> LLMProviderCapabilities:
        return LLMProviderCapabilities(
            native_developer_instructions=True,
            strict_structured_output=True,
            output_token_limit="hard",
            explicit_response_chaining=False,
            implicit_thread_history=False,
            prompt_cache_key="none",
            typed_terminal_status=True,
            typed_refusal=True,
            tool_disablement=True,
            turn_item_attestation=False,
            thread_archiving=False,
        )

    @property
    def max_output_tokens_retry_ceiling(self) -> int:
        """Effective ceiling for output-token budget expansion after token-limit hits."""
        return self._max_output_tokens_retry_ceiling

    def token_usage_totals(self) -> LLMTokenUsageTotals:
        """Return a snapshot of accumulated token usage counters."""
        totals = replace(self._online_token_usage_totals)
        collectors = list(getattr(self, "_batch_collectors", []))
        if self._shared_batch_collector is not None and all(
            collector is not self._shared_batch_collector for collector in collectors
        ):
            collectors.append(self._shared_batch_collector)
        seen: set[int] = set()
        for collector in collectors:
            collector_id = id(collector)
            if collector_id in seen:
                continue
            seen.add(collector_id)
            batch_totals = collector.token_usage_totals()
            totals.requests_with_usage += batch_totals.requests_with_usage
            totals.input_tokens += batch_totals.input_tokens
            totals.output_tokens += batch_totals.output_tokens
            totals.total_tokens += batch_totals.total_tokens
            totals.cached_input_tokens += batch_totals.cached_input_tokens
            totals.reasoning_output_tokens += batch_totals.reasoning_output_tokens
            totals.batch_jobs += batch_totals.batch_jobs
            # Retry counters must survive the merge too: a collector-side
            # token-limit/transient retry is a failure signal for live
            # acceptance (LT29), not droppable accounting.
            totals.token_limit_retries += batch_totals.token_limit_retries
            totals.transient_json_retries += batch_totals.transient_json_retries
            totals.transient_api_retries += batch_totals.transient_api_retries
            totals.missing_parsed_retries += batch_totals.missing_parsed_retries
        return totals

    async def close(self) -> None:
        """Close online and native Batch provider HTTP resources."""
        if getattr(self, "_closed", False):
            return
        self._closed = True
        close_errors: list[Exception] = []

        close_method = getattr(self._client, "close", None)
        if close_method is not None:
            try:
                maybe_awaitable = close_method()
                if inspect.isawaitable(maybe_awaitable):
                    await maybe_awaitable
            except Exception as exc:
                close_errors.append(exc)

        collectors = list(getattr(self, "_batch_collectors", []))
        shared_collector = getattr(self, "_shared_batch_collector", None)
        if shared_collector is not None:
            collectors.append(shared_collector)
        closed_provider_clients: set[int] = set()
        for collector in collectors:
            for attribute in ("_genai_client", "_gcs_client"):
                provider_client = getattr(collector, attribute, None)
                if provider_client is None or id(provider_client) in closed_provider_clients:
                    continue
                provider_close = getattr(provider_client, "close", None)
                if provider_close is None:
                    continue
                closed_provider_clients.add(id(provider_client))
                try:
                    close_result = await asyncio.to_thread(provider_close)
                    if inspect.isawaitable(close_result):
                        await close_result
                except Exception as exc:
                    close_errors.append(exc)

        if close_errors:
            raise close_errors[0]

    def create_batch_collector(
        self,
        *,
        gcs_bucket_name: str | None = None,
        poll_interval_sec: float | None = None,
    ) -> "BatchLLMCollector":
        """Create a BatchLLMCollector sharing this client's credentials.

        Uses a configured GCS bucket for staging batch input/output JSONL files.
        If no bucket name is provided, a project-scoped default bucket name is
        derived automatically from the Google Cloud project id.
        The model name is converted from OpenAI-compat format (google/model)
        to native genai format (model) automatically.
        """
        configured_bucket_name = self._batch_gcs_bucket_name
        if not configured_bucket_name:
            configured_bucket_name = self._derive_batch_bucket_name(self._project_id)
        if gcs_bucket_name is None:
            bucket_name = configured_bucket_name
            uses_config_bucket = True
        else:
            requested_bucket = str(gcs_bucket_name).strip()
            bucket_name = requested_bucket or configured_bucket_name
            uses_config_bucket = not requested_bucket or requested_bucket == configured_bucket_name
        poll_interval = (
            self._batch_poll_interval_sec
            if poll_interval_sec is None
            else max(0.1, float(poll_interval_sec))
        )
        uses_config_poll = poll_interval == self._batch_poll_interval_sec
        if not self._batch_gcs_bucket_name and bucket_name == configured_bucket_name:
            LOGGER.debug(
                "Auto-derived Google Batch bucket name project=%s bucket=%s",
                self._project_id,
                bucket_name,
            )

        if uses_config_bucket and uses_config_poll and self._shared_batch_collector is not None:
            return self._shared_batch_collector.fork()

        from google import genai
        from google.cloud import storage as gcs_storage

        from yki.llm.batch_collector import BatchLLMCollector

        credentials = self._ensure_credentials()

        genai_client = genai.Client(
            vertexai=True,
            project=self._project_id,
            location=self._location,
            credentials=credentials,
        )

        gcs_client = gcs_storage.Client(
            project=self._project_id,
            credentials=credentials,
        )

        # Convert OpenAI-compat model name (e.g. "google/gemini-3.1-pro-preview")
        # to native genai format (e.g. "gemini-3.1-pro-preview")
        native_model = self._model
        if native_model.startswith("google/"):
            native_model = native_model[len("google/") :]

        LOGGER.debug(
            "Created BatchLLMCollector project=%s location=%s bucket=%s model=%s",
            self._project_id,
            self._location,
            bucket_name,
            native_model,
        )

        # Map Vertex location to a GCS-compatible location for auto-created buckets.
        gcs_location = self._location.upper() if self._location != "global" else "US"

        collector = BatchLLMCollector(
            genai_client=genai_client,
            gcs_client=gcs_client,
            gcs_bucket_name=bucket_name,
            model=native_model,
            poll_interval_sec=poll_interval,
            gcs_location=gcs_location,
            trace_sink=self._trace_sink,
        )
        self._batch_collectors.append(collector)
        if uses_config_bucket and uses_config_poll:
            self._shared_batch_collector = collector
            return collector.fork()
        return collector

    async def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        schema: type[T],
        *,
        max_tokens: int,
        effort: str = DEFAULT_GOOGLE_REASONING_EFFORT,
        previous_response_id: str | None = None,
        prompt_cache_key: str | None = None,
        transport: LLMTransport = LLM_TRANSPORT_PROVIDER_DEFAULT,
        thread_scope: LLMThreadScope | None = None,
        prompt_spec: PromptSpec | None = None,
    ) -> tuple[T, str]:
        if prompt_spec is None:
            raise ValueError("Google generation requires an explicit PromptSpec")
        if max_tokens < 1:
            raise ValueError("max_tokens must be positive")
        prompt_spec.assert_call_contract(
            system_prompt=system_prompt,
            rendered_request=user_prompt,
            schema=schema,
        )
        effort = normalize_reasoning_effort(
            effort,
            provider="Google",
            allowed=GOOGLE_REASONING_EFFORTS,
        )
        if self._trace_sink is not None:
            self._trace_sink.clear_last_trace_id()
        requested_transport, resolved_transport = OpenAILLMClient._split_transport_request(
            transport
        )
        if resolved_transport == LLM_TRANSPORT_PROVIDER_DEFAULT:
            resolved_transport = LLM_TRANSPORT_BATCH
        if resolved_transport == LLM_TRANSPORT_ONLINE:
            return await self._generate_online(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                schema=schema,
                max_tokens=max_tokens,
                effort=effort,
                previous_response_id=previous_response_id,
                prompt_cache_key=prompt_cache_key,
                transport_requested=requested_transport,
                prompt_spec=prompt_spec,
            )
        return await self._generate_batch(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            schema=schema,
            max_tokens=max_tokens,
            effort=effort,
            previous_response_id=previous_response_id,
            prompt_cache_key=prompt_cache_key,
            transport_requested=requested_transport,
            prompt_spec=prompt_spec,
        )

    async def _generate_online(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        schema: type[T],
        max_tokens: int,
        effort: str,
        previous_response_id: str | None,
        prompt_cache_key: str | None,
        transport_requested: LLMTransport,
        prompt_spec: PromptSpec,
    ) -> tuple[T, str]:
        local_retry_stats = LLMCallRetryStats()
        try:
            LOGGER.debug(
                "Google generate start model=%s schema=%s transport=%s max_tokens=%s prompt_lens=%s/%s",
                self._model,
                schema.__name__,
                LLM_TRANSPORT_ONLINE,
                max_tokens,
                len(system_prompt),
                len(user_prompt),
            )
            kwargs: dict = {
                "model": self._model,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                "response_format": schema,
                "max_tokens": max_tokens,
                "reasoning_effort": effort,
            }

            retries_left = TRANSIENT_JSON_RETRY_LIMIT
            transient_api_retries_left = TRANSIENT_API_RETRY_LIMIT
            missing_parsed_retries_left = MISSING_PARSED_RETRY_LIMIT
            max_tokens_retries_left = MAX_OUTPUT_TOKENS_RETRY_LIMIT
            token_limit_hit_count = 0
            token_limit_start_tokens: int | None = None
            token_limit_last_tokens: int | None = None
            attempt = 1
            response: object | None = None

            while True:
                try:
                    await self._ensure_access_token()
                    response = await self._client.beta.chat.completions.parse(**kwargs)
                except Exception as exc:
                    if isinstance(exc, ContentFilterFinishReasonError):
                        # openai 3.3.1 does not attach the completion to this
                        # exception. Keep the extraction defensive for a future
                        # SDK version, but never synthesize provider evidence.
                        completion = getattr(exc, "completion", None)
                        completion_usage = (
                            self._extract_chat_completion_usage(completion)
                            if completion is not None
                            else None
                        )
                        self._record_token_usage(completion_usage)
                        terminal_error = LLMTerminalError(
                            "Google refused the structured request: content_filter",
                            outcome=LLMAttemptOutcome.REFUSED,
                            retryable=False,
                        )
                        await self._trace_google_online_call(
                            prompt_spec=prompt_spec,
                            system_prompt=system_prompt,
                            user_prompt=user_prompt,
                            schema=schema,
                            transport_requested=transport_requested,
                            provider_payload=_trace_provider_payload(kwargs),
                            response_payload=_trace_provider_payload(completion),
                            output_text=(
                                self._extract_chat_content(completion)
                                if completion is not None
                                else None
                            ),
                            usage=completion_usage,
                            error=_trace_error_text(exc),
                            provider_outcome=terminal_error.outcome,
                        )
                        raise terminal_error from exc

                    if isinstance(exc, LengthFinishReasonError):
                        completion = exc.completion
                        completion_usage = self._extract_chat_completion_usage(completion)
                        self._record_token_usage(completion_usage)
                        current_max_tokens = int(kwargs.get("max_tokens", max_tokens))
                        expanded_max_tokens = self._expand_max_output_tokens(current_max_tokens)
                        token_limit_hit_count += 1
                        if token_limit_start_tokens is None:
                            token_limit_start_tokens = current_max_tokens
                        token_limit_last_tokens = current_max_tokens
                        LOGGER.error(
                            "LLM_TOKEN_LIMIT_HIT schema=%s attempt=%d hit_count=%d max_tokens=%d",
                            schema.__name__,
                            attempt,
                            token_limit_hit_count,
                            current_max_tokens,
                        )
                        if (
                            max_tokens_retries_left > 0
                            and expanded_max_tokens > current_max_tokens
                        ):
                            kwargs["max_tokens"] = expanded_max_tokens
                            LOGGER.warning(
                                "Google structured parse hit max_tokens; retrying schema=%s attempt=%d retries_left=%d max_tokens=%d->%d",
                                schema.__name__,
                                attempt,
                                max_tokens_retries_left,
                                current_max_tokens,
                                expanded_max_tokens,
                            )
                            max_tokens_retries_left -= 1
                            attempt += 1
                            self._online_token_usage_totals.token_limit_retries += 1
                            local_retry_stats = replace(
                                local_retry_stats,
                                token_limit_retries=local_retry_stats.token_limit_retries + 1,
                            )
                            continue

                        # No retry can be made (budget ceiling or retry budget
                        # exhausted). Persist the terminal hit as well as the log
                        # marker so live acceptance cannot miss it under xdist.
                        self._online_token_usage_totals.token_limit_retries += 1
                        local_retry_stats = replace(
                            local_retry_stats,
                            token_limit_retries=local_retry_stats.token_limit_retries + 1,
                        )
                        terminal_error = LLMTerminalError(
                            "Google response was incomplete: max_tokens",
                            outcome=LLMAttemptOutcome.INCOMPLETE,
                            retryable=False,
                            provider_attempt_id=_provider_text(completion, "id"),
                        )
                        await self._trace_google_online_call(
                            prompt_spec=prompt_spec,
                            system_prompt=system_prompt,
                            user_prompt=user_prompt,
                            schema=schema,
                            transport_requested=transport_requested,
                            provider_payload=_trace_provider_payload(kwargs),
                            response_payload=_trace_provider_payload(completion),
                            output_text=self._extract_chat_content(completion),
                            usage=completion_usage,
                            error=_trace_error_text(exc),
                            provider_outcome=terminal_error.outcome,
                        )
                        raise terminal_error from exc
                    if retries_left > 0 and OpenAILLMClient._is_transient_json_parse_error(exc):
                        LOGGER.warning(
                            "Google structured parse transient JSON error; retrying schema=%s attempt=%d retries_left=%d exc_type=%s",
                            schema.__name__,
                            attempt,
                            retries_left,
                            type(exc).__name__,
                        )
                        retries_left -= 1
                        attempt += 1
                        self._online_token_usage_totals.transient_json_retries += 1
                        local_retry_stats = replace(
                            local_retry_stats,
                            transient_json_retries=local_retry_stats.transient_json_retries + 1,
                        )
                        await asyncio.sleep(TRANSIENT_JSON_RETRY_BASE_DELAY_SEC * (attempt - 1))
                        continue
                    if isinstance(
                        exc, ValidationError
                    ) or OpenAILLMClient._is_transient_json_parse_error(exc):
                        terminal_error = LLMTerminalError(
                            "Google response failed structured-output validation",
                            outcome=LLMAttemptOutcome.SCHEMA_INVALID,
                            retryable=False,
                        )
                        await self._trace_google_online_call(
                            prompt_spec=prompt_spec,
                            system_prompt=system_prompt,
                            user_prompt=user_prompt,
                            schema=schema,
                            transport_requested=transport_requested,
                            provider_payload=_trace_provider_payload(kwargs),
                            response_payload=_trace_exception_response_payload(exc),
                            error=_trace_error_text(exc),
                            provider_outcome=terminal_error.outcome,
                        )
                        raise terminal_error from exc
                    status_code = getattr(exc, "status_code", None)
                    if status_code == 401 and transient_api_retries_left > 0:
                        LOGGER.warning(
                            "Google request returned 401; refreshing Vertex access token and retrying schema=%s attempt=%d retries_left=%d exc_type=%s",
                            schema.__name__,
                            attempt,
                            transient_api_retries_left,
                            type(exc).__name__,
                        )
                        transient_api_retries_left -= 1
                        attempt += 1
                        self._online_token_usage_totals.transient_api_retries += 1
                        local_retry_stats = replace(
                            local_retry_stats,
                            transient_api_retries=local_retry_stats.transient_api_retries + 1,
                        )
                        try:
                            await self._force_refresh_access_token()
                        except Exception as refresh_exc:
                            terminal_error = LLMTerminalError(
                                "Google access-token refresh failed",
                                outcome=LLMAttemptOutcome.PROVIDER_ERROR,
                                retryable=True,
                            )
                            await self._trace_google_online_call(
                                prompt_spec=prompt_spec,
                                system_prompt=system_prompt,
                                user_prompt=user_prompt,
                                schema=schema,
                                transport_requested=transport_requested,
                                provider_payload=_trace_provider_payload(kwargs),
                                response_payload=_trace_exception_response_payload(exc),
                                error=(
                                    f"{_trace_error_text(exc)}; access-token refresh failed: "
                                    f"{_trace_error_text(refresh_exc)}"
                                ),
                                provider_outcome=terminal_error.outcome,
                            )
                            raise terminal_error from refresh_exc
                        continue
                    if transient_api_retries_left > 0 and OpenAILLMClient._is_transient_api_error(
                        exc
                    ):
                        log_level = (
                            logging.ERROR
                            if isinstance(exc, RateLimitError) or status_code == 429
                            else logging.WARNING
                        )
                        LOGGER.log(
                            log_level,
                            "Google request transient API error; retrying schema=%s attempt=%d retries_left=%d status_code=%s exc_type=%s",
                            schema.__name__,
                            attempt,
                            transient_api_retries_left,
                            status_code,
                            type(exc).__name__,
                        )
                        transient_api_retries_left -= 1
                        attempt += 1
                        self._online_token_usage_totals.transient_api_retries += 1
                        local_retry_stats = replace(
                            local_retry_stats,
                            transient_api_retries=local_retry_stats.transient_api_retries + 1,
                        )
                        retry_step = TRANSIENT_API_RETRY_LIMIT - transient_api_retries_left
                        await asyncio.sleep(TRANSIENT_API_RETRY_BASE_DELAY_SEC * retry_step)
                        continue
                    if isinstance(exc, RateLimitError) or getattr(exc, "status_code", None) == 429:
                        LOGGER.error(
                            "Google rate limit exceeded; all retries exhausted schema=%s attempts=%d status_code=%s exc_type=%s",
                            schema.__name__,
                            attempt,
                            getattr(exc, "status_code", None),
                            type(exc).__name__,
                        )
                    await self._trace_google_online_call(
                        prompt_spec=prompt_spec,
                        system_prompt=system_prompt,
                        user_prompt=user_prompt,
                        schema=schema,
                        transport_requested=transport_requested,
                        provider_payload=_trace_provider_payload(kwargs),
                        response_payload=_trace_exception_response_payload(exc),
                        error=_trace_error_text(exc),
                        provider_outcome=LLMAttemptOutcome.PROVIDER_ERROR,
                    )
                    raise

                self._record_token_usage(self._extract_chat_completion_usage(response))
                if self._is_incomplete_due_to_finish_reason(response):
                    current_max_tokens = int(kwargs.get("max_tokens", max_tokens))
                    expanded_max_tokens = self._expand_max_output_tokens(current_max_tokens)
                    token_limit_hit_count += 1
                    if token_limit_start_tokens is None:
                        token_limit_start_tokens = current_max_tokens
                    token_limit_last_tokens = current_max_tokens
                    LOGGER.error(
                        "LLM_TOKEN_LIMIT_HIT schema=%s attempt=%d hit_count=%d max_tokens=%d",
                        schema.__name__,
                        attempt,
                        token_limit_hit_count,
                        current_max_tokens,
                    )
                    if max_tokens_retries_left > 0 and expanded_max_tokens > current_max_tokens:
                        kwargs["max_tokens"] = expanded_max_tokens
                        max_tokens_retries_left -= 1
                        attempt += 1
                        self._online_token_usage_totals.token_limit_retries += 1
                        local_retry_stats = replace(
                            local_retry_stats,
                            token_limit_retries=local_retry_stats.token_limit_retries + 1,
                        )
                        continue

                    self._online_token_usage_totals.token_limit_retries += 1
                    local_retry_stats = replace(
                        local_retry_stats,
                        token_limit_retries=local_retry_stats.token_limit_retries + 1,
                    )

                terminal_error = self._chat_terminal_error(response)
                if terminal_error is not None:
                    await self._trace_google_online_call(
                        prompt_spec=prompt_spec,
                        system_prompt=system_prompt,
                        user_prompt=user_prompt,
                        schema=schema,
                        transport_requested=transport_requested,
                        provider_payload=_trace_provider_payload(kwargs),
                        response_payload=_trace_provider_payload(response),
                        output_text=self._extract_chat_content(response),
                        usage=self._extract_chat_completion_usage(response),
                        error=str(terminal_error),
                        provider_outcome=terminal_error.outcome,
                    )
                    raise terminal_error

                parsed = self._coerce_parsed_output(response=response, schema=schema)
                if parsed is not None:
                    self._response_counter += 1
                    synthetic_id = f"{GOOGLE_DUMMY_RESPONSE_ID_PREFIX}{self._response_counter}"
                    if token_limit_hit_count > 0:
                        LOGGER.error(
                            "LLM_TOKEN_LIMIT_RECOVERED schema=%s hits=%d max_tokens_start=%s max_tokens_last=%s max_tokens_final=%s",
                            schema.__name__,
                            token_limit_hit_count,
                            token_limit_start_tokens,
                            token_limit_last_tokens,
                            kwargs.get("max_tokens"),
                        )
                    LOGGER.debug(
                        "Google generate done schema=%s synthetic_id=%s",
                        schema.__name__,
                        synthetic_id,
                    )
                    await self._trace_google_online_call(
                        prompt_spec=prompt_spec,
                        system_prompt=system_prompt,
                        user_prompt=user_prompt,
                        schema=schema,
                        transport_requested=transport_requested,
                        provider_payload=_trace_provider_payload(kwargs),
                        response_payload=_trace_provider_payload(response),
                        output_text=self._extract_chat_content(response),
                        parsed=parsed,
                        usage=self._extract_chat_completion_usage(response),
                        provider_outcome=LLMAttemptOutcome.COMPLETED,
                    )
                    return parsed, synthetic_id

                if missing_parsed_retries_left > 0:
                    LOGGER.warning(
                        "Google parse missing structured output; retrying schema=%s attempt=%d retries_left=%d",
                        schema.__name__,
                        attempt,
                        missing_parsed_retries_left,
                    )
                    missing_parsed_retries_left -= 1
                    attempt += 1
                    self._online_token_usage_totals.missing_parsed_retries += 1
                    local_retry_stats = replace(
                        local_retry_stats,
                        missing_parsed_retries=local_retry_stats.missing_parsed_retries + 1,
                    )
                    continue
                break

            error_msg = "Google response did not contain parsed structured output"
            if response is not None:
                output_text = self._extract_chat_content(response)
                snippet = (output_text or "").strip()
                if len(snippet) > 280:
                    snippet = f"{snippet[:280]}..."
                LOGGER.error(
                    "Google parse failed: missing structured output schema=%s output_text=%r",
                    schema.__name__,
                    snippet,
                )
            await self._trace_google_online_call(
                prompt_spec=prompt_spec,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                schema=schema,
                transport_requested=transport_requested,
                provider_payload=_trace_provider_payload(kwargs),
                response_payload=_trace_provider_payload(response),
                output_text=self._extract_chat_content(response) if response else None,
                error=error_msg,
                provider_outcome=LLMAttemptOutcome.SCHEMA_INVALID,
            )
            raise LLMTerminalError(
                error_msg,
                outcome=LLMAttemptOutcome.SCHEMA_INVALID,
                retryable=False,
            )
        finally:
            _accumulate_retry_stats(local_retry_stats)

    async def _generate_batch(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        schema: type[T],
        max_tokens: int,
        effort: str,
        previous_response_id: str | None,
        prompt_cache_key: str | None,
        transport_requested: LLMTransport,
        prompt_spec: PromptSpec,
    ) -> tuple[T, str]:
        del previous_response_id, prompt_cache_key
        from yki.llm.batch_collector import BatchLLMCollector, BatchRequest

        local_retry_stats = LLMCallRetryStats()
        try:
            LOGGER.debug(
                "Google generate start model=%s schema=%s transport=%s max_tokens=%s prompt_lens=%s/%s",
                self._model,
                schema.__name__,
                LLM_TRANSPORT_BATCH,
                max_tokens,
                len(system_prompt),
                len(user_prompt),
            )

            collector = self._get_shared_batch_collector()
            retries_left = TRANSIENT_JSON_RETRY_LIMIT
            transient_api_retries_left = TRANSIENT_API_RETRY_LIMIT
            missing_parsed_retries_left = MISSING_PARSED_RETRY_LIMIT
            max_tokens_retries_left = MAX_OUTPUT_TOKENS_RETRY_LIMIT
            token_limit_hit_count = 0
            token_limit_start_tokens: int | None = None
            token_limit_last_tokens: int | None = None
            attempt = 1
            untracked_batch_jobs_submitted = 0
            last_raw_content: str | None = None

            async def _raise_after_tracked_submit(
                *,
                error_msg: str,
                request_payload: dict[str, Any],
                custom_id: str,
                submitted: Any,
                batch_result: Any | None = None,
                exc: Exception | None = None,
                raise_exc: RuntimeError | None = None,
            ) -> None:
                response_payload = (
                    batch_result.response_payload
                    if batch_result is not None
                    else _trace_exception_response_payload(exc)
                    if exc is not None
                    else None
                )
                output_text = batch_result.raw_content if batch_result is not None else None
                final_exc = raise_exc if raise_exc is not None else RuntimeError(error_msg)
                if isinstance(final_exc, LLMTokenLimitError):
                    provider_outcome = LLMAttemptOutcome.INCOMPLETE
                elif isinstance(final_exc, LLMBatchOutputUnparseableError):
                    provider_outcome = LLMAttemptOutcome.SCHEMA_INVALID
                else:
                    provider_outcome = LLMAttemptOutcome.PROVIDER_ERROR
                await self._trace_google_batch_single_call(
                    prompt_spec=prompt_spec,
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    schema=schema,
                    transport_requested=transport_requested,
                    provider_payload=batch_result.request_payload
                    if batch_result is not None and batch_result.request_payload is not None
                    else request_payload,
                    response_payload=response_payload,
                    output_text=output_text,
                    error=error_msg,
                    custom_id=custom_id,
                    batch_job_name=submitted.job_name,
                    provider_outcome=provider_outcome,
                )
                if exc is not None:
                    raise final_exc from exc
                raise final_exc

            def _untracked_batch_retry_allowed(*, tracked_stage_submit: bool) -> bool:
                return (
                    tracked_stage_submit
                    or untracked_batch_jobs_submitted < UNTRACKED_BATCH_JOB_ATTEMPT_LIMIT
                )

            while True:
                custom_id = f"req-{schema.__name__}-{self._response_counter + attempt}"
                request = BatchRequest(
                    custom_id=custom_id,
                    model=self._model,
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    schema=schema,
                    max_tokens=max_tokens,
                    reasoning_effort=effort,
                    record_collector_traces=False,
                )
                request_payload = BatchLLMCollector._build_request_payload(request)["request"]
                submitted = None
                batch_result = None
                tracked_stage_submit = False
                try:
                    submitted = await collector.submit_detached([request])
                    untracked_batch_jobs_submitted += 1
                    hook = BATCH_JOB_SUBMITTED_HOOK.get(None)
                    if hook is not None:
                        tracked_stage_submit = True
                        await hook(
                            submitted.job_name,
                            submitted.input_gcs_uri,
                            submitted.output_gcs_prefix,
                            [custom_id],
                        )
                    results = await collector.poll_and_download(submitted)
                except Exception as exc:
                    if submitted is not None and tracked_stage_submit:
                        await _raise_after_tracked_submit(
                            error_msg=(
                                "Google batch request failed after durable batch submission; "
                                "refusing internal resubmit"
                            ),
                            request_payload=request_payload,
                            custom_id=custom_id,
                            submitted=submitted,
                            exc=exc,
                        )
                    if (
                        transient_api_retries_left > 0
                        and self._is_transient_batch_api_error(exc)
                        and _untracked_batch_retry_allowed(
                            tracked_stage_submit=tracked_stage_submit
                        )
                    ):
                        LOGGER.warning(
                            "Google batch request transient API error; retrying schema=%s attempt=%d retries_left=%d exc_type=%s",
                            schema.__name__,
                            attempt,
                            transient_api_retries_left,
                            type(exc).__name__,
                        )
                        transient_api_retries_left -= 1
                        attempt += 1
                        self._online_token_usage_totals.transient_api_retries += 1
                        local_retry_stats = replace(
                            local_retry_stats,
                            transient_api_retries=local_retry_stats.transient_api_retries + 1,
                        )
                        retry_step = TRANSIENT_API_RETRY_LIMIT - transient_api_retries_left
                        await asyncio.sleep(TRANSIENT_API_RETRY_BASE_DELAY_SEC * retry_step)
                        continue
                    await self._trace_google_batch_single_call(
                        prompt_spec=prompt_spec,
                        system_prompt=system_prompt,
                        user_prompt=user_prompt,
                        schema=schema,
                        transport_requested=transport_requested,
                        provider_payload=request_payload,
                        response_payload=_trace_exception_response_payload(exc),
                        error=_trace_error_text(exc),
                        custom_id=custom_id,
                        batch_job_name=submitted.job_name if submitted is not None else "",
                        provider_outcome=LLMAttemptOutcome.PROVIDER_ERROR,
                    )
                    raise

                batch_result = results.get(custom_id)
                if batch_result is None:
                    if tracked_stage_submit:
                        await _raise_after_tracked_submit(
                            error_msg=(
                                "Google batch response missing result after durable batch submission; "
                                "refusing internal resubmit"
                            ),
                            request_payload=request_payload,
                            custom_id=custom_id,
                            submitted=submitted,
                        )
                    if missing_parsed_retries_left > 0 and _untracked_batch_retry_allowed(
                        tracked_stage_submit=tracked_stage_submit
                    ):
                        LOGGER.warning(
                            "Google batch response missing result; retrying schema=%s attempt=%d retries_left=%d",
                            schema.__name__,
                            attempt,
                            missing_parsed_retries_left,
                        )
                        missing_parsed_retries_left -= 1
                        attempt += 1
                        self._online_token_usage_totals.missing_parsed_retries += 1
                        local_retry_stats = replace(
                            local_retry_stats,
                            missing_parsed_retries=local_retry_stats.missing_parsed_retries + 1,
                        )
                        continue
                    error_msg = "Google batch response did not include the submitted request"
                    await self._trace_google_batch_single_call(
                        prompt_spec=prompt_spec,
                        system_prompt=system_prompt,
                        user_prompt=user_prompt,
                        schema=schema,
                        transport_requested=transport_requested,
                        provider_payload=request_payload,
                        error=error_msg,
                        custom_id=custom_id,
                        batch_job_name=submitted.job_name,
                        provider_outcome=LLMAttemptOutcome.SCHEMA_INVALID,
                    )
                    raise LLMBatchOutputUnparseableError(
                        error_msg,
                        vertex_job_name=submitted.job_name,
                    )

                last_raw_content = batch_result.raw_content
                if batch_result.provider_status:
                    error_msg = (
                        "Google batch item failed with provider status: "
                        f"{batch_result.provider_status}"
                    )
                    provider_error = LLMBatchProviderError(
                        error_msg,
                        vertex_job_name=submitted.job_name,
                        provider_status=batch_result.provider_status,
                    )
                    if tracked_stage_submit:
                        await _raise_after_tracked_submit(
                            error_msg=error_msg,
                            request_payload=request_payload,
                            custom_id=custom_id,
                            submitted=submitted,
                            batch_result=batch_result,
                            raise_exc=provider_error,
                        )
                    await self._trace_google_batch_single_call(
                        prompt_spec=prompt_spec,
                        system_prompt=system_prompt,
                        user_prompt=user_prompt,
                        schema=schema,
                        transport_requested=transport_requested,
                        provider_payload=batch_result.request_payload or request_payload,
                        response_payload=batch_result.response_payload,
                        error=error_msg,
                        custom_id=custom_id,
                        batch_job_name=submitted.job_name,
                        provider_outcome=LLMAttemptOutcome.PROVIDER_ERROR,
                    )
                    raise provider_error
                incomplete_batch_result = self._is_incomplete_batch_result(batch_result)
                parsed = (
                    None
                    if incomplete_batch_result
                    else self._coerce_batch_parsed_output(
                        raw_content=batch_result.raw_content,
                        schema=schema,
                    )
                )
                if parsed is not None:
                    self._response_counter += 1
                    synthetic_id = f"{GOOGLE_DUMMY_RESPONSE_ID_PREFIX}{self._response_counter}"
                    if token_limit_hit_count > 0:
                        LOGGER.error(
                            "LLM_TOKEN_LIMIT_RECOVERED schema=%s hits=%d max_tokens_start=%s max_tokens_last=%s max_tokens_final=%s",
                            schema.__name__,
                            token_limit_hit_count,
                            token_limit_start_tokens,
                            token_limit_last_tokens,
                            max_tokens,
                        )
                    LOGGER.debug(
                        "Google generate done schema=%s transport=%s synthetic_id=%s",
                        schema.__name__,
                        LLM_TRANSPORT_BATCH,
                        synthetic_id,
                    )
                    await self._trace_google_batch_single_call(
                        prompt_spec=prompt_spec,
                        system_prompt=system_prompt,
                        user_prompt=user_prompt,
                        schema=schema,
                        transport_requested=transport_requested,
                        provider_payload=batch_result.request_payload or request_payload,
                        response_payload=batch_result.response_payload,
                        output_text=batch_result.raw_content,
                        parsed=parsed,
                        custom_id=custom_id,
                        batch_job_name=submitted.job_name,
                        provider_outcome=LLMAttemptOutcome.COMPLETED,
                    )
                    return parsed, synthetic_id

                if incomplete_batch_result:
                    token_limit_hit_count += 1
                    if token_limit_start_tokens is None:
                        token_limit_start_tokens = max_tokens
                    token_limit_last_tokens = max_tokens
                    LOGGER.error(
                        "LLM_TOKEN_LIMIT_HIT schema=%s attempt=%d hit_count=%d max_tokens=%d",
                        schema.__name__,
                        attempt,
                        token_limit_hit_count,
                        max_tokens,
                    )
                    self._online_token_usage_totals.token_limit_retries += 1
                    local_retry_stats = replace(
                        local_retry_stats,
                        token_limit_retries=local_retry_stats.token_limit_retries + 1,
                    )
                    expanded_max_tokens = self._expand_max_output_tokens(max_tokens)
                    if (
                        not tracked_stage_submit
                        and max_tokens_retries_left > 0
                        and expanded_max_tokens > max_tokens
                        and _untracked_batch_retry_allowed(tracked_stage_submit=False)
                    ):
                        max_tokens = expanded_max_tokens
                        max_tokens_retries_left -= 1
                        attempt += 1
                        continue

                    token_limit_msg = (
                        "Google batch response hit max tokens after durable batch submission; "
                        "refusing internal resubmit"
                        if tracked_stage_submit
                        else "Google batch response hit max tokens and no further token-budget "
                        "retry is available"
                    )
                    token_limit_error = LLMTokenLimitError(
                        token_limit_msg,
                        vertex_job_name=submitted.job_name,
                        max_tokens=max_tokens,
                    )
                    if tracked_stage_submit:
                        await _raise_after_tracked_submit(
                            error_msg=token_limit_msg,
                            request_payload=request_payload,
                            custom_id=custom_id,
                            submitted=submitted,
                            batch_result=batch_result,
                            raise_exc=token_limit_error,
                        )
                    await self._trace_google_batch_single_call(
                        prompt_spec=prompt_spec,
                        system_prompt=system_prompt,
                        user_prompt=user_prompt,
                        schema=schema,
                        transport_requested=transport_requested,
                        provider_payload=batch_result.request_payload or request_payload,
                        response_payload=batch_result.response_payload,
                        output_text=batch_result.raw_content,
                        error=token_limit_msg,
                        custom_id=custom_id,
                        batch_job_name=submitted.job_name,
                        provider_outcome=LLMAttemptOutcome.INCOMPLETE,
                    )
                    raise token_limit_error

                if (
                    batch_result.raw_content
                    and retries_left > 0
                    and _untracked_batch_retry_allowed(tracked_stage_submit=tracked_stage_submit)
                ):
                    if tracked_stage_submit:
                        await _raise_after_tracked_submit(
                            error_msg=(
                                "Google batch structured parse failed after durable batch submission; "
                                "refusing internal resubmit"
                            ),
                            request_payload=request_payload,
                            custom_id=custom_id,
                            submitted=submitted,
                            batch_result=batch_result,
                        )
                    LOGGER.warning(
                        "Google batch structured parse transient JSON error; retrying schema=%s attempt=%d retries_left=%d",
                        schema.__name__,
                        attempt,
                        retries_left,
                    )
                    retries_left -= 1
                    attempt += 1
                    self._online_token_usage_totals.transient_json_retries += 1
                    local_retry_stats = replace(
                        local_retry_stats,
                        transient_json_retries=local_retry_stats.transient_json_retries + 1,
                    )
                    await asyncio.sleep(TRANSIENT_JSON_RETRY_BASE_DELAY_SEC * (attempt - 1))
                    continue

                if missing_parsed_retries_left > 0 and _untracked_batch_retry_allowed(
                    tracked_stage_submit=tracked_stage_submit
                ):
                    if tracked_stage_submit:
                        await _raise_after_tracked_submit(
                            error_msg=(
                                "Google batch response missing structured output after durable batch "
                                "submission; refusing internal resubmit"
                            ),
                            request_payload=request_payload,
                            custom_id=custom_id,
                            submitted=submitted,
                            batch_result=batch_result,
                        )
                    LOGGER.warning(
                        "Google batch parse missing structured output; retrying schema=%s attempt=%d retries_left=%d error=%s",
                        schema.__name__,
                        attempt,
                        missing_parsed_retries_left,
                        batch_result.error,
                    )
                    missing_parsed_retries_left -= 1
                    attempt += 1
                    self._online_token_usage_totals.missing_parsed_retries += 1
                    local_retry_stats = replace(
                        local_retry_stats,
                        missing_parsed_retries=local_retry_stats.missing_parsed_retries + 1,
                    )
                    continue
                break

            error_msg = "Google batch response did not contain parsed structured output"
            snippet = (last_raw_content or "").strip()
            if len(snippet) > 280:
                snippet = f"{snippet[:280]}..."
            LOGGER.error(
                "Google batch parse failed: missing structured output schema=%s output_text=%r",
                schema.__name__,
                snippet,
            )
            await self._trace_google_batch_single_call(
                prompt_spec=prompt_spec,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                schema=schema,
                transport_requested=transport_requested,
                provider_payload=batch_result.request_payload
                if batch_result is not None
                else request_payload,
                response_payload=batch_result.response_payload
                if batch_result is not None
                else None,
                output_text=last_raw_content,
                error=error_msg,
                custom_id=custom_id,
                batch_job_name=submitted.job_name if submitted is not None else "",
                provider_outcome=LLMAttemptOutcome.SCHEMA_INVALID,
            )
            raise LLMBatchOutputUnparseableError(
                error_msg,
                vertex_job_name=submitted.job_name if submitted is not None else "",
            )
        finally:
            _accumulate_retry_stats(local_retry_stats)

    async def _trace_google_online_call(
        self,
        *,
        prompt_spec: PromptSpec,
        system_prompt: str,
        user_prompt: str,
        schema: type,
        transport_requested: str = LLM_TRANSPORT_ONLINE,
        provider_payload: dict[str, Any] | None = None,
        response_payload: dict[str, Any] | None = None,
        output_text: str | None = None,
        parsed: object | None = None,
        usage: LLMTokenUsageTotals | None = None,
        error: str | None = None,
        provider_outcome: LLMAttemptOutcome | str = "",
    ) -> None:
        if self._trace_sink is None:
            return
        try:
            usage_dict = None
            if usage is not None:
                usage_dict = {
                    "input_tokens": usage.input_tokens,
                    "output_tokens": usage.output_tokens,
                    "total_tokens": usage.total_tokens,
                    "cached_input_tokens": usage.cached_input_tokens,
                    "reasoning_output_tokens": usage.reasoning_output_tokens,
                }
            parsed_dict = None
            if parsed is not None and hasattr(parsed, "model_dump"):
                parsed_dict = parsed.model_dump()
            await self._trace_sink.record_online_call(
                provider="google",
                model=self._model,
                schema_name=schema.__name__,
                transport_requested=transport_requested,
                transport_actual="online",
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                provider_payload=provider_payload,
                response_payload=response_payload,
                output_text=output_text,
                parsed_output=parsed_dict,
                usage=usage_dict,
                error=error,
                prompt_task_id=prompt_spec.task_id,
                prompt_version=prompt_spec.semantic_version,
                prompt_fingerprint=prompt_spec.fingerprint,
                prompt_content_hash=prompt_spec.content_hash,
                schema_hash=prompt_spec.schema_hash,
                provider_outcome=(
                    provider_outcome.value
                    if isinstance(provider_outcome, LLMAttemptOutcome)
                    else provider_outcome
                ),
            )
        except Exception:
            LOGGER.debug("Google online trace recording failed", exc_info=True)

    async def _trace_google_batch_single_call(
        self,
        *,
        prompt_spec: PromptSpec | None = None,
        system_prompt: str,
        user_prompt: str,
        schema: type,
        transport_requested: str = LLM_TRANSPORT_BATCH,
        provider_payload: dict[str, Any] | None = None,
        response_payload: dict[str, Any] | None = None,
        output_text: str | None = None,
        parsed: object | None = None,
        error: str | None = None,
        custom_id: str = "",
        batch_job_name: str = "",
        provider_outcome: LLMAttemptOutcome | str = "",
    ) -> None:
        if self._trace_sink is None:
            return
        try:
            parsed_dict = None
            if parsed is not None and hasattr(parsed, "model_dump"):
                parsed_dict = parsed.model_dump()
            await self._trace_sink.record_batch_single(
                provider="google",
                model=self._model,
                schema_name=schema.__name__,
                transport_requested=transport_requested,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                provider_payload=provider_payload,
                response_payload=response_payload,
                output_text=output_text,
                parsed_output=parsed_dict,
                error=error,
                custom_id=custom_id,
                batch_job_name=batch_job_name,
                prompt_task_id=prompt_spec.task_id if prompt_spec is not None else "",
                prompt_version=(prompt_spec.semantic_version if prompt_spec is not None else ""),
                prompt_fingerprint=prompt_spec.fingerprint if prompt_spec is not None else "",
                prompt_content_hash=prompt_spec.content_hash if prompt_spec is not None else "",
                schema_hash=prompt_spec.schema_hash if prompt_spec is not None else "",
                provider_outcome=(
                    provider_outcome.value
                    if isinstance(provider_outcome, LLMAttemptOutcome)
                    else provider_outcome
                ),
            )
        except Exception:
            LOGGER.debug("Google batch single trace recording failed", exc_info=True)

    def _get_shared_batch_collector(self) -> "BatchLLMCollector":
        if self._shared_batch_collector is None:
            _ = self.create_batch_collector()
            assert self._shared_batch_collector is not None
        return self._shared_batch_collector

    def _expand_max_output_tokens(self, current: int) -> int:
        return expand_output_token_budget(
            current,
            ceiling=self._max_output_tokens_retry_ceiling,
        )

    @staticmethod
    def _is_incomplete_due_to_finish_reason(response: object) -> bool:
        """Check if the Chat Completions response stopped due to token limit."""
        choices = _provider_field(response, "choices")
        if not isinstance(choices, list) or not choices:
            return False
        finish_reason = _provider_text(choices[0], "finish_reason").lower()
        if finish_reason in {"length", "max_tokens", "max_output_tokens"}:
            return True
        return "max" in finish_reason and "token" in finish_reason

    @classmethod
    def _chat_terminal_error(cls, response: object) -> LLMTerminalError | None:
        """Classify a non-success Chat Completions terminal before parsing."""
        choices = _provider_field(response, "choices", []) or []
        if not isinstance(choices, list) or not choices:
            return None
        choice = choices[0]
        message = _provider_field(choice, "message")
        refusal = _provider_text(message, "refusal")
        if refusal:
            return LLMTerminalError(
                f"Google refused the structured request: {refusal}",
                outcome=LLMAttemptOutcome.REFUSED,
                retryable=False,
            )
        if _provider_field(message, "tool_calls") or _provider_field(message, "function_call"):
            return LLMTerminalError(
                "Google returned an unexpected tool/function call",
                outcome=LLMAttemptOutcome.POLICY_VIOLATION,
                retryable=False,
            )

        finish_reason = _provider_text(choice, "finish_reason").lower()
        if finish_reason == "stop":
            return None
        if not finish_reason:
            return LLMTerminalError(
                "Google response is missing finish_reason",
                outcome=LLMAttemptOutcome.INCOMPLETE,
                retryable=False,
            )
        if finish_reason in {
            "content_filter",
            "prohibited_content",
            "recitation",
            "safety",
        }:
            return LLMTerminalError(
                f"Google refused the structured request: {finish_reason}",
                outcome=LLMAttemptOutcome.REFUSED,
                retryable=False,
            )
        if finish_reason in {"cancelled", "canceled"}:
            return LLMTerminalError(
                "Google response was cancelled",
                outcome=LLMAttemptOutcome.CANCELLED,
                retryable=False,
            )
        return LLMTerminalError(
            f"Google response ended before a completed structured output: {finish_reason}",
            outcome=LLMAttemptOutcome.INCOMPLETE,
            retryable=False,
        )

    @staticmethod
    def _extract_chat_content(response: object) -> str | None:
        """Extract text content from a Chat Completions response."""
        choices = _provider_field(response, "choices")
        if not isinstance(choices, list) or not choices:
            return None
        message = _provider_field(choices[0], "message")
        if message is None:
            return None
        content = _provider_field(message, "content")
        if isinstance(content, str) and content.strip():
            return content
        return None

    def _record_token_usage(self, usage: LLMTokenUsageTotals | None) -> None:
        if usage is None:
            return
        self._online_token_usage_totals.requests_with_usage += usage.requests_with_usage
        self._online_token_usage_totals.input_tokens += usage.input_tokens
        self._online_token_usage_totals.output_tokens += usage.output_tokens
        self._online_token_usage_totals.total_tokens += usage.total_tokens
        self._online_token_usage_totals.cached_input_tokens += usage.cached_input_tokens
        self._online_token_usage_totals.reasoning_output_tokens += usage.reasoning_output_tokens
        self._online_token_usage_totals.online_requests += 1

    @staticmethod
    def _extract_chat_completion_usage(response: object) -> LLMTokenUsageTotals | None:
        usage = getattr(response, "usage", None)
        if usage is None:
            return None
        input_tokens = int(getattr(usage, "prompt_tokens", 0) or 0)
        output_tokens = int(getattr(usage, "completion_tokens", 0) or 0)
        total_tokens = int(getattr(usage, "total_tokens", input_tokens + output_tokens) or 0)
        prompt_details = getattr(usage, "prompt_tokens_details", None)
        completion_details = getattr(usage, "completion_tokens_details", None)
        cached_input_tokens = int(getattr(prompt_details, "cached_tokens", 0) or 0)
        reasoning_output_tokens = int(getattr(completion_details, "reasoning_tokens", 0) or 0)
        return LLMTokenUsageTotals(
            requests_with_usage=1,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            total_tokens=total_tokens,
            cached_input_tokens=cached_input_tokens,
            reasoning_output_tokens=reasoning_output_tokens,
        )

    @classmethod
    def _coerce_parsed_output(cls, *, response: object, schema: type[T]) -> T | None:
        """Extract structured output from a beta.chat.completions.parse response."""
        choices = _provider_field(response, "choices")
        if not isinstance(choices, list) or not choices:
            return None
        message = _provider_field(choices[0], "message")
        if message is None:
            return None
        content = _provider_field(message, "content")
        if isinstance(content, str) and content.strip():
            candidate = OpenAILLMClient._strip_code_fence(content)
            try:
                return validate_json_strict(schema, candidate)
            except ValidationError as exc:
                LOGGER.debug(
                    "Google raw output failed strict validation schema=%s exc=%s",
                    schema.__name__,
                    type(exc).__name__,
                )
                return None

        # The OpenAI-compatible parser may expose a helper-parsed model or
        # mapping even when its source text is missing. Neither is independent
        # provider evidence, so publication fails closed without raw content.
        return None

    @classmethod
    def _coerce_batch_parsed_output(cls, *, raw_content: str | None, schema: type[T]) -> T | None:
        if not isinstance(raw_content, str) or not raw_content.strip():
            return None
        candidate = OpenAILLMClient._strip_code_fence(raw_content)
        try:
            return validate_json_strict(schema, candidate)
        except ValidationError as exc:
            LOGGER.debug(
                "Google batch fallback parse from content failed schema=%s exc=%s",
                schema.__name__,
                type(exc).__name__,
            )
            return None

    @staticmethod
    def _is_incomplete_batch_result(result: object) -> bool:
        finish_reasons = getattr(result, "finish_reasons", ())
        if not isinstance(finish_reasons, tuple):
            finish_reasons = ()
        for reason in finish_reasons:
            normalized = str(reason).strip().upper()
            if normalized in {"MAX_TOKENS", "FINISH_REASON_MAX_TOKENS", "LENGTH"}:
                return True
            if "MAX" in normalized and "TOKEN" in normalized:
                return True
        error = getattr(result, "error", None)
        if not isinstance(error, str):
            return False
        normalized_error = error.strip().upper()
        if normalized_error in {
            "MAX_TOKENS",
            "MAX_OUTPUT_TOKENS",
            "FINISH_REASON_MAX_TOKENS",
            "LENGTH",
        }:
            return True
        return "MAX" in normalized_error and "TOKEN" in normalized_error

    @staticmethod
    def _is_transient_batch_api_error(exc: Exception) -> bool:
        if OpenAILLMClient._is_transient_api_error(exc):
            return True
        name = type(exc).__name__.lower()
        message = str(exc).lower()
        if "timeout" in name or "connection" in name:
            return True
        if "timeout" in message or "tempor" in message or "connection" in message:
            return True
        if "429" in message or "rate limit" in message:
            return True
        return False

    async def check_batch_job_state(self, vertex_job_name: str) -> str | None:
        """Get the current Vertex batch job state without polling.

        Returns the state string (e.g. ``"JOB_STATE_RUNNING"``) or ``None``
        if the API is unreachable or the job is not found.
        """
        try:
            collector = self._get_shared_batch_collector()
            return await collector.get_job_state(vertex_job_name)
        except Exception:
            LOGGER.warning(
                "Failed to query Vertex job state for %s",
                vertex_job_name,
                exc_info=True,
            )
            return None

    async def cancel_batch_job(self, vertex_job_name: str) -> None:
        """Best-effort cancel a Vertex batch job."""
        try:
            collector = self._get_shared_batch_collector()
            await asyncio.to_thread(collector._genai_client.batches.cancel, name=vertex_job_name)
            LOGGER.info("Cancelled Vertex batch job %s", vertex_job_name)
        except Exception:
            LOGGER.warning(
                "Failed to cancel Vertex batch job %s",
                vertex_job_name,
                exc_info=True,
            )

    async def resume_batch_job(
        self,
        *,
        vertex_job_name: str,
        schema: type[T],
        custom_ids: list[str],
        max_tokens: int,
        system_prompt: str,
        user_prompt: str,
        prompt_spec: PromptSpec,
    ) -> tuple[T, str]:
        """Resume a previously submitted Vertex batch job and return parsed output.

        Used during stage-checkpoint recovery when a batch job was submitted
        before a crash.  Re-polls the job if still running, downloads results,
        and parses the structured output exactly like ``_generate_batch``.
        """
        from yki.llm.batch_collector import BatchJobTerminalError, BatchTerminalError

        prompt_spec.assert_call_contract(
            system_prompt=system_prompt,
            rendered_request=user_prompt,
            schema=schema,
        )
        if self._trace_sink is not None:
            self._trace_sink.clear_last_trace_id()
        collector = self._get_shared_batch_collector()
        try:
            results = await collector.resume_job(
                vertex_job_name,
                schema=schema,
                custom_ids=custom_ids,
                max_tokens=max_tokens,
                record_item_traces=False,
            )
        except BatchTerminalError as exc:
            provider_outcome = (
                LLMAttemptOutcome.CANCELLED
                if isinstance(exc, BatchJobTerminalError) and "CANCELLED" in exc.state.upper()
                else LLMAttemptOutcome.PROVIDER_ERROR
            )
            await self._trace_google_batch_single_call(
                prompt_spec=prompt_spec,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                schema=schema,
                transport_requested=LLM_TRANSPORT_BATCH,
                response_payload=_trace_exception_response_payload(exc),
                error=_trace_error_text(exc),
                custom_id=custom_ids[0] if custom_ids else "",
                batch_job_name=vertex_job_name,
                provider_outcome=provider_outcome,
            )
            raise

        last_batch_result = None
        token_limit_hit = False
        for cid in custom_ids:
            batch_result = results.get(cid)
            if batch_result is None:
                continue
            last_batch_result = batch_result
            incomplete_batch_result = self._is_incomplete_batch_result(batch_result)
            token_limit_hit = token_limit_hit or incomplete_batch_result
            try:
                prompt_spec.assert_call_contract(
                    system_prompt=batch_result.request_system_prompt,
                    rendered_request=batch_result.request_user_prompt,
                    schema=schema,
                )
                if batch_result.request_system_prompt.strip() != system_prompt.strip():
                    raise ValueError("recovered system prompt differs from the expected request")
                if batch_result.request_user_prompt != user_prompt:
                    raise ValueError("recovered user prompt differs from the expected request")
            except ValueError as exc:
                error_msg = (
                    f"Resumed batch job {vertex_job_name} request does not match the active "
                    f"PromptSpec {prompt_spec.task_id!r}"
                )
                await self._trace_google_batch_single_call(
                    prompt_spec=prompt_spec,
                    system_prompt=batch_result.request_system_prompt,
                    user_prompt=batch_result.request_user_prompt,
                    schema=schema,
                    transport_requested=LLM_TRANSPORT_BATCH,
                    provider_payload=batch_result.request_payload,
                    response_payload=batch_result.response_payload,
                    output_text=batch_result.raw_content,
                    error=error_msg,
                    custom_id=cid,
                    batch_job_name=vertex_job_name,
                    provider_outcome=LLMAttemptOutcome.POLICY_VIOLATION,
                )
                raise LLMBatchOutputUnparseableError(
                    error_msg,
                    vertex_job_name=vertex_job_name,
                ) from exc
            if batch_result.provider_status:
                error_msg = (
                    f"Resumed batch job {vertex_job_name} item {cid!r} failed with "
                    f"provider status: {batch_result.provider_status}"
                )
                await self._trace_google_batch_single_call(
                    prompt_spec=prompt_spec,
                    system_prompt=batch_result.request_system_prompt,
                    user_prompt=batch_result.request_user_prompt,
                    schema=schema,
                    transport_requested=LLM_TRANSPORT_BATCH,
                    provider_payload=batch_result.request_payload,
                    response_payload=batch_result.response_payload,
                    error=error_msg,
                    custom_id=cid,
                    batch_job_name=vertex_job_name,
                    provider_outcome=LLMAttemptOutcome.PROVIDER_ERROR,
                )
                raise LLMBatchProviderError(
                    error_msg,
                    vertex_job_name=vertex_job_name,
                    provider_status=batch_result.provider_status,
                )
            parsed = (
                None
                if incomplete_batch_result
                else self._coerce_batch_parsed_output(
                    raw_content=batch_result.raw_content,
                    schema=schema,
                )
            )
            if parsed is not None:
                self._response_counter += 1
                synthetic_id = f"{GOOGLE_DUMMY_RESPONSE_ID_PREFIX}{self._response_counter}"
                await self._trace_google_batch_single_call(
                    prompt_spec=prompt_spec,
                    system_prompt=batch_result.request_system_prompt,
                    user_prompt=batch_result.request_user_prompt,
                    schema=schema,
                    transport_requested=LLM_TRANSPORT_BATCH,
                    provider_payload=batch_result.request_payload,
                    response_payload=batch_result.response_payload,
                    output_text=batch_result.raw_content,
                    parsed=parsed,
                    custom_id=cid,
                    batch_job_name=vertex_job_name,
                    provider_outcome=LLMAttemptOutcome.COMPLETED,
                )
                return parsed, synthetic_id

        if token_limit_hit:
            error_msg = (
                f"Resumed batch job {vertex_job_name} hit MAX_TOKENS at "
                f"max_tokens={max_tokens}; output is truncated and unparseable"
            )
            LOGGER.error(
                "LLM_TOKEN_LIMIT_HIT schema=%s transport=batch-resume max_tokens=%d job=%s",
                schema.__name__,
                max_tokens,
                vertex_job_name,
            )
            # The resume path has no retry loop of its own; count the hit so the
            # persisted-retry backstop (LT29) fails live acceptance even when no
            # log marker was captured.
            self._online_token_usage_totals.token_limit_retries += 1
            _accumulate_retry_stats(LLMCallRetryStats(token_limit_retries=1))
        else:
            error_msg = f"Resumed batch job {vertex_job_name} did not contain parseable output"
        await self._trace_google_batch_single_call(
            prompt_spec=prompt_spec,
            system_prompt=(
                last_batch_result.request_system_prompt if last_batch_result is not None else ""
            ),
            user_prompt=(
                last_batch_result.request_user_prompt if last_batch_result is not None else ""
            ),
            schema=schema,
            transport_requested=LLM_TRANSPORT_BATCH,
            provider_payload=(
                last_batch_result.request_payload if last_batch_result is not None else None
            ),
            response_payload=(
                last_batch_result.response_payload if last_batch_result is not None else None
            ),
            output_text=(last_batch_result.raw_content if last_batch_result is not None else None),
            error=error_msg,
            custom_id=(
                last_batch_result.custom_id
                if last_batch_result is not None
                else (custom_ids[0] if custom_ids else "")
            ),
            batch_job_name=vertex_job_name,
            provider_outcome=(
                LLMAttemptOutcome.INCOMPLETE
                if token_limit_hit
                else LLMAttemptOutcome.SCHEMA_INVALID
            ),
        )
        if token_limit_hit:
            raise LLMTokenLimitError(
                error_msg,
                vertex_job_name=vertex_job_name,
                max_tokens=max_tokens,
            )
        raise LLMBatchOutputUnparseableError(error_msg, vertex_job_name=vertex_job_name)
