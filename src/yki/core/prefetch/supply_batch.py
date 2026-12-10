"""Single-submit batch generation for stable supply-card work."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol

from yki.core.prefetch.supply_executor import (
    GeneratedSupplyUnit,
    assert_stage_execution_identity,
    prompt_checkpoint_identity_matches,
)
from yki.core.prefetch.supply_work import (
    CardFinalizationResult,
    CardGenerationResult,
    CardValidationResult,
    SupplyCardExecutor,
    SupplyWorkRetryLater,
)
from yki.db.service_repo import ServiceRepo, _utcnow
from yki.db.types import SupplyCardWorkRecord
from yki.llm.prompt_spec import LEARNING_UNIT_GENERATION, get_prompt_spec


class SupplyBatchTerminalError(RuntimeError):
    """The recorded provider job is terminal and cannot yield usable output."""


@dataclass(frozen=True)
class PreparedSupplyBatch:
    input_gcs_uri: str
    output_gcs_prefix: str
    request_count: int


BatchSubmittedHook = Callable[[str], Awaitable[None]]


class SupplyBatchTransport(Protocol):
    async def prepare(self, work: SupplyCardWorkRecord) -> PreparedSupplyBatch: ...

    async def submit(
        self,
        prepared: PreparedSupplyBatch,
        *,
        on_submitted: BatchSubmittedHook,
    ) -> str: ...

    async def resume(
        self,
        *,
        vertex_job_name: str,
        input_gcs_uri: str,
        output_gcs_prefix: str,
        work: SupplyCardWorkRecord,
    ) -> GeneratedSupplyUnit: ...


class StableBatchGenerationCoordinator:
    """Persist provider identity before polling and never re-submit a known job."""

    def __init__(
        self,
        *,
        store: ServiceRepo,
        transport: SupplyBatchTransport,
        provider: str = "google",
    ) -> None:
        self._store = store
        self._transport = transport
        self._provider = provider

    async def execute_generate(self, work: SupplyCardWorkRecord) -> CardGenerationResult:
        if work.owner_run_id is None:
            return CardGenerationResult(error="batch work requires an owner run")
        stage_key = f"supply_card:{work.id}:generate"
        call = await self._store.get_stage_call(
            run_id=work.owner_run_id,
            stage_key=stage_key,
            attempt_no=work.attempt_no,
        )
        prompt_spec = get_prompt_spec(LEARNING_UNIT_GENERATION)
        if call is not None and not prompt_checkpoint_identity_matches(
            call,
            schema_name="LearningUnitOutput",
            prompt_spec=prompt_spec,
        ):
            return CardGenerationResult(
                error=(
                    f"stale prompt checkpoint for {stage_key!r}; "
                    "fresh service data is required for the active PromptSpec"
                )
            )
        if call is not None and call.status == "succeeded":
            return CardGenerationResult()
        if call is not None:
            try:
                assert_stage_execution_identity(
                    call,
                    provider=self._provider,
                    requested_transport="batch",
                )
            except RuntimeError as exc:
                return CardGenerationResult(error=str(exc))

        if call is None:
            call_id = await self._store.create_stage_call(
                run_id=work.owner_run_id,
                card_work_id=work.id,
                stage_key=stage_key,
                attempt_no=work.attempt_no,
                provider=self._provider,
                requested_transport="batch",
                actual_transport="batch",
                schema_name="LearningUnitOutput",
                prompt_task_id=prompt_spec.task_id,
                prompt_version=prompt_spec.semantic_version,
                prompt_fingerprint=prompt_spec.fingerprint,
                schema_hash=prompt_spec.schema_hash,
                custom_id=work.custom_id,
                request_keys_json=self._request_keys(work),
                status="running",
            )
            call = await self._store.get_stage_call(
                run_id=work.owner_run_id,
                stage_key=stage_key,
                attempt_no=work.attempt_no,
            )
            assert call is not None and call.id == call_id

        job = (
            await self._store.get_batch_job(call.batch_job_id)
            if call.batch_job_id is not None
            else None
        )
        if job is None:
            prepared = await self._transport.prepare(work)
            job_id = await self._store.create_batch_job(
                run_id=work.owner_run_id,
                card_work_id=work.id,
                stage_key=stage_key,
                input_gcs_uri=prepared.input_gcs_uri,
                output_gcs_prefix=prepared.output_gcs_prefix,
                request_count=prepared.request_count,
                status="submitting",
            )
            await self._store.update_stage_call(
                call.id,
                batch_job_id=job_id,
                request_keys_json=self._request_keys(work),
            )
            registered = False

            async def on_submitted(vertex_job_name: str) -> None:
                nonlocal registered
                await self._store.update_batch_job(
                    job_id,
                    vertex_job_name=vertex_job_name,
                    status="submitted",
                )
                await self._store.update_stage_call(
                    call.id,
                    request_keys_json=self._request_keys(work, vertex_job_name=vertex_job_name),
                )
                registered = True

            try:
                returned_name = await self._transport.submit(
                    prepared,
                    on_submitted=on_submitted,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                persisted = await self._store.get_batch_job(job_id)
                if persisted is not None and persisted.vertex_job_name:
                    raise SupplyWorkRetryLater(
                        "provider submit returned after durable registration"
                    ) from exc
                await self._store.update_batch_job(
                    job_id,
                    status="submit_failed",
                    error_text=f"{type(exc).__name__}: {exc}"[:500],
                    finished_at=_utcnow(),
                )
                await self._store.update_stage_call(
                    call.id,
                    status="failed",
                    error_text=f"{type(exc).__name__}: {exc}"[:500],
                    finished_at=_utcnow(),
                )
                raise
            if not registered:
                await on_submitted(returned_name)
            job = await self._store.get_batch_job(job_id)
            assert job is not None

        if not job.vertex_job_name:
            await self._store.update_batch_job(
                job.id,
                status="submit_failed",
                error_text="submitting row has no recorded provider job identity",
                finished_at=_utcnow(),
            )
            await self._store.update_stage_call(
                call.id,
                status="failed",
                error_text="recorded batch job identity is missing",
                finished_at=_utcnow(),
            )
            return CardGenerationResult(error="recorded batch job identity is missing")

        try:
            generated = await self._transport.resume(
                vertex_job_name=job.vertex_job_name,
                input_gcs_uri=job.input_gcs_uri,
                output_gcs_prefix=job.output_gcs_prefix,
                work=work,
            )
        except SupplyBatchTerminalError as exc:
            await self._store.update_batch_job(
                job.id,
                status="failed",
                error_text=str(exc)[:500],
                finished_at=_utcnow(),
            )
            await self._store.update_stage_call(
                call.id,
                status="failed",
                error_text=str(exc)[:500],
                finished_at=_utcnow(),
            )
            return CardGenerationResult(error=str(exc))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            await self._store.update_batch_job(
                job.id,
                status="submitted",
                error_text=f"{type(exc).__name__}: {exc}"[:500],
            )
            raise SupplyWorkRetryLater(
                f"recorded provider job remains recoverable: {job.vertex_job_name}"
            ) from exc

        checkpoint = generated.unit.model_dump_json()
        await self._store.update_batch_job(
            job.id,
            status="completed",
            error_text="",
            finished_at=_utcnow(),
        )
        await self._store.update_stage_call(
            call.id,
            status="succeeded",
            actual_transport=generated.actual_transport,
            trace_id=generated.trace_id,
            checkpoint_json=checkpoint,
            error_text="",
            finished_at=_utcnow(),
        )
        return CardGenerationResult()

    @staticmethod
    def _request_keys(work: SupplyCardWorkRecord, *, vertex_job_name: str = "") -> str:
        return json.dumps(
            {
                "custom_ids": [work.custom_id],
                "request_fingerprints": [work.request_fingerprint],
                "vertex_job_name": vertex_job_name,
                "work_ids": [work.id],
            },
            sort_keys=True,
        )


class BatchBackedSupplyExecutor:
    """Use batch only for generation; validation/finalization stay equivalent."""

    def __init__(
        self,
        *,
        batch: StableBatchGenerationCoordinator,
        downstream: SupplyCardExecutor,
    ) -> None:
        self._batch = batch
        self._downstream = downstream

    async def recover_ready_card_version(self, work: SupplyCardWorkRecord) -> int | None:
        return await self._downstream.recover_ready_card_version(work)

    async def execute_generate(self, work: SupplyCardWorkRecord) -> CardGenerationResult:
        return await self._batch.execute_generate(work)

    async def execute_validate(self, work: SupplyCardWorkRecord) -> CardValidationResult:
        return await self._downstream.execute_validate(work)

    async def execute_finalize(self, work: SupplyCardWorkRecord) -> CardFinalizationResult:
        return await self._downstream.execute_finalize(work)
