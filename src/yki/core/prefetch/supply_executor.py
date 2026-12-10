"""Stable sequential executor with durable structured stage checkpoints."""

from __future__ import annotations

import inspect
import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal, Protocol

from yki.core.models import InventoryCardContent
from yki.core.prefetch.models import SupplyTarget
from yki.core.prefetch.observability import compact_log_text, emit_event
from yki.core.prefetch.supply_work import (
    CardFinalizationResult,
    CardGenerationResult,
    CardValidationResult,
    PrerequisiteExecutionResult,
    SupplyWorkRetryLater,
)
from yki.db.service_repo import PrefetchStageCallRow, ServiceRepo, _utcnow
from yki.db.shared_inventory_repo import SharedInventoryRepo
from yki.db.types import SupplyCardWorkRecord, SupplyPrerequisiteWorkRecord
from yki.llm.json_validation import validate_json_strict
from yki.llm.prompt_spec import (
    LEARNING_UNIT_GENERATION,
    LEARNING_UNIT_VALIDATION,
    PromptSpec,
    get_prompt_spec,
)
from yki.llm.schemas import LearningUnitOutput
from yki.llm.trace_sink import LLMTraceSink


LOGGER = logging.getLogger(__name__)


def prompt_checkpoint_identity_matches(
    call: PrefetchStageCallRow,
    *,
    schema_name: str,
    prompt_spec: PromptSpec,
) -> bool:
    """Return whether a durable stage belongs to the complete active PromptSpec."""
    return (
        call.schema_name,
        call.prompt_task_id,
        call.prompt_version,
        call.prompt_fingerprint,
        call.schema_hash,
    ) == (
        schema_name,
        prompt_spec.task_id,
        prompt_spec.semantic_version,
        prompt_spec.fingerprint,
        prompt_spec.schema_hash,
    )


def assert_stage_execution_identity(
    call: PrefetchStageCallRow,
    *,
    provider: str,
    requested_transport: str,
) -> None:
    """Reject cross-provider/transport reruns without blocking checkpoint replay."""
    if call.status == "succeeded":
        return
    persisted = (call.provider, call.requested_transport)
    active = (provider, requested_transport)
    if persisted != active:
        raise RuntimeError(
            f"stale execution identity for {call.stage_key!r}; "
            f"persisted provider/transport={persisted!r}, active={active!r}; "
            "fresh service data is required before provider I/O"
        )


@dataclass(frozen=True)
class GeneratedSupplyUnit:
    unit: LearningUnitOutput
    trace_id: str = ""
    actual_transport: str = "online"


@dataclass(frozen=True)
class GeneratedSupplyValidation:
    issues: tuple[str, ...]
    trace_id: str = ""
    actual_transport: str = "online"
    evaluation_source: Literal["structural", "llm"] = "structural"


class SupplyUnitGenerator(Protocol):
    async def __call__(
        self, target: SupplyTarget, work: SupplyCardWorkRecord
    ) -> GeneratedSupplyUnit: ...


class SupplyUnitValidator(Protocol):
    async def __call__(
        self,
        target: SupplyTarget,
        unit: LearningUnitOutput,
        work: SupplyCardWorkRecord,
    ) -> list[str] | GeneratedSupplyValidation: ...


FinalizationHook = Callable[[str, SupplyCardWorkRecord], Awaitable[None] | None]


@dataclass(frozen=True)
class GeneratedPrerequisite:
    checkpoint: dict[str, object]
    trace_id: str = ""
    actual_transport: str = "online"


class PrerequisiteGenerator(Protocol):
    async def __call__(self, work: SupplyPrerequisiteWorkRecord) -> GeneratedPrerequisite: ...


class StablePrerequisiteCheckpointExecutor:
    """Persist signed prerequisite output without retaining raw provider payloads."""

    def __init__(
        self,
        *,
        store: ServiceRepo,
        generator: PrerequisiteGenerator,
        provider: str,
    ) -> None:
        self._store = store
        self._generator = generator
        self._provider = provider

    async def execute_prerequisite(
        self, work: SupplyPrerequisiteWorkRecord
    ) -> PrerequisiteExecutionResult:
        if work.owner_run_id is None:
            return PrerequisiteExecutionResult(error="prerequisite work requires an owner run")
        stage_key = f"supply_prerequisite:{work.id}:resolve"
        call = await self._store.get_stage_call(
            run_id=work.owner_run_id,
            stage_key=stage_key,
            attempt_no=1,
        )
        if call is not None and call.status == "succeeded":
            return PrerequisiteExecutionResult(checkpoint_json=call.checkpoint_json)
        if call is not None:
            assert_stage_execution_identity(
                call,
                provider=self._provider,
                requested_transport="online",
            )
        if call is not None and call.batch_job_id is not None:
            raise SupplyWorkRetryLater("recorded prerequisite batch requires recovery")
        if call is None:
            call_id = await self._store.create_stage_call(
                run_id=work.owner_run_id,
                prerequisite_work_id=work.id,
                stage_key=stage_key,
                attempt_no=1,
                provider=self._provider,
                requested_transport="online",
                actual_transport="online",
                schema_name="SupplyPrerequisiteCheckpoint",
                status="running",
            )
        else:
            call_id = call.id
            await self._store.update_stage_call(
                call_id,
                status="running",
                error_text="",
                clear_finished_at=True,
            )
        try:
            generated = await self._generator(work)
        except BaseException as exc:
            if isinstance(exc, Exception) and not isinstance(exc, SupplyWorkRetryLater):
                await self._store.update_stage_call(
                    call_id,
                    status="failed",
                    error_text=f"{type(exc).__name__}: {exc}"[:500],
                    finished_at=_utcnow(),
                )
            raise
        checkpoint = json.dumps(
            generated.checkpoint,
            ensure_ascii=False,
            sort_keys=True,
        )
        await self._store.update_stage_call(
            call_id,
            status="succeeded",
            actual_transport=generated.actual_transport,
            trace_id=generated.trace_id,
            checkpoint_json=checkpoint,
            error_text="",
            finished_at=_utcnow(),
        )
        return PrerequisiteExecutionResult(checkpoint_json=checkpoint)


class StableSequentialSupplyExecutor:
    """Execute one stable card work item and persist replayable stage outputs."""

    def __init__(
        self,
        *,
        store: ServiceRepo,
        shared: SharedInventoryRepo,
        generator: SupplyUnitGenerator,
        validator: SupplyUnitValidator,
        provider: str,
        finalization_hook: FinalizationHook | None = None,
    ) -> None:
        self._store = store
        self._shared = shared
        self._generator = generator
        self._validator = validator
        self._provider = provider
        self._finalization_hook = finalization_hook

    async def recover_ready_card_version(self, work: SupplyCardWorkRecord) -> int | None:
        source = await self._shared.get_source_work_card_version(
            learning_item_id=work.learning_item_id,
            source_work_id=work.id,
        )
        if source is None:
            return None
        version_id, state = source
        if state == "candidate":
            await self._shared.activate_candidate_card_version(version_id)
        elif state != "active":
            raise RuntimeError(f"work-owned card version is not recoverable: {state}")
        target = await self._target(work)
        if target.is_anchor:
            await self._publish_anchor(target)
        return version_id

    async def execute_generate(self, work: SupplyCardWorkRecord) -> CardGenerationResult:
        target = await self._target(work)

        async def produce() -> tuple[dict[str, object], str, str]:
            generated = await self._generator(target, work)
            return (
                generated.unit.model_dump(mode="json"),
                generated.trace_id,
                generated.actual_transport,
            )

        try:
            await self._checkpoint(
                work=work,
                suffix="generate",
                schema_name="LearningUnitOutput",
                producer=produce,
            )
        except SupplyWorkRetryLater:
            raise
        except Exception as exc:
            return CardGenerationResult(error=f"{type(exc).__name__}: {exc}")
        return CardGenerationResult()

    async def execute_validate(self, work: SupplyCardWorkRecord) -> CardValidationResult:
        target = await self._target(work)
        unit = await self._generated_unit(work)

        async def produce() -> tuple[dict[str, object], str, str]:
            validation = await self._validator(target, unit, work)
            if isinstance(validation, GeneratedSupplyValidation):
                issues = list(validation.issues)
                trace_id = validation.trace_id
                actual_transport = validation.actual_transport
                evaluation_source = validation.evaluation_source
            else:
                issues = list(validation)
                trace_id = ""
                actual_transport = "online"
                evaluation_source = "structural"
            return (
                {
                    "accepted": not issues,
                    "evaluation_source": evaluation_source,
                    "issues": list(issues),
                },
                trace_id,
                actual_transport,
            )

        try:
            payload = await self._checkpoint(
                work=work,
                suffix="validate",
                schema_name="SupplyValidationResult",
                producer=produce,
            )
        except SupplyWorkRetryLater:
            raise
        except Exception as exc:
            return CardValidationResult(error=f"{type(exc).__name__}: {exc}")
        issues = payload.get("issues", [])
        if not isinstance(issues, list):
            return CardValidationResult(error="validation checkpoint issues are invalid")
        normalized = [str(issue) for issue in issues]
        evaluation_source = payload.get("evaluation_source")
        if evaluation_source not in {"structural", "llm"}:
            return CardValidationResult(error="validation checkpoint source is invalid")
        validation_call = await self._store.get_stage_call(
            run_id=self._run_id(work),
            stage_key=self._stage_key(work, "validate"),
            attempt_no=work.attempt_no,
        )
        if validation_call is not None:
            await self._store.create_flow_event(
                run_id=self._run_id(work),
                scope_kind="stage_call",
                scope_id=validation_call.id,
                stage_call_id=validation_call.id,
                card_work_id=work.id,
                stage_key=validation_call.stage_key,
                attempt_no=work.attempt_no,
                generation_attempt=work.attempt_no,
                event_kind=(
                    "quality_llm_reject"
                    if normalized and evaluation_source == "llm"
                    else "quality_structural_reject"
                    if normalized
                    else "quality_accepted"
                ),
                issues_json=json.dumps(normalized, ensure_ascii=False),
                trace_id=validation_call.trace_id,
            )
        return CardValidationResult(
            accepted=bool(payload.get("accepted")) and not normalized,
            quality_issues_json=json.dumps(normalized, ensure_ascii=False),
        )

    async def execute_finalize(self, work: SupplyCardWorkRecord) -> CardFinalizationResult:
        try:
            target = await self._target(work)
            unit = await self._generated_unit(work)
            self._validate_card_work_identity(target, unit)
            candidate_id = await self._shared.save_candidate_card_version(
                learning_item_id=work.learning_item_id,
                source_work_id=work.id,
                content=self._content(unit),
                quality={"validated": True},
                provenance={
                    "supply_work_id": work.id,
                    "content_policy_version": work.content_policy_version,
                    "projection_signature": work.projection_signature,
                    **await self._prompt_provenance(work),
                },
            )
            await self._hook("candidate_saved", work)
            await self._shared.activate_candidate_card_version(candidate_id)
            await self._hook("content_activated", work)
            if target.is_anchor:
                await self._publish_anchor(target)
                await self._hook("anchor_published", work)
            return CardFinalizationResult(card_version_id=candidate_id)
        except Exception as exc:
            return CardFinalizationResult(error=f"{type(exc).__name__}: {exc}")

    async def _target(self, work: SupplyCardWorkRecord) -> SupplyTarget:
        return await self._shared.hydrate_supply_target(
            pair_id=work.pair_id,
            pair_lemma_id=work.pair_lemma_id,
            lexeme_id=work.lexeme_id,
            lexeme_form_id=work.lexeme_form_id,
            learning_item_id=work.learning_item_id,
            lane=work.lane,
            pair_rank=work.pair_rank,
            content_policy_version=work.content_policy_version,
            projection_signature=work.projection_signature,
        )

    async def _generated_unit(self, work: SupplyCardWorkRecord) -> LearningUnitOutput:
        call = await self._store.get_stage_call(
            run_id=self._run_id(work),
            stage_key=self._stage_key(work, "generate"),
            attempt_no=work.attempt_no,
        )
        if call is None or call.status != "succeeded" or not call.checkpoint_json:
            raise SupplyWorkRetryLater("generated checkpoint is not durable yet")
        if not prompt_checkpoint_identity_matches(
            call,
            schema_name="LearningUnitOutput",
            prompt_spec=get_prompt_spec(LEARNING_UNIT_GENERATION),
        ):
            raise RuntimeError("generated checkpoint has stale PromptSpec identity")
        return validate_json_strict(LearningUnitOutput, call.checkpoint_json)

    async def _checkpoint(
        self,
        *,
        work: SupplyCardWorkRecord,
        suffix: str,
        schema_name: str,
        producer: Callable[[], Awaitable[tuple[dict[str, object], str, str]]],
    ) -> dict[str, object]:
        run_id = self._run_id(work)
        stage_key = self._stage_key(work, suffix)
        existing = await self._store.get_stage_call(
            run_id=run_id,
            stage_key=stage_key,
            attempt_no=work.attempt_no,
        )
        prompt_spec = self._prompt_spec_for_suffix(suffix)
        if existing is not None and not prompt_checkpoint_identity_matches(
            existing,
            schema_name=schema_name,
            prompt_spec=prompt_spec,
        ):
            raise RuntimeError(
                f"stale prompt checkpoint for {stage_key!r}; "
                "fresh service data is required for the active PromptSpec"
            )
        if existing is not None and existing.status == "succeeded":
            await self._store.create_flow_event(
                run_id=run_id,
                scope_kind="stage_call",
                scope_id=existing.id,
                stage_call_id=existing.id,
                card_work_id=work.id,
                stage_key=stage_key,
                attempt_no=work.attempt_no,
                generation_attempt=work.attempt_no,
                event_kind="checkpoint_reused",
                trace_id=existing.trace_id,
            )
            payload = json.loads(existing.checkpoint_json)
            if not isinstance(payload, dict):
                raise ValueError("stage checkpoint must be a JSON object")
            return payload
        if existing is not None:
            assert_stage_execution_identity(
                existing,
                provider=self._provider,
                requested_transport="online",
            )
        if existing is not None and existing.batch_job_id is not None:
            raise SupplyWorkRetryLater("recorded batch stage requires batch recovery")
        if existing is None:
            stage_call_id = await self._store.create_stage_call(
                run_id=run_id,
                card_work_id=work.id,
                stage_key=stage_key,
                attempt_no=work.attempt_no,
                provider=self._provider,
                requested_transport="online",
                actual_transport="online",
                schema_name=schema_name,
                prompt_task_id=prompt_spec.task_id,
                prompt_version=prompt_spec.semantic_version,
                prompt_fingerprint=prompt_spec.fingerprint,
                schema_hash=prompt_spec.schema_hash,
                custom_id=work.custom_id,
                status="running",
            )
        else:
            stage_call_id = existing.id
            await self._store.update_stage_call(
                stage_call_id,
                status="running",
                error_text="",
                clear_finished_at=True,
            )
        await self._store.create_flow_event(
            run_id=run_id,
            scope_kind="stage_call",
            scope_id=stage_call_id,
            stage_call_id=stage_call_id,
            card_work_id=work.id,
            stage_key=stage_key,
            attempt_no=work.attempt_no,
            generation_attempt=work.attempt_no,
            event_kind="state_transition",
            state_from="pending",
            state_to="running",
        )
        LLMTraceSink.clear_last_trace_id()
        try:
            payload, trace_id, actual_transport = await producer()
        except SupplyWorkRetryLater as exc:
            emit_event(
                LOGGER,
                "supply_stage_problem",
                run_id=run_id,
                card_work_id=work.id,
                stage_call_id=stage_call_id,
                stage=stage_key,
                stage_attempt=work.attempt_no,
                schema_name=schema_name,
                provider=self._provider,
                transport="online",
                outcome="deferred",
                trace_id=LLMTraceSink.last_trace_id(),
                retry_reason=compact_log_text(str(exc)),
            )
            raise
        except Exception as exc:
            trace_id = LLMTraceSink.last_trace_id()
            error_text = compact_log_text(f"{type(exc).__name__}: {exc}")
            await self._store.update_stage_call(
                stage_call_id,
                status="failed",
                trace_id=trace_id,
                error_text=error_text,
                finished_at=_utcnow(),
            )
            await self._store.create_flow_event(
                run_id=run_id,
                scope_kind="stage_call",
                scope_id=stage_call_id,
                stage_call_id=stage_call_id,
                card_work_id=work.id,
                stage_key=stage_key,
                attempt_no=work.attempt_no,
                generation_attempt=work.attempt_no,
                event_kind="stage_call_error",
                state_from="running",
                state_to="failed",
                message=error_text,
                trace_id=trace_id,
            )
            emit_event(
                LOGGER,
                "supply_stage_problem",
                run_id=run_id,
                card_work_id=work.id,
                stage_call_id=stage_call_id,
                stage=stage_key,
                stage_attempt=work.attempt_no,
                schema_name=schema_name,
                provider=self._provider,
                transport="online",
                outcome="failed",
                trace_id=trace_id,
                error_type=type(exc).__name__,
                error_text=error_text,
            )
            raise
        checkpoint = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        await self._store.update_stage_call(
            stage_call_id,
            status="succeeded",
            actual_transport=actual_transport,
            trace_id=trace_id,
            checkpoint_json=checkpoint,
            error_text="",
            finished_at=_utcnow(),
        )
        await self._store.create_flow_event(
            run_id=run_id,
            scope_kind="stage_call",
            scope_id=stage_call_id,
            stage_call_id=stage_call_id,
            card_work_id=work.id,
            stage_key=stage_key,
            attempt_no=work.attempt_no,
            generation_attempt=work.attempt_no,
            event_kind="state_transition",
            state_from="running",
            state_to="succeeded",
            trace_id=trace_id,
        )
        return payload

    async def _publish_anchor(self, target: SupplyTarget) -> None:
        await self._shared.publish_prepared_pair_lemma(
            pair_lemma_id=target.pair_lemma_id,
            anchor_lexeme_form_id=target.lexeme_form_id,
            catalog_content_signature=target.catalog_content_signature,
            projection_signature=target.projection_signature,
            ranking_policy_version=target.ranking_policy_version,
        )

    async def _hook(self, step: str, work: SupplyCardWorkRecord) -> None:
        if self._finalization_hook is None:
            return
        outcome = self._finalization_hook(step, work)
        if inspect.isawaitable(outcome):
            await outcome

    @staticmethod
    def _content(unit: LearningUnitOutput) -> InventoryCardContent:
        return InventoryCardContent(
            phrase_fi=unit.target_phrase_fi,
            phrase_ru=unit.target_phrase_ru,
            grammar_note_standard=unit.grammar_note_standard,
            grammar_note_advanced=unit.grammar_note_advanced,
            dialogue_fi=unit.dialogue_fi,
            dialogue_ru=unit.dialogue_ru,
            exercise_type=unit.exercise_type,
            exercise_prompt=unit.exercise_prompt,
            correct_answer=unit.correct_answer,
            hints=tuple(unit.hints),
        )

    @staticmethod
    def _validate_card_work_identity(target: SupplyTarget, unit: LearningUnitOutput) -> None:
        """Reject provider drift at the last boundary before version persistence."""
        mismatches = []
        if unit.target_lemma != target.lemma:
            mismatches.append("target_lemma")
        if unit.target_form_fi != target.target_form_fi:
            mismatches.append("target_form_fi")
        if unit.form_focus != target.form_focus:
            mismatches.append("form_focus")
        if mismatches:
            raise ValueError("immutable supply target mismatch: " + ", ".join(mismatches))

    @staticmethod
    def _run_id(work: SupplyCardWorkRecord) -> int:
        if work.owner_run_id is None:
            raise ValueError("checkpointed supply card work requires an owner run")
        return work.owner_run_id

    @staticmethod
    def _stage_key(work: SupplyCardWorkRecord, suffix: str) -> str:
        return f"supply_card:{work.id}:{suffix}"

    @staticmethod
    def _prompt_spec_for_suffix(suffix: str) -> PromptSpec:
        if suffix == "generate":
            return get_prompt_spec(LEARNING_UNIT_GENERATION)
        if suffix == "validate":
            return get_prompt_spec(LEARNING_UNIT_VALIDATION)
        raise ValueError(f"unknown prompt-backed supply stage suffix: {suffix!r}")

    async def _prompt_provenance(self, work: SupplyCardWorkRecord) -> dict[str, str]:
        values: dict[str, str] = {}
        for suffix, key in (
            ("generate", "generation_prompt_fingerprint"),
            ("validate", "validation_prompt_fingerprint"),
        ):
            stage = await self._store.get_stage_call(
                run_id=self._run_id(work),
                stage_key=self._stage_key(work, suffix),
                attempt_no=work.attempt_no,
            )
            spec = self._prompt_spec_for_suffix(suffix)
            schema_name = (
                "LearningUnitOutput" if suffix == "generate" else "SupplyValidationResult"
            )
            if stage is None or not prompt_checkpoint_identity_matches(
                stage,
                schema_name=schema_name,
                prompt_spec=spec,
            ):
                raise RuntimeError(f"missing active PromptSpec identity for {suffix} stage")
            values[key] = stage.prompt_fingerprint
        return values
