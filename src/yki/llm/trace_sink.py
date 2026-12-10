"""Best-effort LLM trace sink for capturing raw request/response data.

The sink wraps :class:`LLMTraceRepo` and guarantees that trace write
failures never propagate to the generation flow.
"""

from __future__ import annotations

import contextvars
import hashlib
import logging
from contextlib import contextmanager
from typing import Any, Iterator

from yki.db.llm_trace_repo import LLMTraceRepo

LOGGER = logging.getLogger(__name__)

# call_kind constants
CALL_KIND_ONLINE = "online_call"
CALL_KIND_BATCH_SINGLE = "batch_single"
CALL_KIND_BATCH_ITEM = "batch_item"
CALL_KIND_BATCH_JOB = "batch_job"

# ContextVar for propagating the last recorded trace_id to callers
# (e.g. prefetch checkpoint layer) without changing the LLMClient Protocol.
_LAST_TRACE_ID: contextvars.ContextVar[str] = contextvars.ContextVar("_LAST_TRACE_ID", default="")
_TRACE_CONTEXT: contextvars.ContextVar[dict[str, Any]] = contextvars.ContextVar(
    "_TRACE_CONTEXT",
    default={},
)


@contextmanager
def bind_trace_context(**kwargs: Any) -> Iterator[None]:
    """Temporarily bind logical trace metadata for nested LLM calls."""
    current = dict(_TRACE_CONTEXT.get({}))
    for key, value in kwargs.items():
        if value is None:
            continue
        if isinstance(value, str) and not value.strip():
            continue
        current[key] = value
    token = _TRACE_CONTEXT.set(current)
    try:
        yield
    finally:
        _TRACE_CONTEXT.reset(token)


class LLMTraceSink:
    """Best-effort trace capture sink.

    All public methods swallow exceptions and log warnings so that
    the LLM generation flow is never interrupted by trace storage failures.
    """

    def __init__(self, repo: LLMTraceRepo) -> None:
        self._repo = repo

    @property
    def repo(self) -> LLMTraceRepo:
        return self._repo

    @staticmethod
    def clear_last_trace_id() -> None:
        """Clear the context-local trace id before a new logical interaction starts."""
        _LAST_TRACE_ID.set("")

    async def record_online_call(
        self,
        *,
        provider: str,
        model: str,
        schema_name: str,
        transport_requested: str,
        transport_actual: str,
        system_prompt: str,
        user_prompt: str,
        provider_payload: dict[str, Any] | None = None,
        response_payload: dict[str, Any] | None = None,
        output_text: str | None = None,
        parsed_output: dict[str, Any] | None = None,
        usage: dict[str, Any] | None = None,
        error: str | None = None,
        workflow: str = "unknown",
        run_kind: str = "",
        run_id: int | None = None,
        stage_key: str = "",
        attempt_no: int | None = None,
        custom_id: str = "",
        batch_job_name: str = "",
        prompt_task_id: str = "",
        prompt_version: str = "",
        prompt_fingerprint: str = "",
        prompt_content_hash: str = "",
        schema_hash: str = "",
        provider_attempt_id: str = "",
        provider_attempt_no: int | None = None,
        provider_outcome: str = "",
        thread_id: str = "",
        thread_role: str = "",
        tool_attestation: str = "",
        sdk_version: str = "",
        runtime_version: str = "",
        cleanup_status: str = "",
    ) -> str | None:
        """Record a single online LLM call. Returns trace_id or None on failure."""
        metadata = _resolve_trace_metadata(
            workflow=workflow,
            run_kind=run_kind,
            run_id=run_id,
            stage_key=stage_key,
            attempt_no=attempt_no,
            custom_id=custom_id,
            batch_job_name=batch_job_name,
        )
        trace_payload = _build_trace_payload(
            workflow=metadata["workflow"],
            call_kind=CALL_KIND_ONLINE,
            provider=provider,
            model=model,
            transport_requested=transport_requested,
            transport_actual=transport_actual,
            schema_name=schema_name,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            provider_payload=provider_payload,
            response_payload=response_payload,
            output_text=output_text,
            parsed_output=parsed_output,
            usage=usage,
            error=error,
            run_kind=metadata["run_kind"],
            run_id=metadata["run_id"],
            stage_key=metadata["stage_key"],
            attempt_no=metadata["attempt_no"],
            context_extra={
                "custom_id": metadata["custom_id"],
                "batch_job_name": metadata["batch_job_name"],
            },
            prompt_identity={
                "task_id": prompt_task_id,
                "version": prompt_version,
                "fingerprint": prompt_fingerprint,
                "content_hash": prompt_content_hash,
                "schema_hash": schema_hash,
            }
            if prompt_fingerprint
            else None,
            attempt_evidence={
                "provider_attempt_id": provider_attempt_id,
                "provider_attempt_no": provider_attempt_no,
                "provider_outcome": provider_outcome,
                "thread_id": thread_id,
                "thread_role": thread_role,
                "tool_attestation": tool_attestation,
                "sdk_version": sdk_version,
                "runtime_version": runtime_version,
                "cleanup_status": cleanup_status,
            }
            if provider_attempt_id
            else None,
        )
        try:
            tid = await self._repo.record_trace(
                trace_payload=trace_payload,
                workflow=metadata["workflow"],
                call_kind=CALL_KIND_ONLINE,
                provider=provider,
                model=model,
                transport_requested=transport_requested,
                transport_actual=transport_actual,
                schema_name=schema_name,
                prompt_task_id=prompt_task_id,
                prompt_version=prompt_version,
                prompt_fingerprint=prompt_fingerprint,
                prompt_content_hash=prompt_content_hash,
                schema_hash=schema_hash,
                provider_attempt_id=provider_attempt_id,
                provider_attempt_no=provider_attempt_no,
                provider_outcome=provider_outcome,
                thread_id=thread_id,
                thread_role=thread_role,
                tool_attestation=tool_attestation,
                sdk_version=sdk_version,
                runtime_version=runtime_version,
                cleanup_status=cleanup_status,
                run_kind=metadata["run_kind"],
                run_id=metadata["run_id"],
                stage_key=metadata["stage_key"],
                attempt_no=metadata["attempt_no"],
                custom_id=metadata["custom_id"],
                batch_job_name=metadata["batch_job_name"],
                error_text=error or "",
            )
            if tid:
                _LAST_TRACE_ID.set(tid)
            else:
                _LAST_TRACE_ID.set("")
            return tid
        except Exception:
            _LAST_TRACE_ID.set("")
            LOGGER.warning("Failed to record online trace", exc_info=True)
            return None

    async def record_batch_item(
        self,
        *,
        provider: str,
        model: str,
        schema_name: str,
        custom_id: str,
        batch_job_name: str = "",
        trace_group_id: str = "",
        system_prompt: str,
        user_prompt: str,
        provider_payload: dict[str, Any] | None = None,
        response_payload: dict[str, Any] | None = None,
        output_text: str | None = None,
        parsed_output: dict[str, Any] | None = None,
        usage: dict[str, Any] | None = None,
        error: str | None = None,
        workflow: str = "unknown",
        run_kind: str = "",
        run_id: int | None = None,
        stage_key: str = "",
        attempt_no: int | None = None,
    ) -> str | None:
        """Record a single batch item result. Returns trace_id or None on failure."""
        metadata = _resolve_trace_metadata(
            workflow=workflow,
            run_kind=run_kind,
            run_id=run_id,
            stage_key=stage_key,
            attempt_no=attempt_no,
            custom_id=custom_id,
            batch_job_name=batch_job_name,
        )
        trace_payload = _build_trace_payload(
            workflow=metadata["workflow"],
            call_kind=CALL_KIND_BATCH_ITEM,
            provider=provider,
            model=model,
            transport_requested="batch",
            transport_actual="batch",
            schema_name=schema_name,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            provider_payload=provider_payload,
            response_payload=response_payload,
            output_text=output_text,
            parsed_output=parsed_output,
            usage=usage,
            error=error,
            run_kind=metadata["run_kind"],
            run_id=metadata["run_id"],
            stage_key=metadata["stage_key"],
            attempt_no=metadata["attempt_no"],
            context_extra={
                "custom_id": metadata["custom_id"],
                "batch_job_name": metadata["batch_job_name"],
            },
        )
        try:
            stable_trace_id = (
                _stable_trace_id(
                    CALL_KIND_BATCH_ITEM,
                    provider,
                    batch_job_name,
                    custom_id,
                )
                if batch_job_name
                else None
            )
            tid = await self._repo.record_trace(
                trace_payload=trace_payload,
                trace_id=stable_trace_id,
                workflow=metadata["workflow"],
                call_kind=CALL_KIND_BATCH_ITEM,
                provider=provider,
                model=model,
                transport_requested="batch",
                transport_actual="batch",
                schema_name=schema_name,
                run_kind=metadata["run_kind"],
                run_id=metadata["run_id"],
                stage_key=metadata["stage_key"],
                attempt_no=metadata["attempt_no"],
                custom_id=metadata["custom_id"],
                batch_job_name=metadata["batch_job_name"],
                trace_group_id=trace_group_id,
                error_text=error or "",
            )
            if tid:
                _LAST_TRACE_ID.set(tid)
            else:
                _LAST_TRACE_ID.set("")
            return tid
        except Exception:
            _LAST_TRACE_ID.set("")
            LOGGER.warning(
                "Failed to record batch item trace custom_id=%s", custom_id, exc_info=True
            )
            return None

    async def record_batch_job(
        self,
        *,
        provider: str,
        model: str,
        schema_name: str,
        provider_payload: dict[str, Any] | None = None,
        response_payload: dict[str, Any] | None = None,
        error: str | None = None,
        workflow: str = "unknown",
        run_kind: str = "",
        run_id: int | None = None,
        stage_key: str = "",
        attempt_no: int | None = None,
        batch_job_name: str = "",
    ) -> str | None:
        """Record a shared multi-request batch job trace."""
        metadata = _resolve_trace_metadata(
            workflow=workflow,
            run_kind=run_kind,
            run_id=run_id,
            stage_key=stage_key,
            attempt_no=attempt_no,
            batch_job_name=batch_job_name,
        )
        trace_payload = _build_trace_payload(
            workflow=metadata["workflow"],
            call_kind=CALL_KIND_BATCH_JOB,
            provider=provider,
            model=model,
            transport_requested="batch",
            transport_actual="batch",
            schema_name=schema_name,
            system_prompt="",
            user_prompt="",
            provider_payload=provider_payload,
            response_payload=response_payload,
            error=error,
            run_kind=metadata["run_kind"],
            run_id=metadata["run_id"],
            stage_key=metadata["stage_key"],
            attempt_no=metadata["attempt_no"],
            context_extra={"batch_job_name": metadata["batch_job_name"]},
        )
        try:
            tid = await self._repo.record_trace(
                trace_payload=trace_payload,
                workflow=metadata["workflow"],
                call_kind=CALL_KIND_BATCH_JOB,
                provider=provider,
                model=model,
                transport_requested="batch",
                transport_actual="batch",
                schema_name=schema_name,
                run_kind=metadata["run_kind"],
                run_id=metadata["run_id"],
                stage_key=metadata["stage_key"],
                attempt_no=metadata["attempt_no"],
                batch_job_name=metadata["batch_job_name"],
                error_text=error or "",
            )
            if tid:
                _LAST_TRACE_ID.set(tid)
            else:
                _LAST_TRACE_ID.set("")
            return tid
        except Exception:
            _LAST_TRACE_ID.set("")
            LOGGER.warning("Failed to record batch job trace", exc_info=True)
            return None

    async def record_batch_single(
        self,
        *,
        provider: str,
        model: str,
        schema_name: str,
        system_prompt: str,
        user_prompt: str,
        transport_requested: str = "batch",
        batch_job_name: str = "",
        provider_payload: dict[str, Any] | None = None,
        response_payload: dict[str, Any] | None = None,
        output_text: str | None = None,
        parsed_output: dict[str, Any] | None = None,
        usage: dict[str, Any] | None = None,
        error: str | None = None,
        workflow: str = "unknown",
        run_kind: str = "",
        run_id: int | None = None,
        stage_key: str = "",
        attempt_no: int | None = None,
        custom_id: str = "",
        prompt_task_id: str = "",
        prompt_version: str = "",
        prompt_fingerprint: str = "",
        prompt_content_hash: str = "",
        schema_hash: str = "",
        provider_outcome: str = "",
    ) -> str | None:
        """Record a single-request batch call (GoogleLLMClient._generate_batch)."""
        metadata = _resolve_trace_metadata(
            workflow=workflow,
            run_kind=run_kind,
            run_id=run_id,
            stage_key=stage_key,
            attempt_no=attempt_no,
            custom_id=custom_id,
            batch_job_name=batch_job_name,
        )
        trace_payload = _build_trace_payload(
            workflow=metadata["workflow"],
            call_kind=CALL_KIND_BATCH_SINGLE,
            provider=provider,
            model=model,
            transport_requested=transport_requested,
            transport_actual="batch",
            schema_name=schema_name,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            provider_payload=provider_payload,
            response_payload=response_payload,
            output_text=output_text,
            parsed_output=parsed_output,
            usage=usage,
            error=error,
            run_kind=metadata["run_kind"],
            run_id=metadata["run_id"],
            stage_key=metadata["stage_key"],
            attempt_no=metadata["attempt_no"],
            context_extra={
                "batch_job_name": metadata["batch_job_name"],
                "custom_id": metadata["custom_id"],
            },
            prompt_identity={
                "task_id": prompt_task_id,
                "version": prompt_version,
                "fingerprint": prompt_fingerprint,
                "content_hash": prompt_content_hash,
                "schema_hash": schema_hash,
            }
            if prompt_fingerprint
            else None,
            attempt_evidence={"provider_outcome": provider_outcome} if provider_outcome else None,
        )
        try:
            stable_trace_id = (
                _stable_trace_id(
                    CALL_KIND_BATCH_SINGLE,
                    provider,
                    batch_job_name,
                    metadata["custom_id"],
                )
                if batch_job_name
                else None
            )
            tid = await self._repo.record_trace(
                trace_payload=trace_payload,
                trace_id=stable_trace_id,
                workflow=metadata["workflow"],
                call_kind=CALL_KIND_BATCH_SINGLE,
                provider=provider,
                model=model,
                transport_requested=transport_requested,
                transport_actual="batch",
                schema_name=schema_name,
                prompt_task_id=prompt_task_id,
                prompt_version=prompt_version,
                prompt_fingerprint=prompt_fingerprint,
                prompt_content_hash=prompt_content_hash,
                schema_hash=schema_hash,
                provider_outcome=provider_outcome,
                run_kind=metadata["run_kind"],
                run_id=metadata["run_id"],
                stage_key=metadata["stage_key"],
                attempt_no=metadata["attempt_no"],
                custom_id=metadata["custom_id"],
                batch_job_name=metadata["batch_job_name"],
                error_text=error or "",
            )
            if tid:
                _LAST_TRACE_ID.set(tid)
            else:
                _LAST_TRACE_ID.set("")
            return tid
        except Exception:
            _LAST_TRACE_ID.set("")
            LOGGER.warning("Failed to record batch single trace", exc_info=True)
            return None

    @staticmethod
    def last_trace_id() -> str:
        """Return the trace_id set by the most recent ``record_*`` call in this context."""
        return _LAST_TRACE_ID.get("")

    async def close(self) -> None:
        await self._repo.close()


def _build_trace_payload(
    *,
    workflow: str,
    call_kind: str,
    provider: str,
    model: str,
    transport_requested: str,
    transport_actual: str,
    schema_name: str,
    system_prompt: str,
    user_prompt: str,
    provider_payload: dict[str, Any] | None = None,
    response_payload: dict[str, Any] | None = None,
    output_text: str | None = None,
    parsed_output: dict[str, Any] | None = None,
    usage: dict[str, Any] | None = None,
    error: str | None = None,
    run_kind: str = "",
    run_id: int | None = None,
    stage_key: str = "",
    attempt_no: int | None = None,
    context_extra: dict[str, Any] | None = None,
    prompt_identity: dict[str, Any] | None = None,
    attempt_evidence: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the JSON payload that gets written to the trace file."""
    payload: dict[str, Any] = {
        "workflow": workflow,
        "call_kind": call_kind,
        "provider": provider,
        "model": model,
        "transport_requested": transport_requested,
        "transport_actual": transport_actual,
        "schema_name": schema_name,
        "request": {
            "system_prompt": system_prompt,
            "user_prompt": user_prompt,
        },
        "response": {
            "output_text": output_text,
            "parsed_output": parsed_output,
            "usage": usage,
            "error": error,
        },
    }
    context: dict[str, Any] = {}
    if run_id is not None:
        context["run_id"] = run_id
    if run_kind:
        context["run_kind"] = run_kind
    if stage_key:
        context["stage_key"] = stage_key
    if attempt_no is not None:
        context["attempt_no"] = attempt_no
    if provider_payload is not None:
        payload["request"]["provider_payload"] = provider_payload
    if response_payload is not None:
        payload["response"]["provider_payload"] = response_payload
    if context_extra:
        context.update(context_extra)
    if context:
        payload["context"] = context
    if prompt_identity is not None:
        payload["prompt_identity"] = prompt_identity
    if attempt_evidence is not None:
        payload["attempt"] = attempt_evidence
    return payload


def _resolve_trace_metadata(
    *,
    workflow: str,
    run_kind: str,
    run_id: int | None,
    stage_key: str,
    attempt_no: int | None,
    custom_id: str = "",
    batch_job_name: str = "",
) -> dict[str, Any]:
    context = _TRACE_CONTEXT.get({})
    resolved_run_id = run_id if run_id is not None else context.get("run_id")
    resolved_attempt_no = attempt_no if attempt_no is not None else context.get("attempt_no")
    resolved = {
        "workflow": workflow,
        "run_kind": run_kind,
        "run_id": resolved_run_id if isinstance(resolved_run_id, int) else None,
        "stage_key": stage_key,
        "attempt_no": resolved_attempt_no if isinstance(resolved_attempt_no, int) else None,
        "custom_id": custom_id,
        "batch_job_name": batch_job_name,
    }
    if resolved["workflow"] == "unknown":
        workflow_ctx = context.get("workflow")
        if isinstance(workflow_ctx, str) and workflow_ctx.strip():
            resolved["workflow"] = workflow_ctx
    if not resolved["run_kind"]:
        run_kind_ctx = context.get("run_kind")
        if isinstance(run_kind_ctx, str) and run_kind_ctx.strip():
            resolved["run_kind"] = run_kind_ctx
    if not resolved["stage_key"]:
        stage_key_ctx = context.get("stage_key")
        if isinstance(stage_key_ctx, str) and stage_key_ctx.strip():
            resolved["stage_key"] = stage_key_ctx
    if not resolved["custom_id"]:
        custom_id_ctx = context.get("custom_id")
        if isinstance(custom_id_ctx, str) and custom_id_ctx.strip():
            resolved["custom_id"] = custom_id_ctx
    if not resolved["batch_job_name"]:
        batch_job_ctx = context.get("batch_job_name")
        if isinstance(batch_job_ctx, str) and batch_job_ctx.strip():
            resolved["batch_job_name"] = batch_job_ctx
    return resolved


def _stable_trace_id(*parts: object) -> str:
    payload = "\x1f".join(str(part) for part in parts if part is not None)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]
