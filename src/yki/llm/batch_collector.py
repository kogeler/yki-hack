"""Batch request collector and executor for Vertex AI Gemini batch jobs.

Uses the native ``google.genai`` Vertex batches API with GCS-backed JSONL
files. Each JSONL line is a ``GenerateContentRequest`` envelope, and output
JSONL lines echo the request plus the model response.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import logging
import uuid
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, TypeVar

from google import genai
from google.cloud import storage as gcs
from google.genai import types as genai_types
from openai.lib._pydantic import to_strict_json_schema
from pydantic import BaseModel, ValidationError

from yki.defaults import DEFAULT_GOOGLE_REASONING_EFFORT, GOOGLE_REASONING_EFFORTS
from yki.llm.client import (
    GOOGLE_REASONING_EFFORT_TO_THINKING_BUDGET,
    LLMTokenUsageTotals,
    normalize_reasoning_effort,
)
from yki.llm.json_validation import validate_json_strict

if TYPE_CHECKING:
    from yki.llm.trace_sink import LLMTraceSink

T = TypeVar("T", bound=BaseModel)
LOGGER = logging.getLogger(__name__)

BATCH_JSONL_PREFIX = "yki-batch-input"
BATCH_OUTPUT_PREFIX = "yki-batch-output"

TERMINAL_STATES = frozenset(
    {
        genai_types.JobState.JOB_STATE_SUCCEEDED.value,
        genai_types.JobState.JOB_STATE_FAILED.value,
        genai_types.JobState.JOB_STATE_CANCELLED.value,
        genai_types.JobState.JOB_STATE_EXPIRED.value,
        genai_types.JobState.JOB_STATE_PARTIALLY_SUCCEEDED.value,
    }
)

SUCCESS_STATES = frozenset(
    {
        genai_types.JobState.JOB_STATE_SUCCEEDED.value,
        genai_types.JobState.JOB_STATE_PARTIALLY_SUCCEEDED.value,
    }
)


class BatchTerminalError(RuntimeError):
    """A recorded Vertex job cannot yield a usable result on another resume."""


class BatchJobTerminalError(BatchTerminalError):
    """A Vertex job reached a terminal non-success provider state."""

    def __init__(
        self,
        *,
        job_name: str,
        state: str,
        error_detail: object = None,
        resumed: bool = False,
    ) -> None:
        prefix = "Resumed batch job" if resumed else "Batch job"
        super().__init__(f"{prefix} {job_name} ended with state={state}: {error_detail}")
        self.job_name = job_name
        self.state = state
        self.error_detail = error_detail


class BatchOutputMissingError(BatchTerminalError):
    """No output JSONL exists under the job's GCS output prefix.

    For a SUCCEEDED Vertex job this is not a transient network error: the
    output was deleted or the prefix is wrong, so retrying the download
    cannot succeed. Callers use this distinction to decide between deferring
    to recovery (transient errors) and terminal failure.
    """


class BatchEchoMismatchError(BatchTerminalError):
    """Every output line failed request-fingerprint matching at full line count.

    Results are matched to requests by a fingerprint of the echoed ``request``
    body. When ALL echoed lines fail to match while their count equals the
    expected request count, the most likely cause is a Vertex-side change of
    the echo format (an added default field, number/unicode normalization) —
    not a partial output. Positional fallback is deliberately not attempted:
    output line order is not guaranteed, and silent misattribution is worse
    than a loud operator-visible error.
    """


@dataclass(frozen=True)
class BatchRequest:
    """Single request to include in a batch."""

    custom_id: str
    model: str
    system_prompt: str
    user_prompt: str
    schema: type[BaseModel]
    max_tokens: int
    reasoning_effort: str = DEFAULT_GOOGLE_REASONING_EFFORT
    record_collector_traces: bool = True


@dataclass
class BatchResult:
    """Result for a single request from a batch."""

    custom_id: str
    parsed: BaseModel | None = None
    error: str | None = None
    provider_status: str | None = None
    raw_content: str | None = None
    finish_reasons: tuple[str, ...] = ()
    request_system_prompt: str = ""
    request_user_prompt: str = ""
    request_payload: dict[str, Any] | None = None
    response_payload: dict[str, Any] | None = None
    trace_id: str = ""


@dataclass(frozen=True)
class SubmittedBatchJob:
    """Metadata returned after submitting a batch job (before polling)."""

    job_name: str
    input_gcs_uri: str
    output_gcs_prefix: str
    request_count: int
    request_lookup: dict[str, "BatchRequest"]
    record_batch_job_trace: bool = True
    record_item_traces: bool = True


@dataclass(frozen=True)
class PreparedBatch:
    """Metadata returned after uploading JSONL but before creating Vertex job."""

    input_gcs_uri: str
    output_gcs_prefix: str
    request_count: int
    request_lookup: dict[str, "BatchRequest"]
    trace_provider_payload: dict[str, Any] | None = None
    trace_schema_name: str = ""
    record_batch_job_trace: bool = True
    record_item_traces: bool = True


class BatchLLMCollector:
    """Collects LLM requests and submits them as a Vertex batch job."""

    def __init__(
        self,
        *,
        genai_client: genai.Client,
        gcs_client: gcs.Client,
        gcs_bucket_name: str,
        model: str,
        poll_interval_sec: float = 30.0,
        gcs_location: str = "US",
        trace_sink: LLMTraceSink | None = None,
    ) -> None:
        self._genai_client = genai_client
        self._gcs_client = gcs_client
        self._gcs_bucket_name = gcs_bucket_name
        self._model = model
        self._poll_interval_sec = poll_interval_sec
        self._gcs_location = gcs_location
        self._pending: list[BatchRequest] = []
        self._token_usage_totals = LLMTokenUsageTotals()
        # Job names whose usage already went into the shared totals. Shared
        # across fork() like the totals themselves, so a re-download of the
        # same job (recovery replay after a transient failure) is counted once.
        self._usage_counted_job_names: set[str] = set()
        self._bucket_ensured = False
        self._submit_lock = asyncio.Lock()
        self._trace_sink = trace_sink

    @property
    def pending_count(self) -> int:
        return len(self._pending)

    @property
    def gcs_bucket_name(self) -> str:
        return self._gcs_bucket_name

    @property
    def model(self) -> str:
        """Native publisher model used for prepared Vertex requests."""
        return self._model

    def token_usage_totals(self) -> LLMTokenUsageTotals:
        """Return a snapshot of accumulated batch token usage counters."""
        return replace(self._token_usage_totals)

    def fork(self) -> BatchLLMCollector:
        """Return an isolated collector sharing provider clients/config."""
        clone = BatchLLMCollector(
            genai_client=self._genai_client,
            gcs_client=self._gcs_client,
            gcs_bucket_name=self._gcs_bucket_name,
            model=self._model,
            poll_interval_sec=self._poll_interval_sec,
            gcs_location=self._gcs_location,
            trace_sink=self._trace_sink,
        )
        clone._bucket_ensured = self._bucket_ensured
        clone._token_usage_totals = self._token_usage_totals
        clone._usage_counted_job_names = self._usage_counted_job_names
        return clone

    def merge_token_usage_once(
        self,
        batch_job_name: str,
        totals: LLMTokenUsageTotals,
    ) -> bool:
        """Merge job usage into the shared totals at most once per job name.

        Returns False (and merges nothing) when this job's usage was already
        counted by this collector lineage — e.g. the job results were
        downloaded again on a recovery path. Jobs without a name are merged
        unconditionally.
        """
        if batch_job_name:
            # Lazy init keeps instances built via __new__ (test doubles) working.
            counted = getattr(self, "_usage_counted_job_names", None)
            if counted is None:
                counted = set()
                self._usage_counted_job_names = counted
            if batch_job_name in counted:
                LOGGER.info(
                    "Skipping duplicate token usage merge for batch job %s",
                    batch_job_name,
                )
                return False
            counted.add(batch_job_name)
        self._merge_token_usage(totals)
        return True

    def add_request(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        schema: type[BaseModel],
        max_tokens: int,
        custom_id: str | None = None,
    ) -> str:
        """Add a request to the pending batch. Returns ``custom_id``."""
        cid = custom_id or f"req-{uuid.uuid4().hex[:12]}"
        self._pending.append(
            BatchRequest(
                custom_id=cid,
                model=self._model,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                schema=schema,
                max_tokens=max_tokens,
            )
        )
        return cid

    def clear(self) -> None:
        """Discard all pending requests."""
        self._pending.clear()

    async def submit_and_wait(self) -> dict[str, BatchResult]:
        """Submit all pending requests as a batch and wait for completion."""
        requests = list(self._pending)
        if not requests:
            return {}
        submitted = await self.submit_detached(requests)
        # Pending is cleared only after a successful submit — a submit failure
        # must not lose the requests. After submit they are owned by the
        # Vertex job; re-submitting them on a poll/download failure would
        # violate single-submit (P27/C16), so the clear happens exactly here.
        self._pending.clear()
        return await self.poll_and_download(submitted)

    async def submit_requests(self, requests: list[BatchRequest]) -> dict[str, BatchResult]:
        """Submit an explicit request list as one isolated batch job."""
        if not requests:
            return {}

        submitted = await self.submit_detached(requests)
        return await self.poll_and_download(submitted)

    async def poll_and_download(self, submitted: SubmittedBatchJob) -> dict[str, BatchResult]:
        """Poll a submitted batch job until done, download and return results."""
        batch_job = await self.poll_job(submitted.job_name)
        state_value = self._state_value(batch_job.state)
        if state_value not in SUCCESS_STATES:
            error_detail = getattr(batch_job, "error", None)
            LOGGER.error(
                "Batch job failed name=%s state=%s error=%s",
                submitted.job_name,
                state_value,
                error_detail,
            )
            raise BatchJobTerminalError(
                job_name=submitted.job_name,
                state=state_value,
                error_detail=error_detail,
            )

        LOGGER.debug(
            "Batch job completed name=%s state=%s stats=%s",
            submitted.job_name,
            state_value,
            getattr(batch_job, "completion_stats", None),
        )

        results, usage_totals = await self.download_results(
            submitted.output_gcs_prefix,
            submitted.request_lookup,
            batch_job_name=submitted.job_name,
            record_item_traces=submitted.record_item_traces,
        )
        self.merge_token_usage_once(submitted.job_name, usage_totals)

        return results

    async def resume_job(
        self,
        job_name: str,
        request_lookup: dict[str, "BatchRequest"] | None = None,
        *,
        schema: type[BaseModel] | None = None,
        custom_ids: list[str] | None = None,
        max_tokens: int | None = None,
        record_item_traces: bool = True,
    ) -> dict[str, BatchResult]:
        """Resume polling an existing batch job by name and return results.

        Used during recovery when a batch job was submitted before a crash.
        Fetches the job metadata from Vertex API, polls if still running,
        downloads results, and cleans up artifacts.
        """
        batch_job = await asyncio.to_thread(self._genai_client.batches.get, name=job_name)
        state_value = self._state_value(batch_job.state)
        LOGGER.info(
            "Resuming batch job name=%s current_state=%s",
            job_name,
            state_value,
        )

        if state_value not in TERMINAL_STATES:
            batch_job = await self.poll_job(job_name)
            state_value = self._state_value(batch_job.state)

        if state_value not in SUCCESS_STATES:
            error_detail = getattr(batch_job, "error", None)
            raise BatchJobTerminalError(
                job_name=job_name,
                state=state_value,
                error_detail=error_detail,
                resumed=True,
            )

        LOGGER.debug(
            "Resumed batch job completed name=%s state=%s stats=%s",
            job_name,
            state_value,
            getattr(batch_job, "completion_stats", None),
        )

        output_gcs_prefix = self._extract_output_gcs_prefix(batch_job)
        input_gcs_uri = self._extract_input_gcs_uri(batch_job)

        if request_lookup is None:
            request_lookup = await self._resolve_resume_request_lookup(
                input_gcs_uri=input_gcs_uri,
                output_gcs_prefix=output_gcs_prefix,
                schema=schema,
                custom_ids=custom_ids,
                max_tokens=max_tokens,
            )

        results, usage_totals = await self.download_results(
            output_gcs_prefix,
            request_lookup,
            batch_job_name=job_name,
            record_item_traces=record_item_traces,
        )
        self.merge_token_usage_once(job_name, usage_totals)

        return results

    async def prepare_and_upload(self, requests: list[BatchRequest]) -> PreparedBatch:
        """Upload JSONL to GCS without creating the Vertex job.

        Returns metadata needed to create the Vertex job later. This allows
        callers to persist durable state between upload and job creation.
        """
        if not requests:
            raise ValueError("Cannot prepare empty request list")

        async with self._submit_lock:
            if not self._bucket_ensured:
                await asyncio.to_thread(self._ensure_bucket_exists)
                self._bucket_ensured = True

            batch_id = uuid.uuid4().hex[:12]
            input_gcs_uri = f"gs://{self._gcs_bucket_name}/{BATCH_JSONL_PREFIX}/{batch_id}.jsonl"
            output_gcs_prefix = f"gs://{self._gcs_bucket_name}/{BATCH_OUTPUT_PREFIX}/{batch_id}/"
            request_payloads = [self._build_request_payload(req) for req in requests]
            request_lookup = self._build_request_lookup(requests, request_payloads)
            jsonl_content = self._build_jsonl(request_payloads)
            record_collector_traces = any(request.record_collector_traces for request in requests)
            prepared = PreparedBatch(
                input_gcs_uri=input_gcs_uri,
                output_gcs_prefix=output_gcs_prefix,
                request_count=len(requests),
                request_lookup=request_lookup,
                trace_provider_payload=self._build_batch_job_trace_provider_payload(
                    requests=requests,
                    request_payloads=request_payloads,
                    input_gcs_uri=input_gcs_uri,
                    output_gcs_prefix=output_gcs_prefix,
                ),
                trace_schema_name=self._batch_trace_schema_name(requests),
                record_batch_job_trace=record_collector_traces,
                record_item_traces=record_collector_traces,
            )

            try:
                await asyncio.to_thread(self._upload_to_gcs, input_gcs_uri, jsonl_content)
            except Exception as exc:
                if prepared.record_batch_job_trace:
                    await self.record_prepared_batch_trace(
                        prepared,
                        error=f"{type(exc).__name__}: {exc}",
                    )
                raise
            LOGGER.debug(
                "Batch JSONL uploaded gcs_uri=%s request_count=%d",
                input_gcs_uri,
                len(requests),
            )
            if prepared.record_batch_job_trace:
                await self.record_prepared_batch_trace(prepared)

            return prepared

    async def create_vertex_job(
        self,
        input_gcs_uri: str,
        output_gcs_prefix: str,
    ) -> str:
        """Create a Vertex batch prediction job. Returns the job name."""
        batch_job = await asyncio.to_thread(
            self._create_batch_job,
            input_gcs_uri=input_gcs_uri,
            output_gcs_prefix=output_gcs_prefix,
        )
        job_name = batch_job.name
        LOGGER.debug(
            "Batch job created name=%s state=%s",
            job_name,
            self._state_value(batch_job.state),
        )
        return job_name

    async def submit_detached(self, requests: list[BatchRequest]) -> SubmittedBatchJob:
        """Upload JSONL and create Vertex batch job without waiting for results.

        Convenience wrapper over ``prepare_and_upload`` + ``create_vertex_job``.
        """
        prepared = await self.prepare_and_upload(requests)
        job_name = await self.create_vertex_job(
            prepared.input_gcs_uri,
            prepared.output_gcs_prefix,
        )
        return SubmittedBatchJob(
            job_name=job_name,
            input_gcs_uri=prepared.input_gcs_uri,
            output_gcs_prefix=prepared.output_gcs_prefix,
            request_count=prepared.request_count,
            request_lookup=prepared.request_lookup,
            record_batch_job_trace=prepared.record_batch_job_trace,
            record_item_traces=prepared.record_item_traces,
        )

    async def poll_job(self, job_name: str) -> Any:
        """Poll a Vertex batch job until terminal state.  No local timeout."""
        return await self._poll_until_done(job_name)

    async def get_job_state(self, job_name: str) -> str:
        """Get the current state of a Vertex batch job without polling."""
        batch_job = await asyncio.to_thread(self._genai_client.batches.get, name=job_name)
        return self._state_value(batch_job.state)

    async def download_results(
        self,
        output_gcs_prefix: str,
        request_lookup: dict[str, "BatchRequest"],
        *,
        batch_job_name: str = "",
        record_item_traces: bool = False,
    ) -> tuple[dict[str, BatchResult], "LLMTokenUsageTotals"]:
        """Download and parse results from a completed batch job."""
        output_content, _ = await asyncio.to_thread(
            self._download_output_from_gcs, output_gcs_prefix
        )
        results, usage_totals = self._parse_results(output_content, request_lookup)
        if record_item_traces and batch_job_name:
            await self._trace_batch_results(
                results=results,
                request_lookup=request_lookup,
                batch_job_name=batch_job_name,
            )
        return results, usage_totals

    async def build_request_lookup_from_gcs_input(
        self,
        *,
        input_gcs_uri: str,
        schema: type[BaseModel],
        custom_ids: list[str],
        max_tokens: int | None,
        fingerprints_by_custom_id: dict[str, str] | None = None,
    ) -> dict[str, BatchRequest]:
        """Reconstruct request lookup from the original batch input JSONL.

        Multi-request reconstruction requires ``fingerprints_by_custom_id``
        (persisted at submit time) — input lines are attributed to custom_ids
        by fingerprint, never by line position (F-04-1).
        """
        return await self._rebuild_resume_request_lookup(
            input_gcs_uri=input_gcs_uri,
            schema=schema,
            custom_ids=custom_ids,
            max_tokens=max_tokens,
            fingerprints_by_custom_id=fingerprints_by_custom_id,
        )

    async def record_prepared_batch_trace(
        self,
        prepared: PreparedBatch,
        *,
        batch_job_name: str = "",
        error: str | None = None,
    ) -> str | None:
        """Best-effort: record the pre-submit trace for a prepared shared batch."""
        if self._trace_sink is None:
            return None
        try:
            return await self._trace_sink.record_batch_job(
                provider="google",
                model=self._model,
                schema_name=prepared.trace_schema_name,
                provider_payload=prepared.trace_provider_payload,
                error=error,
                batch_job_name=batch_job_name,
            )
        except Exception:
            LOGGER.debug("Failed to record prepared batch trace", exc_info=True)
            return None

    @staticmethod
    def _state_value(state: Any) -> str:
        if state is None:
            return ""
        return getattr(state, "value", str(state))

    @classmethod
    def _build_request_payload(cls, req: BatchRequest) -> dict[str, Any]:
        # PromptSpec fingerprints the OpenAI strict-schema transformation. Use
        # that exact transformation here as well, then only inline local refs
        # for the Vertex JSONL transport. Starting from Pydantic's ordinary
        # schema would silently make defaulted fields (for example ``hints``)
        # optional even though the recorded PromptSpec says they are required.
        strict_schema = to_strict_json_schema(req.schema)
        response_schema = cls._inline_response_json_schema(strict_schema)
        generation_config: dict[str, Any] = {
            "maxOutputTokens": req.max_tokens,
            "responseMimeType": "application/json",
            "responseJsonSchema": response_schema,
        }
        reasoning_effort = normalize_reasoning_effort(
            req.reasoning_effort,
            provider="Google",
            allowed=GOOGLE_REASONING_EFFORTS,
        )
        generation_config["thinkingConfig"] = {
            "thinkingBudget": GOOGLE_REASONING_EFFORT_TO_THINKING_BUDGET[reasoning_effort],
        }
        request_body: dict[str, Any] = {
            "contents": [
                {
                    "role": "user",
                    "parts": [{"text": req.user_prompt}],
                }
            ],
            "generationConfig": generation_config,
        }
        system_prompt = req.system_prompt.strip()
        if system_prompt:
            request_body["systemInstruction"] = {
                "parts": [{"text": system_prompt}],
            }
        return {"request": request_body}

    @staticmethod
    def _batch_trace_schema_name(requests: list[BatchRequest]) -> str:
        schema_names = {request.schema.__name__ for request in requests}
        if len(schema_names) == 1:
            return next(iter(schema_names))
        return "mixed_batch"

    @staticmethod
    def _build_batch_job_trace_provider_payload(
        *,
        requests: list[BatchRequest],
        request_payloads: list[dict[str, Any]],
        input_gcs_uri: str,
        output_gcs_prefix: str,
    ) -> dict[str, Any]:
        return {
            "input_gcs_uri": input_gcs_uri,
            "output_gcs_prefix": output_gcs_prefix,
            "request_count": len(requests),
            "requests": [
                {
                    "custom_id": request.custom_id,
                    "model": request.model,
                    "schema_name": request.schema.__name__,
                    "system_prompt": request.system_prompt,
                    "user_prompt": request.user_prompt,
                    "provider_payload": payload,
                }
                for request, payload in zip(requests, request_payloads, strict=True)
            ],
        }

    @classmethod
    def _inline_response_json_schema(cls, schema: dict[str, Any]) -> dict[str, Any]:
        """Inline local ``$ref`` entries because Vertex batch rejects them."""
        original = copy.deepcopy(schema)
        normalized = cls._resolve_schema_node(original, root_schema=original, ref_stack=())
        if not isinstance(normalized, dict):
            raise ValueError("Response JSON schema root must be an object")
        normalized.pop("$defs", None)
        return normalized

    @classmethod
    def _resolve_schema_node(
        cls,
        node: Any,
        *,
        root_schema: dict[str, Any],
        ref_stack: tuple[str, ...],
    ) -> Any:
        if isinstance(node, list):
            return [
                cls._resolve_schema_node(item, root_schema=root_schema, ref_stack=ref_stack)
                for item in node
            ]
        if not isinstance(node, dict):
            return node

        if "$ref" in node:
            ref = node["$ref"]
            if not isinstance(ref, str) or not ref.strip():
                raise ValueError("Schema $ref must be a non-empty string")
            if ref in ref_stack:
                raise ValueError(f"Cyclic schema $ref detected: {' -> '.join((*ref_stack, ref))}")

            resolved = cls._resolve_local_json_pointer(root_schema, ref)
            merged = cls._resolve_schema_node(
                copy.deepcopy(resolved),
                root_schema=root_schema,
                ref_stack=(*ref_stack, ref),
            )
            if not isinstance(merged, dict):
                raise ValueError(f"Schema $ref must resolve to an object: {ref}")

            sibling_items = {
                key: value for key, value in node.items() if key not in {"$ref", "$defs"}
            }
            if sibling_items:
                merged.update(
                    cls._resolve_schema_node(
                        sibling_items,
                        root_schema=root_schema,
                        ref_stack=(*ref_stack, ref),
                    )
                )
            return merged

        result: dict[str, Any] = {}
        for key, value in node.items():
            if key == "$defs":
                continue
            result[key] = cls._resolve_schema_node(
                value,
                root_schema=root_schema,
                ref_stack=ref_stack,
            )
        return result

    @staticmethod
    def _resolve_local_json_pointer(root_schema: dict[str, Any], ref: str) -> Any:
        if not ref.startswith("#/"):
            raise ValueError(f"Unsupported non-local schema $ref: {ref}")

        current: Any = root_schema
        for raw_part in ref[2:].split("/"):
            part = raw_part.replace("~1", "/").replace("~0", "~")
            if not isinstance(current, dict) or part not in current:
                raise ValueError(f"Schema $ref target not found: {ref}")
            current = current[part]
        return current

    @classmethod
    def _build_request_lookup(
        cls,
        requests: list[BatchRequest],
        request_payloads: list[dict[str, Any]],
    ) -> dict[str, BatchRequest]:
        lookup: dict[str, BatchRequest] = {}
        for req, payload in zip(requests, request_payloads, strict=True):
            fingerprint = cls._request_fingerprint(payload["request"])
            if fingerprint in lookup:
                raise ValueError(
                    f"Duplicate batch request payload detected for custom_id={req.custom_id}"
                )
            lookup[fingerprint] = req
        return lookup

    @staticmethod
    def _request_fingerprint(request_body: dict[str, Any]) -> str:
        canonical_payload = json.dumps(
            request_body,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        )
        return hashlib.sha256(canonical_payload.encode("utf-8")).hexdigest()

    @staticmethod
    def _build_jsonl(request_payloads: list[dict[str, Any]]) -> str:
        """Build Vertex JSONL from request payloads."""
        return "".join(
            f"{json.dumps(payload, ensure_ascii=False)}\n" for payload in request_payloads
        )

    def _ensure_bucket_exists(self) -> None:
        """Create the GCS bucket if it does not already exist."""
        bucket = self._gcs_client.bucket(self._gcs_bucket_name)
        if bucket.exists():
            LOGGER.debug("GCS bucket already exists bucket=%s", self._gcs_bucket_name)
            return
        try:
            self._gcs_client.create_bucket(bucket, location=self._gcs_location)
            LOGGER.info(
                "Auto-created GCS bucket bucket=%s location=%s",
                self._gcs_bucket_name,
                self._gcs_location,
            )
        except Exception:
            if bucket.exists():
                LOGGER.debug(
                    "GCS bucket appeared after create attempt bucket=%s",
                    self._gcs_bucket_name,
                )
                return
            raise

    def _upload_to_gcs(self, gcs_uri: str, content: str) -> None:
        """Upload string content to a GCS URI."""
        bucket_name, blob_path = self._parse_gcs_uri(gcs_uri)
        bucket = self._gcs_client.bucket(bucket_name)
        bucket.blob(blob_path).upload_from_string(content, content_type="application/jsonl")

    def _download_text_from_gcs_uri(self, gcs_uri: str) -> str:
        """Download the raw text content of a single GCS object."""
        bucket_name, blob_path = self._parse_gcs_uri(gcs_uri)
        bucket = self._gcs_client.bucket(bucket_name)
        return str(bucket.blob(blob_path).download_as_text())

    def _create_batch_job(
        self,
        *,
        input_gcs_uri: str,
        output_gcs_prefix: str,
    ) -> Any:
        """Create a batch prediction job via ``google.genai``."""
        return self._genai_client.batches.create(
            model=self._model,
            src=input_gcs_uri,
            config=genai_types.CreateBatchJobConfig(dest=output_gcs_prefix),
        )

    async def _poll_until_done(self, job_name: str) -> Any:
        """Poll batch job status until terminal state.  No timeout — waits indefinitely."""
        elapsed = 0.0
        while True:
            await asyncio.sleep(self._poll_interval_sec)
            elapsed += self._poll_interval_sec

            batch_job = await asyncio.to_thread(self._genai_client.batches.get, name=job_name)
            state_value = self._state_value(batch_job.state)
            LOGGER.debug(
                "Batch poll name=%s state=%s elapsed=%.1fs",
                job_name,
                state_value,
                elapsed,
            )
            if state_value in TERMINAL_STATES:
                return batch_job

    def _download_output_from_gcs(self, output_gcs_prefix: str) -> tuple[str, list[str]]:
        """Download output JSONL and return raw content plus all processed blob paths."""
        bucket_name, prefix = self._parse_gcs_uri(output_gcs_prefix)
        bucket = self._gcs_client.bucket(bucket_name)

        blobs = list(bucket.list_blobs(prefix=prefix))
        blob_paths = [blob.name for blob in blobs]
        jsonl_blobs = [blob for blob in blobs if blob.name.endswith(".jsonl")]
        if not jsonl_blobs:
            raise BatchOutputMissingError(f"No output JSONL files found at {output_gcs_prefix}")

        parts: list[str] = []
        for blob in jsonl_blobs:
            parts.append(blob.download_as_text(encoding="utf-8"))

        combined = "\n".join(parts)
        LOGGER.debug(
            "Downloaded batch output files=%d total_lines=%d",
            len(jsonl_blobs),
            combined.count("\n"),
        )
        return combined, blob_paths

    @staticmethod
    def _parse_gcs_uri(uri: str) -> tuple[str, str]:
        """Parse ``gs://bucket/path`` into ``(bucket, path)``."""
        if not uri.startswith("gs://"):
            raise ValueError(f"Invalid GCS URI: {uri}")
        without_prefix = uri[5:]
        slash_pos = without_prefix.find("/")
        if slash_pos < 0:
            return without_prefix, ""
        return without_prefix[:slash_pos], without_prefix[slash_pos + 1 :]

    @classmethod
    def _extract_input_gcs_uri(cls, batch_job: Any) -> str:
        src = getattr(batch_job, "src", None)
        uris = cls._extract_uri_values(src)
        return uris[0] if uris else ""

    @classmethod
    def _extract_output_gcs_prefix(cls, batch_job: Any) -> str:
        output_config = getattr(batch_job, "dest", None) or getattr(
            getattr(batch_job, "output_config", None),
            "gcs_destination",
            None,
        )
        uris = cls._extract_uri_values(output_config)
        return uris[0] if uris else ""

    @classmethod
    def _extract_uri_values(cls, value: Any) -> list[str]:
        if isinstance(value, str):
            text = value.strip()
            return [text] if text else []
        if isinstance(value, (list, tuple)):
            result: list[str] = []
            for item in value:
                result.extend(cls._extract_uri_values(item))
            return result
        if isinstance(value, dict):
            for key in ("gcs_uri", "output_uri_prefix", "input_uri", "uri"):
                if key in value:
                    return cls._extract_uri_values(value[key])
            return []
        for attr_name in ("gcs_uri", "output_uri_prefix", "input_uri", "uri"):
            attr_value = getattr(value, attr_name, None)
            if attr_value is None:
                continue
            uris = cls._extract_uri_values(attr_value)
            if uris:
                return uris
        return []

    async def _resolve_resume_request_lookup(
        self,
        *,
        input_gcs_uri: str,
        output_gcs_prefix: str,
        schema: type[BaseModel] | None,
        custom_ids: list[str] | None,
        max_tokens: int | None,
    ) -> dict[str, BatchRequest]:
        if schema is None or not custom_ids:
            raise ValueError("schema and custom_ids are required to resume a batch job")
        if input_gcs_uri:
            return await self._rebuild_resume_request_lookup(
                input_gcs_uri=input_gcs_uri,
                schema=schema,
                custom_ids=custom_ids,
                max_tokens=max_tokens,
            )
        if len(custom_ids) == 1:
            return await self._rebuild_single_resume_request_lookup_from_output(
                output_gcs_prefix=output_gcs_prefix,
                schema=schema,
                custom_id=custom_ids[0],
                max_tokens=max_tokens,
            )
        raise BatchTerminalError("Cannot rebuild batch request lookup: missing input_gcs_uri")

    async def _rebuild_resume_request_lookup(
        self,
        *,
        input_gcs_uri: str,
        schema: type[BaseModel] | None,
        custom_ids: list[str] | None,
        max_tokens: int | None,
        fingerprints_by_custom_id: dict[str, str] | None = None,
    ) -> dict[str, BatchRequest]:
        if schema is None or not custom_ids:
            raise ValueError("schema and custom_ids are required to resume a batch job")
        if not input_gcs_uri:
            raise BatchTerminalError("Cannot rebuild batch request lookup: missing input_gcs_uri")

        input_content = await asyncio.to_thread(self._download_text_from_gcs_uri, input_gcs_uri)
        request_lines: list[dict[str, Any]] = []
        for line in input_content.splitlines():
            if not line.strip():
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError as exc:
                raise BatchTerminalError(
                    "Cannot rebuild batch request lookup: input JSONL is invalid"
                ) from exc
            if not isinstance(payload, dict):
                continue
            request_body = payload.get("request")
            if isinstance(request_body, dict):
                request_lines.append(request_body)

        if len(request_lines) != len(custom_ids):
            raise BatchTerminalError(
                "Cannot rebuild batch request lookup: input JSONL count mismatch "
                f"(requests={len(request_lines)} custom_ids={len(custom_ids)})"
            )

        attributed = self._attribute_custom_ids_to_request_lines(
            custom_ids=custom_ids,
            request_lines=request_lines,
            fingerprints_by_custom_id=fingerprints_by_custom_id,
        )
        lookup: dict[str, BatchRequest] = {}
        for custom_id, fingerprint, request_body in attributed:
            lookup[fingerprint] = self._request_to_batch_request(
                custom_id=custom_id,
                schema=schema,
                request_body=request_body,
                max_tokens=max_tokens,
            )
        return lookup

    @classmethod
    def _attribute_custom_ids_to_request_lines(
        cls,
        *,
        custom_ids: list[str],
        request_lines: list[dict[str, Any]],
        fingerprints_by_custom_id: dict[str, str] | None,
    ) -> list[tuple[str, str, dict[str, Any]]]:
        """Match custom_ids to input JSONL request bodies without relying on order.

        Attribution uses persisted ``{custom_id: fingerprint}`` pairs whenever
        they cover all custom_ids. A positional zip is allowed only for a
        single-request rebuild, where order cannot misattribute. A
        multi-request rebuild without persisted fingerprints fails loudly
        instead of silently assuming the input-line order matches the
        custom_id order (F-04-1: that assumption would swap result
        attribution between targets on any order drift).
        """
        line_fingerprints = [cls._request_fingerprint(body) for body in request_lines]
        persisted = {
            custom_id: fingerprint.strip()
            for custom_id, fingerprint in (fingerprints_by_custom_id or {}).items()
            if isinstance(fingerprint, str) and fingerprint.strip()
        }
        if all(custom_id in persisted for custom_id in custom_ids):
            body_by_fingerprint: dict[str, dict[str, Any]] = {}
            for fingerprint, body in zip(line_fingerprints, request_lines, strict=True):
                if fingerprint in body_by_fingerprint:
                    raise BatchTerminalError(
                        "Cannot rebuild batch request lookup: duplicate request "
                        f"fingerprint in input JSONL ({fingerprint})"
                    )
                body_by_fingerprint[fingerprint] = body
            attributed: list[tuple[str, str, dict[str, Any]]] = []
            unmatched: list[str] = []
            for custom_id in custom_ids:
                fingerprint = persisted[custom_id]
                body = body_by_fingerprint.get(fingerprint)
                if body is None:
                    unmatched.append(custom_id)
                    continue
                attributed.append((custom_id, fingerprint, body))
            if unmatched:
                raise BatchTerminalError(
                    "Cannot rebuild batch request lookup: persisted fingerprints of "
                    f"{len(unmatched)}/{len(custom_ids)} custom_ids match no input "
                    f"JSONL line (first: {unmatched[0]})"
                )
            return attributed
        if len(custom_ids) == 1:
            # Single-request rebuild: attribution is order-independent.
            return [(custom_ids[0], line_fingerprints[0], request_lines[0])]
        raise BatchTerminalError(
            "Cannot rebuild batch request lookup: multi-request rebuild requires "
            "persisted {custom_id: fingerprint} pairs; positional attribution by "
            "input-line order is not allowed"
        )

    async def _rebuild_single_resume_request_lookup_from_output(
        self,
        *,
        output_gcs_prefix: str,
        schema: type[BaseModel],
        custom_id: str,
        max_tokens: int | None,
    ) -> dict[str, BatchRequest]:
        output_content, _blob_paths = await asyncio.to_thread(
            self._download_output_from_gcs,
            output_gcs_prefix,
        )
        request_bodies: list[dict[str, Any]] = []
        for line in output_content.splitlines():
            if not line.strip():
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError as exc:
                raise BatchTerminalError(
                    "Cannot rebuild batch request lookup: output JSONL is invalid"
                ) from exc
            if not isinstance(payload, dict):
                continue
            request_body = payload.get("request")
            if isinstance(request_body, dict):
                request_bodies.append(request_body)
        if not request_bodies:
            raise BatchTerminalError(
                "Cannot rebuild batch request lookup: output JSONL does not contain request echo"
            )
        request_body = request_bodies[0]
        request = self._request_to_batch_request(
            custom_id=custom_id,
            schema=schema,
            request_body=request_body,
            max_tokens=max_tokens,
        )
        return {self._request_fingerprint(request_body): request}

    def _request_to_batch_request(
        self,
        *,
        custom_id: str,
        schema: type[BaseModel],
        request_body: dict[str, Any],
        max_tokens: int | None,
    ) -> BatchRequest:
        system_prompt = self._extract_request_system_prompt(request_body)
        user_prompt = self._extract_request_user_prompt(request_body)
        request_max_tokens = self._extract_request_max_tokens(request_body)
        if request_max_tokens is None:
            request_max_tokens = max(1, int(max_tokens or 1))
        return BatchRequest(
            custom_id=custom_id,
            model=self._model,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            schema=schema,
            max_tokens=request_max_tokens,
        )

    @staticmethod
    def _extract_request_system_prompt(request_body: dict[str, Any]) -> str:
        instruction = request_body.get("systemInstruction")
        if not isinstance(instruction, dict):
            return ""
        parts = instruction.get("parts")
        if not isinstance(parts, list):
            return ""
        texts = [
            text
            for part in parts
            if isinstance(part, dict)
            for text in [part.get("text")]
            if isinstance(text, str)
        ]
        return "".join(texts)

    @staticmethod
    def _extract_request_user_prompt(request_body: dict[str, Any]) -> str:
        contents = request_body.get("contents")
        if not isinstance(contents, list):
            return ""
        texts: list[str] = []
        for content in contents:
            if not isinstance(content, dict):
                continue
            parts = content.get("parts")
            if not isinstance(parts, list):
                continue
            for part in parts:
                if not isinstance(part, dict):
                    continue
                text = part.get("text")
                if isinstance(text, str):
                    texts.append(text)
        return "".join(texts)

    @staticmethod
    def _extract_request_max_tokens(request_body: dict[str, Any]) -> int | None:
        generation_config = request_body.get("generationConfig")
        if not isinstance(generation_config, dict):
            return None
        value = generation_config.get("maxOutputTokens")
        try:
            if value is None:
                return None
            return int(value)
        except (TypeError, ValueError):
            return None

    @classmethod
    def _parse_results(
        cls,
        output_content: str,
        request_lookup: dict[str, BatchRequest],
    ) -> tuple[dict[str, BatchResult], LLMTokenUsageTotals]:
        """Parse batch output JSONL into ``BatchResult`` objects."""
        results: dict[str, BatchResult] = {}
        usage_totals = LLMTokenUsageTotals()
        echoed_lines = 0
        unmatched_lines = 0
        for line in output_content.strip().splitlines():
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                LOGGER.warning("Skipping unparseable batch output line: %r", line[:200])
                continue

            request_body = entry.get("request")
            if not isinstance(request_body, dict):
                LOGGER.warning("Skipping batch output line without request echo")
                continue

            echoed_lines += 1
            fingerprint = cls._request_fingerprint(request_body)
            req = request_lookup.get(fingerprint)
            if req is None:
                unmatched_lines += 1
                LOGGER.debug("Unmatched batch output line request_fingerprint=%s", fingerprint)
                continue

            status = str(entry.get("status", "")).strip()
            if status:
                cls._store_result(
                    results,
                    BatchResult(
                        custom_id=req.custom_id,
                        error=status,
                        provider_status=status,
                        request_system_prompt=req.system_prompt,
                        request_user_prompt=req.user_prompt,
                        request_payload=request_body,
                        response_payload={"status": entry.get("status")},
                    ),
                )
                continue

            response_body = entry.get("response")
            if not isinstance(response_body, dict):
                cls._store_result(
                    results,
                    BatchResult(
                        custom_id=req.custom_id,
                        error="missing response body",
                        request_system_prompt=req.system_prompt,
                        request_user_prompt=req.user_prompt,
                        request_payload=request_body,
                    ),
                )
                continue

            cls._add_usage(usage_totals, response_body.get("usageMetadata"))
            raw_content = cls._extract_response_text(response_body)
            finish_reasons = cls._extract_finish_reasons(response_body)
            parsed = None
            if raw_content:
                try:
                    parsed = validate_json_strict(req.schema, raw_content)
                except (ValidationError, json.JSONDecodeError) as exc:
                    LOGGER.warning(
                        "Batch result content parse failed custom_id=%s schema=%s: %s",
                        req.custom_id,
                        req.schema.__name__,
                        exc,
                    )

            cls._store_result(
                results,
                BatchResult(
                    custom_id=req.custom_id,
                    parsed=parsed,
                    raw_content=raw_content,
                    error=None if raw_content or parsed is not None else "empty response content",
                    finish_reasons=finish_reasons,
                    request_system_prompt=req.system_prompt,
                    request_user_prompt=req.user_prompt,
                    request_payload=request_body,
                    response_payload=response_body,
                ),
            )
        if unmatched_lines:
            LOGGER.error(
                "Batch output matching: %d/%d echoed lines matched no request "
                "fingerprint (expected_requests=%d matched_results=%d)",
                unmatched_lines,
                echoed_lines,
                len(request_lookup),
                len(results),
            )
        if (
            echoed_lines
            and unmatched_lines == echoed_lines
            and echoed_lines == len(request_lookup)
        ):
            raise BatchEchoMismatchError(
                f"All {echoed_lines} batch output lines failed request-fingerprint "
                "matching while the line count equals the expected request count — "
                "the Vertex request echo format has likely changed"
            )
        return results, usage_totals

    @staticmethod
    def _store_result(results: dict[str, BatchResult], candidate: BatchResult) -> None:
        """Store a parsed output line, resolving duplicate custom_id lines.

        On a duplicate the record with ``parsed is not None`` wins; between
        records of equal rank the first wins. An error line must never
        silently overwrite a successful one (F-04-4).
        """
        existing = results.get(candidate.custom_id)
        if existing is None:
            results[candidate.custom_id] = candidate
            return
        replace = existing.parsed is None and candidate.parsed is not None
        LOGGER.warning(
            "Duplicate batch output line for custom_id=%s: keeping the %s record",
            candidate.custom_id,
            "later parsed" if replace else "first",
        )
        if replace:
            results[candidate.custom_id] = candidate

    @staticmethod
    def _add_usage(
        totals: LLMTokenUsageTotals,
        usage: genai_types.GenerateContentResponseUsageMetadata | dict[str, Any] | None,
    ) -> None:
        if usage is None:
            return
        totals.requests_with_usage += 1
        if isinstance(usage, dict):
            totals.input_tokens += int(usage.get("promptTokenCount") or 0)
            totals.output_tokens += int(usage.get("candidatesTokenCount") or 0)
            totals.total_tokens += int(usage.get("totalTokenCount") or 0)
            totals.cached_input_tokens += int(usage.get("cachedContentTokenCount") or 0)
            totals.reasoning_output_tokens += int(usage.get("thoughtsTokenCount") or 0)
            return

        totals.input_tokens += int(usage.prompt_token_count or 0)
        totals.output_tokens += int(getattr(usage, "candidates_token_count", 0) or 0)
        totals.total_tokens += int(usage.total_token_count or 0)
        totals.cached_input_tokens += int(usage.cached_content_token_count or 0)
        totals.reasoning_output_tokens += int(usage.thoughts_token_count or 0)

    @staticmethod
    def _extract_response_text(response_body: dict[str, Any]) -> str | None:
        candidates = response_body.get("candidates")
        if not isinstance(candidates, list):
            return None

        for candidate in candidates:
            if not isinstance(candidate, dict):
                continue
            content = candidate.get("content")
            if not isinstance(content, dict):
                continue
            parts = content.get("parts")
            if not isinstance(parts, list):
                continue
            texts = [
                text
                for part in parts
                if isinstance(part, dict)
                for text in [part.get("text")]
                if isinstance(text, str) and text
            ]
            if texts:
                return "".join(texts)
        return None

    @staticmethod
    def _extract_finish_reasons(response_body: dict[str, Any]) -> tuple[str, ...]:
        candidates = response_body.get("candidates")
        if not isinstance(candidates, list):
            return ()
        reasons: list[str] = []
        for candidate in candidates:
            if not isinstance(candidate, dict):
                continue
            reason = candidate.get("finishReason")
            if isinstance(reason, str) and reason.strip():
                reasons.append(reason.strip())
        return tuple(reasons)

    async def _trace_batch_results(
        self,
        *,
        results: dict[str, BatchResult],
        request_lookup: dict[str, BatchRequest],
        batch_job_name: str,
    ) -> None:
        """Best-effort: record a trace entry for each batch result item."""
        if self._trace_sink is None:
            return
        try:
            # Build a reverse lookup: custom_id -> BatchRequest
            cid_to_request: dict[str, BatchRequest] = {}
            for req in request_lookup.values():
                cid_to_request[req.custom_id] = req

            trace_group_id = uuid.uuid4().hex
            for custom_id, result in results.items():
                req = cid_to_request.get(custom_id)
                try:
                    parsed_dict = None
                    if result.parsed is not None and hasattr(result.parsed, "model_dump"):
                        parsed_dict = result.parsed.model_dump()
                    trace_id = await self._trace_sink.record_batch_item(
                        provider="google",
                        model=req.model if req else self._model,
                        schema_name=req.schema.__name__ if req else "",
                        custom_id=custom_id,
                        batch_job_name=batch_job_name,
                        trace_group_id=trace_group_id,
                        system_prompt=req.system_prompt if req else "",
                        user_prompt=req.user_prompt if req else "",
                        provider_payload=result.request_payload,
                        response_payload=result.response_payload,
                        output_text=result.raw_content,
                        parsed_output=parsed_dict,
                        error=result.error,
                    )
                    result.trace_id = trace_id or ""
                except Exception:
                    LOGGER.debug(
                        "Failed to record batch item trace custom_id=%s",
                        custom_id,
                        exc_info=True,
                    )
        except Exception:
            LOGGER.debug("Failed to set up batch trace recording", exc_info=True)

    def _merge_token_usage(self, totals: LLMTokenUsageTotals) -> None:
        self._token_usage_totals.batch_jobs += 1
        self._token_usage_totals.requests_with_usage += totals.requests_with_usage
        self._token_usage_totals.input_tokens += totals.input_tokens
        self._token_usage_totals.output_tokens += totals.output_tokens
        self._token_usage_totals.total_tokens += totals.total_tokens
        self._token_usage_totals.cached_input_tokens += totals.cached_input_tokens
        self._token_usage_totals.reasoning_output_tokens += totals.reasoning_output_tokens
