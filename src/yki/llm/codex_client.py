"""Codex SDK adapter for isolated, versioned structured LLM attempts."""

from __future__ import annotations

import asyncio
import json
import logging
import tempfile
import uuid
from collections.abc import Callable
from dataclasses import dataclass, replace
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, TypeVar

from openai.lib._pydantic import to_strict_json_schema
from openai_codex import ApprovalMode, AsyncCodex, CodexConfig, Sandbox
from openai_codex.errors import TransportClosedError, is_retryable_error
from openai_codex.types import ReasoningEffort
from pydantic import BaseModel, ValidationError

from yki.defaults import (
    CODEX_REASONING_EFFORTS,
    DEFAULT_CODEX_REASONING_EFFORT,
    DEFAULT_LLM_MAX_OUTPUT_TOKENS_RETRY_CEILING,
    DEFAULT_TEXT_MODEL,
)
from yki.llm.client import (
    LLM_TRANSPORT_ONLINE,
    LLM_TRANSPORT_PROVIDER_DEFAULT,
    LLMAttemptOutcome,
    LLMCallRetryStats,
    LLMProviderCapabilities,
    LLMTerminalError,
    LLMTokenUsageTotals,
    LLMTransport,
    OpenAILLMClient,
    _accumulate_retry_stats,
    normalize_reasoning_effort,
)
from yki.llm.json_validation import validate_json_strict
from yki.llm.prompt_spec import (
    CODEX_TASK_AUTHORITY_PREFIX,
    PromptSpec,
    build_turn_envelope,
)
from yki.llm.thread_scope import LLMThreadAttemptRecord, LLMThreadScope

if TYPE_CHECKING:
    from openai_codex.api import AsyncThread, TurnResult

    from yki.llm.trace_sink import LLMTraceSink

T = TypeVar("T", bound=BaseModel)
LOGGER = logging.getLogger(__name__)
CODEX_PROVIDER_LABEL = "codex"
CODEX_TRANSIENT_RETRY_LIMIT = 3
CODEX_TRANSIENT_RETRY_BASE_DELAY_SEC = 0.6
CODEX_JSON_RETRY_LIMIT = 2
CODEX_SERVICE_NAME = "yki-bot"
CODEX_THREAD_CONFIG: dict[str, str] = {"web_search": "disabled"}

# Kept as an inventory symbol. Actual task-specific instructions are rendered by
# PromptSpec.developer_instructions for each fresh thread.
CODEX_THREAD_DEVELOPER_INSTRUCTIONS = CODEX_TASK_AUTHORITY_PREFIX

_NON_TOOL_ITEM_TYPES = frozenset({"userMessage", "agentMessage", "reasoning"})
_TOOL_ITEM_TYPES = frozenset(
    {
        "commandExecution",
        "fileChange",
        "mcpToolCall",
        "dynamicToolCall",
        "collabAgentToolCall",
        "subAgentActivity",
        "webSearch",
        "imageView",
        "sleep",
        "imageGeneration",
    }
)


def _installed_version(distribution: str) -> str:
    try:
        return version(distribution)
    except PackageNotFoundError:
        return "unknown"


CODEX_SDK_VERSION = _installed_version("openai-codex")
CODEX_RUNTIME_VERSION = _installed_version("openai-codex-cli-bin")


class CodexThreadStore(Protocol):
    """Durable attempt-thread operations required by the Codex adapter."""

    async def create_llm_provider_thread_attempt(
        self,
        provider: str,
        *,
        provider_attempt_id: str,
        thread_scope: LLMThreadScope,
        task_id: str,
        task_role: str,
        prompt_fingerprint: str,
        model: str,
        thread_id: str,
    ) -> None: ...

    async def finalize_llm_provider_thread_attempt(
        self,
        provider: str,
        *,
        provider_attempt_id: str,
        lifecycle_state: str,
        outcome: str,
        cleanup_error: str = "",
    ) -> None: ...

    async def list_llm_provider_thread_attempts(
        self,
        provider: str,
        *,
        user_id: int | None = None,
    ) -> list[LLMThreadAttemptRecord]: ...

    async def mark_llm_provider_thread_attempt_archived(
        self,
        provider: str,
        *,
        provider_attempt_id: str,
    ) -> None: ...

    async def delete_archived_llm_provider_feedback_attempts(
        self,
        provider: str,
        *,
        user_id: int,
    ) -> int: ...


@dataclass(frozen=True, slots=True)
class CodexThreadCleanupResult:
    """Observable result of removing one learner's provider-thread mappings."""

    mapped_threads: int
    archived_threads: int
    archive_failures: tuple[str, ...]
    deleted_mappings: int

    @property
    def complete(self) -> bool:
        return not self.archive_failures and self.deleted_mappings == self.mapped_threads


@dataclass(slots=True)
class _AttemptState:
    provider_attempt_id: str
    ordinal: int
    thread: AsyncThread | None = None
    persisted: bool = False
    result: TurnResult | None = None
    output_text: str = ""
    item_types: tuple[str, ...] = ()
    tool_attestation: str = "not_observed"
    cleanup_error: str = ""

    @property
    def thread_id(self) -> str:
        return self.thread.id if self.thread is not None else ""


class CodexLLMClient:
    """Structured text client backed by one fresh Codex thread per attempt."""

    provider_label = CODEX_PROVIDER_LABEL

    def __init__(
        self,
        *,
        thread_store: CodexThreadStore,
        model: str = DEFAULT_TEXT_MODEL,
        max_output_tokens_retry_ceiling: int = DEFAULT_LLM_MAX_OUTPUT_TOKENS_RETRY_CEILING,
        trace_sink: LLMTraceSink | None = None,
        codex_home_dir: Path | None = None,
        codex_factory: Callable[[], AsyncCodex] | None = None,
    ) -> None:
        self._thread_store = thread_store
        self._model = model
        self._max_output_tokens_retry_ceiling = max(
            64,
            int(max_output_tokens_retry_ceiling),
        )
        self._trace_sink = trace_sink
        self._codex_home_dir = (
            Path(codex_home_dir).expanduser().resolve() if codex_home_dir is not None else None
        )
        self._codex_factory = codex_factory
        self._codex: AsyncCodex | None = None
        self._transport_lock = asyncio.Lock()
        self._close_lock = asyncio.Lock()
        self._active_operations = 0
        self._no_active_operations = asyncio.Event()
        self._no_active_operations.set()
        self._closed = False
        self._transport_closed = False
        self._token_usage_totals = LLMTokenUsageTotals()

    @property
    def capabilities(self) -> LLMProviderCapabilities:
        return LLMProviderCapabilities(
            native_developer_instructions=True,
            strict_structured_output=True,
            output_token_limit="advisory",
            explicit_response_chaining=False,
            implicit_thread_history=False,
            prompt_cache_key="ignored",
            typed_terminal_status=True,
            typed_refusal=False,
            # ``deny_all`` means "never escalate"; read-only built-in tools can
            # still execute.  Publication safety comes from the developer policy
            # plus fail-closed item attestation below, not from hard SDK removal.
            tool_disablement=False,
            turn_item_attestation=True,
            thread_archiving=True,
        )

    @property
    def max_output_tokens_retry_ceiling(self) -> int:
        """Expose the orchestration ceiling for Codex's advisory output budget."""
        return self._max_output_tokens_retry_ceiling

    def token_usage_totals(self) -> LLMTokenUsageTotals:
        return replace(self._token_usage_totals)

    async def close(self) -> None:
        """Drain active generations and close the local Codex app-server connection."""
        async with self._close_lock:
            if self._transport_closed:
                return
            self._closed = True
            await self._no_active_operations.wait()
            await self._reset_transport()
            self._transport_closed = True

    async def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        schema: type[T],
        *,
        max_tokens: int,
        effort: str = DEFAULT_CODEX_REASONING_EFFORT,
        previous_response_id: str | None = None,
        prompt_cache_key: str | None = None,
        transport: LLMTransport = LLM_TRANSPORT_PROVIDER_DEFAULT,
        thread_scope: LLMThreadScope | None = None,
        prompt_spec: PromptSpec | None = None,
    ) -> tuple[T, str]:
        """Run one isolated schema-constrained task with fresh-thread retries."""
        if thread_scope is None:
            raise ValueError("Codex generation requires an explicit thread_scope")
        if prompt_spec is None:
            raise ValueError("Codex generation requires an explicit PromptSpec")
        if self._closed:
            raise RuntimeError("Codex client is closed")
        if max_tokens < 1:
            raise ValueError("max_tokens must be positive")
        prompt_spec.assert_call_contract(
            system_prompt=system_prompt,
            rendered_request=user_prompt,
            schema=schema,
        )
        effort = normalize_reasoning_effort(
            effort,
            provider="Codex",
            allowed=CODEX_REASONING_EFFORTS,
        )
        if self._trace_sink is not None:
            self._trace_sink.clear_last_trace_id()
        requested_transport, _resolved_transport = OpenAILLMClient._split_transport_request(
            transport
        )
        output_schema = to_strict_json_schema(schema)
        turn_input = build_turn_envelope(
            prompt_spec,
            rendered_request=user_prompt,
            max_tokens=max_tokens,
        )
        local_retry_stats = LLMCallRetryStats()
        transient_retries_left = CODEX_TRANSIENT_RETRY_LIMIT
        schema_retries_left = CODEX_JSON_RETRY_LIMIT
        ordinal = 1
        self._begin_operation()

        try:
            while True:
                attempt = _AttemptState(provider_attempt_id=uuid.uuid4().hex, ordinal=ordinal)
                parsed: T | None = None
                terminal_error: LLMTerminalError | None = None
                retry_kind = ""
                attempt_codex: AsyncCodex | None = None
                try:
                    attempt_codex = self._codex_client()
                    attempt.thread = await self._start_thread(attempt_codex, prompt_spec)
                    await self._thread_store.create_llm_provider_thread_attempt(
                        CODEX_PROVIDER_LABEL,
                        provider_attempt_id=attempt.provider_attempt_id,
                        thread_scope=thread_scope,
                        task_id=prompt_spec.task_id,
                        task_role=prompt_spec.role,
                        prompt_fingerprint=prompt_spec.fingerprint,
                        model=self._model,
                        thread_id=attempt.thread_id,
                    )
                    attempt.persisted = True
                    attempt.result = await attempt.thread.run(
                        turn_input,
                        approval_mode=ApprovalMode.deny_all,
                        effort=ReasoningEffort(effort),
                        model=self._model,
                        output_schema=output_schema,
                        sandbox=Sandbox.read_only,
                    )
                    self._record_token_usage(attempt.result)
                    attempt.output_text = attempt.result.final_response or ""
                    self._assert_completed_result(attempt)
                    attempt.item_types, attempt.tool_attestation = self._attest_no_tools(
                        attempt.result
                    )
                    if attempt.tool_attestation != "passed":
                        raise LLMTerminalError(
                            "Codex turn contained a tool or unattestable item",
                            outcome=LLMAttemptOutcome.POLICY_VIOLATION,
                            retryable=False,
                            provider_attempt_id=attempt.provider_attempt_id,
                            thread_id=attempt.thread_id,
                        )
                    try:
                        parsed = validate_json_strict(schema, attempt.output_text)
                    except ValidationError as exc:
                        raise LLMTerminalError(
                            f"Codex response did not match {schema.__name__}",
                            outcome=LLMAttemptOutcome.SCHEMA_INVALID,
                            retryable=schema_retries_left > 0,
                            provider_attempt_id=attempt.provider_attempt_id,
                            thread_id=attempt.thread_id,
                        ) from exc
                except asyncio.CancelledError:
                    terminal_error = LLMTerminalError(
                        "Codex attempt was cancelled",
                        outcome=LLMAttemptOutcome.CANCELLED,
                        retryable=False,
                        provider_attempt_id=attempt.provider_attempt_id,
                        thread_id=attempt.thread_id,
                    )
                except asyncio.TimeoutError as exc:
                    terminal_error = LLMTerminalError(
                        "Codex attempt timed out",
                        outcome=LLMAttemptOutcome.TIMED_OUT,
                        retryable=False,
                        provider_attempt_id=attempt.provider_attempt_id,
                        thread_id=attempt.thread_id,
                    )
                    terminal_error.__cause__ = exc
                except LLMTerminalError as exc:
                    terminal_error = exc
                except Exception as exc:
                    retryable = transient_retries_left > 0 and self._is_transient_error(exc)
                    terminal_error = LLMTerminalError(
                        self._error_text(exc),
                        outcome=LLMAttemptOutcome.PROVIDER_ERROR,
                        retryable=retryable,
                        provider_attempt_id=attempt.provider_attempt_id,
                        thread_id=attempt.thread_id,
                    )
                    terminal_error.__cause__ = exc

                outcome = (
                    LLMAttemptOutcome.COMPLETED
                    if terminal_error is None
                    else terminal_error.outcome
                )
                if terminal_error is not None and terminal_error.retryable:
                    retry_kind = "fresh_thread"
                attempt.cleanup_error = await self._archive_attempt_thread(
                    attempt_codex,
                    attempt.thread_id,
                )
                if attempt.cleanup_error:
                    # A retry would create another persistent thread while the
                    # previous one is still leaked. Preserve an existing turn
                    # as the cause, but classify the whole attempt as a terminal
                    # provider failure and never publish without archival.
                    retry_kind = ""
                    cleanup_terminal_error = LLMTerminalError(
                        f"Could not archive Codex attempt: {attempt.cleanup_error}",
                        outcome=LLMAttemptOutcome.PROVIDER_ERROR,
                        retryable=False,
                        provider_attempt_id=attempt.provider_attempt_id,
                        thread_id=attempt.thread_id,
                    )
                    cleanup_terminal_error.__cause__ = terminal_error
                    terminal_error = cleanup_terminal_error
                    outcome = terminal_error.outcome
                if attempt.persisted:
                    try:
                        await self._thread_store.finalize_llm_provider_thread_attempt(
                            CODEX_PROVIDER_LABEL,
                            provider_attempt_id=attempt.provider_attempt_id,
                            lifecycle_state=(
                                "completed" if outcome is LLMAttemptOutcome.COMPLETED else "failed"
                            ),
                            outcome=outcome.value,
                            cleanup_error=attempt.cleanup_error,
                        )
                    except Exception as exc:
                        terminal_error = LLMTerminalError(
                            f"Could not finalize Codex attempt audit: {self._error_text(exc)}",
                            outcome=LLMAttemptOutcome.PROVIDER_ERROR,
                            retryable=False,
                            provider_attempt_id=attempt.provider_attempt_id,
                            thread_id=attempt.thread_id,
                        )
                        terminal_error.__cause__ = exc
                        outcome = terminal_error.outcome
                        retry_kind = ""

                await self._trace_attempt(
                    prompt_spec=prompt_spec,
                    turn_input=turn_input,
                    schema=schema,
                    requested_transport=requested_transport,
                    thread_scope=thread_scope,
                    effort=effort,
                    max_tokens=max_tokens,
                    previous_response_id=previous_response_id,
                    prompt_cache_key=prompt_cache_key,
                    attempt=attempt,
                    outcome=outcome,
                    retry_decision=retry_kind or "terminal",
                    parsed=parsed if outcome is LLMAttemptOutcome.COMPLETED else None,
                    error=str(terminal_error) if terminal_error is not None else None,
                )

                if terminal_error is None:
                    assert parsed is not None
                    assert attempt.result is not None
                    return parsed, attempt.result.id

                if retry_kind:
                    if outcome is LLMAttemptOutcome.SCHEMA_INVALID:
                        schema_retries_left -= 1
                        self._token_usage_totals.transient_json_retries += 1
                        local_retry_stats = replace(
                            local_retry_stats,
                            transient_json_retries=local_retry_stats.transient_json_retries + 1,
                        )
                        LOGGER.warning(
                            "Codex structured output invalid; retrying in a fresh thread "
                            "task=%s attempt=%d retries_left=%d",
                            prompt_spec.task_id,
                            ordinal,
                            schema_retries_left,
                        )
                    else:
                        transient_retries_left -= 1
                        self._token_usage_totals.transient_api_retries += 1
                        local_retry_stats = replace(
                            local_retry_stats,
                            transient_api_retries=local_retry_stats.transient_api_retries + 1,
                        )
                        if isinstance(terminal_error.__cause__, TransportClosedError):
                            await self._reset_transport(expected_codex=attempt_codex)
                        retry_step = CODEX_TRANSIENT_RETRY_LIMIT - transient_retries_left
                        LOGGER.warning(
                            "Codex provider failure; retrying in a fresh thread task=%s "
                            "attempt=%d retries_left=%d",
                            prompt_spec.task_id,
                            ordinal,
                            transient_retries_left,
                        )
                        await asyncio.sleep(CODEX_TRANSIENT_RETRY_BASE_DELAY_SEC * retry_step)
                    ordinal += 1
                    continue

                if outcome is LLMAttemptOutcome.CANCELLED:
                    raise asyncio.CancelledError from terminal_error.__cause__
                raise terminal_error from terminal_error.__cause__
        finally:
            _accumulate_retry_stats(local_retry_stats)
            self._end_operation()

    async def clear_user_thread_state(self, user_id: int) -> CodexThreadCleanupResult:
        """Remove archived feedback attempts and retain failed cleanup for retry."""
        if user_id <= 0:
            raise ValueError("user_id must be positive")
        self._begin_operation()
        try:
            records = await self._thread_store.list_llm_provider_thread_attempts(
                CODEX_PROVIDER_LABEL,
                user_id=user_id,
            )
            failures: list[str] = []
            archived_thread_ids = {
                record.thread_id for record in records if record.archived_at is not None
            }
            pending_thread_ids = {
                record.thread_id for record in records if record.archived_at is None
            }
            if pending_thread_ids:
                pending_records = sorted(
                    (record for record in records if record.thread_id in pending_thread_ids),
                    key=lambda record: record.provider_attempt_id,
                )
                for record in pending_records:
                    codex = self._codex_client()
                    error = await self._archive_attempt_thread(codex, record.thread_id)
                    if error:
                        failures.append(f"{record.thread_id}: {error}")
                    else:
                        try:
                            await self._thread_store.mark_llm_provider_thread_attempt_archived(
                                CODEX_PROVIDER_LABEL,
                                provider_attempt_id=record.provider_attempt_id,
                            )
                        except Exception as exc:
                            failures.append(
                                f"{record.thread_id}: could not persist archive evidence: "
                                f"{self._error_text(exc)}"
                            )
                        else:
                            archived_thread_ids.add(record.thread_id)
            deleted = await self._thread_store.delete_archived_llm_provider_feedback_attempts(
                CODEX_PROVIDER_LABEL,
                user_id=user_id,
            )
            return CodexThreadCleanupResult(
                mapped_threads=len(records),
                archived_threads=len(archived_thread_ids),
                archive_failures=tuple(failures),
                deleted_mappings=deleted,
            )
        finally:
            self._end_operation()

    def _begin_operation(self) -> None:
        if self._closed:
            raise RuntimeError("Codex client is closed")
        self._active_operations += 1
        self._no_active_operations.clear()

    def _end_operation(self) -> None:
        self._active_operations -= 1
        if self._active_operations == 0:
            self._no_active_operations.set()

    def _codex_client(self) -> AsyncCodex:
        if self._codex is None:
            if self._codex_factory is not None:
                self._codex = self._codex_factory()
            elif self._codex_home_dir is not None:
                self._codex = AsyncCodex(
                    CodexConfig(env={"CODEX_HOME": str(self._codex_home_dir)})
                )
            else:
                self._codex = AsyncCodex()
        return self._codex

    async def _start_thread(self, codex: AsyncCodex, prompt_spec: PromptSpec) -> AsyncThread:
        return await codex.thread_start(
            approval_mode=ApprovalMode.deny_all,
            config=dict(CODEX_THREAD_CONFIG),
            cwd=tempfile.gettempdir(),
            developer_instructions=prompt_spec.developer_instructions,
            ephemeral=False,
            model=self._model,
            sandbox=Sandbox.read_only,
            service_name=CODEX_SERVICE_NAME,
        )

    async def _archive_attempt_thread(
        self,
        codex: AsyncCodex | None,
        thread_id: str,
    ) -> str:
        if codex is None or not thread_id:
            # No provider resource exists, so there is nothing to clean up. The
            # trace records this separately as ``not_created``.
            return ""
        try:
            await codex.thread_archive(thread_id)
        except Exception as exc:
            if isinstance(exc, TransportClosedError):
                await self._reset_transport(expected_codex=codex)
            message = self._error_text(exc)
            LOGGER.warning("Failed to archive Codex attempt thread_id=%s: %s", thread_id, message)
            return message
        return ""

    async def _reset_transport(self, *, expected_codex: AsyncCodex | None = None) -> None:
        async with self._transport_lock:
            codex = self._codex
            if expected_codex is not None and codex is not expected_codex:
                return
            self._codex = None
            if codex is None:
                return
            try:
                await codex.close()
            except Exception:
                LOGGER.debug("Failed to close Codex SDK transport", exc_info=True)

    @staticmethod
    def _assert_completed_result(attempt: _AttemptState) -> None:
        result = attempt.result
        assert result is not None
        refusal = getattr(result, "refusal", None)
        if refusal:
            raise LLMTerminalError(
                "Codex refused the structured task",
                outcome=LLMAttemptOutcome.REFUSED,
                retryable=False,
                provider_attempt_id=attempt.provider_attempt_id,
                thread_id=attempt.thread_id,
            )
        status = getattr(result.status, "value", str(result.status))
        if status != "completed":
            outcome = (
                LLMAttemptOutcome.INCOMPLETE
                if status in {"interrupted", "inProgress"}
                else LLMAttemptOutcome.PROVIDER_ERROR
            )
            raise LLMTerminalError(
                f"Codex turn ended with status {status!r}",
                outcome=outcome,
                retryable=False,
                provider_attempt_id=attempt.provider_attempt_id,
                thread_id=attempt.thread_id,
            )
        if result.error is not None:
            message = getattr(result.error, "message", "") or "Codex turn returned an error"
            raise LLMTerminalError(
                message,
                outcome=LLMAttemptOutcome.PROVIDER_ERROR,
                retryable=False,
                provider_attempt_id=attempt.provider_attempt_id,
                thread_id=attempt.thread_id,
            )
        if result.final_response is None:
            raise LLMTerminalError(
                "Codex completed without a final structured response",
                outcome=LLMAttemptOutcome.INCOMPLETE,
                retryable=False,
                provider_attempt_id=attempt.provider_attempt_id,
                thread_id=attempt.thread_id,
            )

    @staticmethod
    def _attest_no_tools(result: TurnResult) -> tuple[tuple[str, ...], str]:
        item_types: list[str] = []
        for wrapped in result.items:
            item = wrapped.root if hasattr(wrapped, "root") else wrapped
            item_type = getattr(item, "type", None)
            if not isinstance(item_type, str) or not item_type:
                item_types.append("<unknown>")
                return tuple(item_types), "failed_unknown_item"
            item_types.append(item_type)
            if item_type in _TOOL_ITEM_TYPES:
                return tuple(item_types), "failed_tool_item"
            if item_type not in _NON_TOOL_ITEM_TYPES:
                return tuple(item_types), "failed_unattestable_item"
        if not item_types:
            return (), "failed_no_items"
        return tuple(item_types), "passed"

    @staticmethod
    def _is_transient_error(exc: BaseException) -> bool:
        return isinstance(exc, TransportClosedError) or is_retryable_error(exc)

    @staticmethod
    def _error_text(exc: BaseException) -> str:
        message = str(exc).strip()
        return f"{type(exc).__name__}: {message}" if message else type(exc).__name__

    def _record_token_usage(self, result: TurnResult) -> None:
        if result.usage is None:
            self._token_usage_totals.online_requests += 1
            return
        usage = result.usage.last
        self._token_usage_totals.requests_with_usage += 1
        self._token_usage_totals.input_tokens += int(usage.input_tokens)
        self._token_usage_totals.output_tokens += int(usage.output_tokens)
        self._token_usage_totals.total_tokens += int(usage.total_tokens)
        self._token_usage_totals.cached_input_tokens += int(usage.cached_input_tokens)
        self._token_usage_totals.reasoning_output_tokens += int(usage.reasoning_output_tokens)
        self._token_usage_totals.online_requests += 1

    @staticmethod
    def _usage_dict(result: TurnResult | None) -> dict[str, int] | None:
        if result is None or result.usage is None:
            return None
        usage = result.usage.last
        return {
            "input_tokens": int(usage.input_tokens),
            "output_tokens": int(usage.output_tokens),
            "total_tokens": int(usage.total_tokens),
            "cached_input_tokens": int(usage.cached_input_tokens),
            "reasoning_output_tokens": int(usage.reasoning_output_tokens),
        }

    async def _trace_attempt(
        self,
        *,
        prompt_spec: PromptSpec,
        turn_input: str,
        schema: type[BaseModel],
        requested_transport: str,
        thread_scope: LLMThreadScope,
        effort: str,
        max_tokens: int,
        previous_response_id: str | None,
        prompt_cache_key: str | None,
        attempt: _AttemptState,
        outcome: LLMAttemptOutcome,
        retry_decision: str,
        parsed: BaseModel | None = None,
        error: str | None = None,
    ) -> None:
        if self._trace_sink is None:
            return
        response_payload: dict[str, Any] = {
            "turn_id": "",
            "status": "not_started",
            "error": None,
            "usage": None,
            "item_types": list(attempt.item_types),
            "tool_attestation": attempt.tool_attestation,
            "outcome": outcome.value,
            "retry_decision": retry_decision,
            "cleanup_error": attempt.cleanup_error,
        }
        if attempt.result is not None:
            response_payload.update(
                {
                    "turn_id": attempt.result.id,
                    "status": getattr(
                        attempt.result.status,
                        "value",
                        str(attempt.result.status),
                    ),
                    "error": (
                        attempt.result.error.model_dump(mode="json")
                        if attempt.result.error is not None
                        else None
                    ),
                    "usage": self._usage_dict(attempt.result),
                }
            )
        provider_payload: dict[str, Any] = {
            "model": self._model,
            "effort": effort,
            "max_tokens_budget": max_tokens,
            "output_schema": to_strict_json_schema(schema),
            "previous_response_id": previous_response_id,
            "previous_response_id_behavior": "ignored",
            "prompt_cache_key": prompt_cache_key,
            "prompt_cache_key_behavior": "ignored",
            "thread_scope": thread_scope.as_dict(),
            "thread_id": attempt.thread_id,
            "provider_attempt_id": attempt.provider_attempt_id,
            "provider_attempt_no": attempt.ordinal,
            "prompt_spec": prompt_spec.as_dict(),
            "thread_config": dict(CODEX_THREAD_CONFIG),
            "sdk_version": CODEX_SDK_VERSION,
            "runtime_version": CODEX_RUNTIME_VERSION,
        }
        safe_provider_payload = json.loads(json.dumps(provider_payload, default=str))
        await self._trace_sink.record_online_call(
            provider=CODEX_PROVIDER_LABEL,
            model=self._model,
            schema_name=schema.__name__,
            transport_requested=requested_transport,
            transport_actual=LLM_TRANSPORT_ONLINE,
            system_prompt=prompt_spec.developer_instructions,
            user_prompt=turn_input,
            provider_payload=safe_provider_payload,
            response_payload=response_payload,
            output_text=attempt.output_text or None,
            parsed_output=parsed.model_dump(mode="json") if parsed is not None else None,
            usage=self._usage_dict(attempt.result),
            error=error,
            prompt_task_id=prompt_spec.task_id,
            prompt_version=prompt_spec.semantic_version,
            prompt_fingerprint=prompt_spec.fingerprint,
            prompt_content_hash=prompt_spec.content_hash,
            schema_hash=prompt_spec.schema_hash,
            provider_attempt_id=attempt.provider_attempt_id,
            provider_attempt_no=attempt.ordinal,
            provider_outcome=outcome.value,
            thread_id=attempt.thread_id,
            thread_role=prompt_spec.role,
            tool_attestation=attempt.tool_attestation,
            sdk_version=CODEX_SDK_VERSION,
            runtime_version=CODEX_RUNTIME_VERSION,
            cleanup_status=(
                "not_created"
                if not attempt.thread_id
                else "failed"
                if attempt.cleanup_error
                else "archived"
            ),
        )
