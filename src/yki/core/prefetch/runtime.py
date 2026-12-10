"""Production adapters from stable supply candidates to provider-backed work."""

from __future__ import annotations

import json
import hashlib
import logging
import unicodedata
import uuid
from collections.abc import Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone

from pydantic import BaseModel

from yki.core.corpus_profiles import default_corpus_profiles_for_mode
from yki.core.lemma_form_catalog import CatalogLemmaTypeProjection, LemmaFormCatalog
from yki.core.morphology import validate_consonant_gradation_policy
from yki.core.models import Mode
from yki.core.prefetch.form_frequency import (
    FormComponentInput,
    FormCurriculumPublisher,
    FormFrequencyEvidenceService,
    RealizedFormInput,
    ResolvedSlotInput,
)
from yki.core.prefetch.models import SupplyTarget
from yki.core.prefetch.observability import compact_log_text, emit_event
from yki.core.prefetch.supply_batch import (
    BatchBackedSupplyExecutor,
    PreparedSupplyBatch,
    StableBatchGenerationCoordinator,
    SupplyBatchTerminalError,
)
from yki.core.prefetch.supply_executor import (
    FinalizationHook,
    GeneratedSupplyUnit,
    GeneratedSupplyValidation,
    StableSequentialSupplyExecutor,
    assert_stage_execution_identity,
)
from yki.core.prefetch.supply_planner import SupplyWorkCandidate
from yki.core.prefetch.supply_work import (
    SupplyCardResult,
    SupplyCardWorkDriver,
    SupplyRunLease,
    SupplyWorkRetryLater,
)
from yki.core.themes import ThemeCatalog, Topic
from yki.core.unit_quality import collect_unit_quality_issues
from yki.db.service_repo import ServiceRepo, WorkAcquireDisposition, _utcnow
from yki.db.shared_inventory_repo import SharedInventoryRepo
from yki.db.types import SupplyCardWorkRecord
from yki.defaults import (
    DEFAULT_CONTENT_POLICY_VERSION,
    DEFAULT_SUPPLY_FAILURE_BACKOFF_SEC,
)
from yki.korp.client import KorpClient
from yki.llm.batch_collector import (
    BatchLLMCollector,
    BatchRequest,
    BatchTerminalError,
    PreparedBatch,
)
from yki.llm.client import (
    LLMBatchProviderError,
    LLMBatchOutputUnparseableError,
    LLMClient,
    LLMTokenLimitError,
    LLM_TRANSPORT_ONLINE,
)
from yki.llm.json_validation import validate_json_strict
from yki.llm.prompts import (
    LEMMA_FORMS_GENERATION_SYSTEM_PROMPT,
    LEMMA_FORMS_VALIDATION_SYSTEM_PROMPT,
    LEMMA_TYPE_SYSTEM_PROMPT,
    LEARNING_UNIT_SYSTEM_PROMPT,
    TOPIC_SEEDS_SYSTEM_PROMPT,
    UNIT_VALIDATION_SYSTEM_PROMPT,
    build_generate_unit_user_prompt,
    build_lemma_forms_user_prompt,
    build_lemma_forms_validate_user_prompt,
    build_lemma_type_user_prompt,
    build_topic_seeds_user_prompt,
    build_validate_unit_user_prompt,
)
from yki.llm.prompt_spec import (
    LEARNING_UNIT_GENERATION,
    LEARNING_UNIT_VALIDATION,
    LEMMA_FORMS_GENERATION,
    LEMMA_FORMS_VALIDATION,
    LEMMA_TYPE_RESOLUTION,
    TOPIC_SEED_GENERATION,
    PromptSpec,
    get_prompt_spec,
)
from yki.llm.schemas import (
    LearningUnitOutput,
    LemmaFormsOutput,
    LemmaTypeOutput,
    LexicalCandidate,
    LexicalPartOfSpeech,
    LexicalRegister,
    TopicSeedsOutput,
    UnitValidationOutput,
)
from yki.llm.trace_sink import LLMTraceSink, bind_trace_context
from yki.llm.thread_scope import LLMThreadScope

TOPIC_EXPANSION_COUNT = 16
TOPIC_EXISTING_LEMMA_PROMPT_LIMIT = 512
LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class RuntimeSupplyTuning:
    provider: str
    effort: str
    topic_seeds_effort: str
    unit_max_tokens: int
    topic_seeds_max_tokens: int
    lemma_type_max_tokens: int
    lemma_forms_max_tokens: int


class GoogleSupplyBatchTransport:
    """One-card Vertex transport with durable job identity owned by service DB."""

    def __init__(
        self,
        *,
        collector: BatchLLMCollector,
        llm: object,
        generator: RuntimeSupplyContentGenerator,
        effort: str,
        max_tokens: int,
    ) -> None:
        self._collector = collector
        self._llm = llm
        self._generator = generator
        self._effort = effort
        self._max_tokens = max_tokens
        self._prepared: dict[str, PreparedBatch] = {}

    async def prepare(self, work: SupplyCardWorkRecord) -> PreparedSupplyBatch:
        system_prompt, user_prompt = await self._generator.build_prompt(work)
        get_prompt_spec(LEARNING_UNIT_GENERATION).assert_call_contract(
            system_prompt=system_prompt,
            rendered_request=user_prompt,
            schema=LearningUnitOutput,
        )
        request = BatchRequest(
            custom_id=work.custom_id,
            model=self._collector.model,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            schema=LearningUnitOutput,
            max_tokens=self._max_tokens,
            reasoning_effort=self._effort,
        )
        with self._trace_context(work):
            prepared = await self._collector.prepare_and_upload([request])
        self._prepared[prepared.input_gcs_uri] = prepared
        return PreparedSupplyBatch(
            input_gcs_uri=prepared.input_gcs_uri,
            output_gcs_prefix=prepared.output_gcs_prefix,
            request_count=prepared.request_count,
        )

    async def submit(self, prepared: PreparedSupplyBatch, *, on_submitted) -> str:
        stored = self._prepared.get(prepared.input_gcs_uri)
        if stored is None:
            raise RuntimeError("prepared Vertex request is not available in this process")
        job_name = await self._collector.create_vertex_job(
            stored.input_gcs_uri,
            stored.output_gcs_prefix,
        )
        await on_submitted(job_name)
        return job_name

    async def resume(
        self,
        *,
        vertex_job_name: str,
        input_gcs_uri: str,
        output_gcs_prefix: str,
        work: SupplyCardWorkRecord,
    ) -> GeneratedSupplyUnit:
        _ = (input_gcs_uri, output_gcs_prefix)
        resume = getattr(self._llm, "resume_batch_job", None)
        if resume is None:
            raise RuntimeError("Google supply transport requires resume_batch_job")
        system_prompt, user_prompt = await self._generator.build_prompt(work)
        prompt_spec = get_prompt_spec(LEARNING_UNIT_GENERATION)
        prompt_spec.assert_call_contract(
            system_prompt=system_prompt,
            rendered_request=user_prompt,
            schema=LearningUnitOutput,
        )
        try:
            with self._trace_context(work, batch_job_name=vertex_job_name):
                unit, _response_id = await resume(
                    vertex_job_name=vertex_job_name,
                    schema=LearningUnitOutput,
                    custom_ids=[work.custom_id],
                    max_tokens=self._max_tokens,
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    prompt_spec=prompt_spec,
                )
        except LLMTokenLimitError as exc:
            raise SupplyBatchTerminalError(str(exc)) from exc
        except LLMBatchProviderError as exc:
            raise SupplyBatchTerminalError(str(exc)) from exc
        except LLMBatchOutputUnparseableError as exc:
            raise SupplyBatchTerminalError(str(exc)) from exc
        except BatchTerminalError as exc:
            raise SupplyBatchTerminalError(str(exc)) from exc
        return GeneratedSupplyUnit(
            unit=unit,
            trace_id=LLMTraceSink.last_trace_id(),
            actual_transport="batch",
        )

    @staticmethod
    def _trace_context(work: SupplyCardWorkRecord, *, batch_job_name: str = ""):
        return bind_trace_context(
            workflow="shared_supply",
            run_kind="supply_round",
            run_id=work.owner_run_id,
            stage_key=f"supply_card:{work.id}:generate",
            attempt_no=work.attempt_no,
            custom_id=work.custom_id,
            batch_job_name=batch_job_name,
        )


class RuntimeSupplyContentGenerator:
    def __init__(
        self,
        *,
        llm: LLMClient,
        shared: SharedInventoryRepo,
        themes: ThemeCatalog,
        effort: str,
        max_tokens: int,
    ) -> None:
        self._llm = llm
        self._shared = shared
        self._themes = themes
        self._effort = effort
        self._max_tokens = max_tokens

    async def build_prompt(self, work: SupplyCardWorkRecord) -> tuple[str, str]:
        target = await self._shared.hydrate_supply_target(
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
        pair = await self._shared.get_learning_pair_by_id(target.pair_id)
        if pair is None:
            raise ValueError("supply target references an unknown learning pair")
        topic = self._themes.get_topic(pair.topic_id)
        if topic is None:
            raise ValueError(f"unknown theme topic '{pair.topic_id}'")
        return LEARNING_UNIT_SYSTEM_PROMPT, build_generate_unit_user_prompt(
            topic_name=topic.name_ru,
            topic_id=topic.id,
            cefr=pair.cefr_level,
            mode=pair.mode.value,
            seed_vector=topic.seed_vector or topic.seed_lemmas,
            target_lemma=target.lemma,
            required_target_form=target.target_form_fi,
            required_form_focus=target.form_focus,
            lemma_type=target.lemma_type,
            part_of_speech=target.part_of_speech,
            lexical_register=target.lexical_register,
            sense_gloss_ru=target.sense_gloss_ru,
            has_consonant_gradation=target.has_consonant_gradation,
            consonant_gradation=target.consonant_gradation,
            target_form_register=target.target_form_register,
        )

    async def __call__(
        self,
        target: SupplyTarget,
        work: SupplyCardWorkRecord,
    ) -> GeneratedSupplyUnit:
        system_prompt, user_prompt = await self.build_prompt(work)
        pair = await self._shared.get_learning_pair_by_id(target.pair_id)
        if pair is None:
            raise ValueError("supply target references an unknown learning pair")
        with bind_trace_context(
            workflow="shared_supply",
            run_kind="supply_round",
            run_id=work.owner_run_id,
            stage_key=f"supply_card:{work.id}:generate",
            attempt_no=work.attempt_no,
            custom_id=work.custom_id,
        ):
            prompt_spec = get_prompt_spec(LEARNING_UNIT_GENERATION)
            unit, _response_id = await self._llm.generate(
                system_prompt,
                user_prompt,
                LearningUnitOutput,
                max_tokens=self._max_tokens,
                effort=self._effort,
                prompt_cache_key=(
                    f"supply:unit:{prompt_spec.fingerprint}:"
                    f"{target.pair_id}:{target.learning_item_id}"
                ),
                transport=LLM_TRANSPORT_ONLINE,
                thread_scope=LLMThreadScope.shared_content(
                    topic_id=pair.topic_id,
                    cefr_level=pair.cefr_level,
                    mode=pair.mode.value,
                ),
                prompt_spec=prompt_spec,
            )
        return GeneratedSupplyUnit(
            unit=unit,
            trace_id=LLMTraceSink.last_trace_id(),
            actual_transport="online",
        )


class RuntimeSupplyValidator:
    def __init__(
        self,
        *,
        llm: LLMClient,
        shared: SharedInventoryRepo,
        themes: ThemeCatalog,
        effort: str,
        max_tokens: int,
    ) -> None:
        self._llm = llm
        self._shared = shared
        self._themes = themes
        self._effort = effort
        self._max_tokens = max_tokens

    async def __call__(self, target, unit, work) -> GeneratedSupplyValidation:
        pair = await self._shared.get_learning_pair_by_id(target.pair_id)
        topic = self._themes.get_topic(pair.topic_id) if pair is not None else None
        if pair is None or topic is None:
            return GeneratedSupplyValidation(("target pair/topic is unavailable",))
        structural = collect_unit_quality_issues(
            unit=unit,
            expected_lemma=target.lemma,
            required_form_focus=target.form_focus,
            required_target_form=target.target_form_fi,
            lemma_type=target.lemma_type,
            part_of_speech=target.part_of_speech,
            lexical_register=target.lexical_register,
            has_consonant_gradation=target.has_consonant_gradation,
            consonant_gradation=target.consonant_gradation,
            mode=pair.mode.value,
            target_form_register=target.target_form_register,
        )
        if structural:
            return GeneratedSupplyValidation(
                tuple(
                    f"{issue.field}:{issue.code}:{issue.severity}: {issue.evidence}"
                    for issue in structural
                )
            )
        prompt = build_validate_unit_user_prompt(
            mode=pair.mode.value,
            topic_name=topic.name_ru,
            topic_id=topic.id,
            cefr=pair.cefr_level,
            seed_vector=topic.seed_vector or topic.seed_lemmas,
            target_lemma=target.lemma,
            required_target_form=target.target_form_fi,
            required_form_focus=target.form_focus,
            lemma_type=target.lemma_type,
            part_of_speech=target.part_of_speech,
            lexical_register=target.lexical_register,
            sense_gloss_ru=target.sense_gloss_ru,
            has_consonant_gradation=target.has_consonant_gradation,
            consonant_gradation=target.consonant_gradation,
            target_form_register=target.target_form_register,
            candidate=unit,
        )
        with bind_trace_context(
            workflow="shared_supply",
            run_kind="supply_round",
            run_id=work.owner_run_id,
            stage_key=f"supply_card:{work.id}:validate",
            attempt_no=work.attempt_no,
            custom_id=work.custom_id,
        ):
            validation, _response_id = await self._llm.generate(
                UNIT_VALIDATION_SYSTEM_PROMPT,
                prompt,
                UnitValidationOutput,
                max_tokens=min(2048, self._max_tokens),
                effort=self._effort,
                transport=LLM_TRANSPORT_ONLINE,
                thread_scope=LLMThreadScope.shared_content(
                    topic_id=pair.topic_id,
                    cefr_level=pair.cefr_level,
                    mode=pair.mode.value,
                ),
                prompt_spec=get_prompt_spec(LEARNING_UNIT_VALIDATION),
            )
        hard_issues = tuple(
            f"{issue.field}:{issue.code}:{issue.severity}: {issue.evidence}"
            for issue in validation.issues
            if issue.severity == "hard"
        )
        if validation.is_valid:
            issues = hard_issues
        elif hard_issues:
            issues = hard_issues
        else:
            issues = ("validation: model rejected the unit without hard issue details",)
        return GeneratedSupplyValidation(
            issues=issues,
            trace_id=LLMTraceSink.last_trace_id(),
            actual_transport="online",
            evaluation_source="llm",
        )


class RuntimeSupplyAdapter:
    """Resolve metadata, reserve stable work, and drive one dispatched candidate."""

    def __init__(
        self,
        *,
        store: ServiceRepo,
        shared: SharedInventoryRepo,
        llm: LLMClient,
        themes: ThemeCatalog,
        form_catalog: LemmaFormCatalog,
        korp: KorpClient,
        tuning: RuntimeSupplyTuning,
        batch_collector: BatchLLMCollector | None = None,
        finalization_hook: FinalizationHook | None = None,
        now: Callable[[], datetime] | None = None,
        failure_backoff_sec: float = DEFAULT_SUPPLY_FAILURE_BACKOFF_SEC,
    ) -> None:
        if failure_backoff_sec <= 0:
            raise ValueError("supply failure backoff must be positive")
        self._store = store
        self._shared = shared
        self._llm = llm
        self._themes = themes
        self._form_catalog = form_catalog
        self._tuning = tuning
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._failure_backoff_sec = failure_backoff_sec
        self._lease_owner = f"runtime-supply-{uuid.uuid4().hex[:12]}"
        self._driver = SupplyCardWorkDriver(store)
        self._publisher = FormCurriculumPublisher(
            inventory=shared,
            catalog=form_catalog,
            evidence=FormFrequencyEvidenceService(korp=korp, inventory=shared),
        )
        generator = RuntimeSupplyContentGenerator(
            llm=llm,
            shared=shared,
            themes=themes,
            effort=tuning.effort,
            max_tokens=tuning.unit_max_tokens,
        )
        sequential = StableSequentialSupplyExecutor(
            store=store,
            shared=shared,
            generator=generator,
            validator=RuntimeSupplyValidator(
                llm=llm,
                shared=shared,
                themes=themes,
                effort=tuning.effort,
                max_tokens=tuning.unit_max_tokens,
            ),
            provider=tuning.provider,
            finalization_hook=finalization_hook,
        )
        if tuning.provider == "google":
            if batch_collector is None:
                raise ValueError("Google shared supply requires a batch collector")
            transport = GoogleSupplyBatchTransport(
                collector=batch_collector,
                llm=llm,
                generator=generator,
                effort=tuning.effort,
                max_tokens=tuning.unit_max_tokens,
            )
            self.card_executor = BatchBackedSupplyExecutor(
                batch=StableBatchGenerationCoordinator(store=store, transport=transport),
                downstream=sequential,
            )
        else:
            self.card_executor = sequential

    @property
    def lease_owner(self) -> str:
        return self._lease_owner

    async def __call__(self, candidate: SupplyWorkCandidate) -> SupplyCardResult | None:
        run, _created = await self._store.get_or_create_active_supply_run(
            run_kind="supply_round",
            pair_id=candidate.pair_id,
            lane=candidate.lane,
            work_key=self._run_work_key(candidate),
            stage="prepare",
            status="running",
            context_json=json.dumps(
                {
                    "candidate_key": candidate.candidate_key,
                    "learning_rank": candidate.learning_rank,
                    "action": candidate.action,
                },
                sort_keys=True,
            ),
        )
        run_lease = SupplyRunLease(
            self._store,
            run_id=run.id,
            lease_owner=f"{self._lease_owner}:run-{run.id}:{uuid.uuid4().hex[:8]}",
        )
        if not await run_lease.acquire():
            raise SupplyWorkRetryLater("stable supply run has a live foreign lease")
        try:
            await run_lease.update_run(status="running")
            try:
                target = await run_lease.guard(self._resolve_target(candidate, run.id))
            except SupplyWorkRetryLater:
                raise
            except Exception as exc:
                await run_lease.guard(self._record_anchor_prepare_failure(candidate, exc))
                raise
            ready_version = await run_lease.guard(
                self._shared.get_active_card_version_id(target.learning_item_id)
            )
            if ready_version is not None and target.is_anchor:
                await run_lease.guard(
                    self._shared.publish_prepared_pair_lemma(
                        pair_lemma_id=target.pair_lemma_id,
                        anchor_lexeme_form_id=target.lexeme_form_id,
                        catalog_content_signature=target.catalog_content_signature,
                        projection_signature=target.projection_signature,
                        ranking_policy_version=target.ranking_policy_version,
                    )
                )
            reservation = await run_lease.guard(
                self._driver.reserve(
                    owner_run_id=run.id,
                    pair_id=target.pair_id,
                    pair_lemma_id=target.pair_lemma_id,
                    lexeme_id=target.lexeme_id,
                    lexeme_form_id=target.lexeme_form_id,
                    learning_item_id=target.learning_item_id,
                    lane=target.lane,
                    pair_rank=target.pair_rank,
                    content_policy_version=target.content_policy_version,
                    projection_signature=target.projection_signature,
                    attempt_no=1,
                    lease_owner=self._lease_owner,
                    ready_card_version_id=ready_version,
                )
            )
            if reservation.row is None:
                await run_lease.update_run(stage="terminal", status="completed")
                return None
            if reservation.disposition == WorkAcquireDisposition.FOREIGN_ACTIVE.value:
                raise SupplyWorkRetryLater("stable card work has a live foreign lease")
            result = await run_lease.guard(
                self._driver.drive(
                    reservation.row.id,
                    lease_owner=self._lease_owner,
                    executor=self.card_executor,
                    ownership_granted=reservation.should_execute,
                )
            )
            run_lease.ensure_owned()
            if result.saved:
                await run_lease.update_run(stage="terminal", status="completed", error_text="")
                return await self._with_result_diagnostics(result)
            await run_lease.update_run(
                stage="terminal",
                status="failed",
                error_text=result.error_text or result.status,
            )
            retry_not_before = self._failure_not_before()
            retry_reason = (
                f"{result.status}: {result.error_text}" if result.error_text else result.status
            )
            retry_scheduled = False
            if candidate.lane == "demand":
                retry_scheduled = await run_lease.guard(
                    self._block_failed_demand(
                        candidate,
                        result,
                        not_before=retry_not_before,
                    )
                )
            elif target.is_anchor:
                pair_lemma = await run_lease.guard(
                    self._shared.get_pair_lemma(target.pair_lemma_id)
                )
                if pair_lemma is not None and pair_lemma.state == "reserved":
                    await run_lease.guard(
                        self._shared.record_reserved_pair_failure(
                            target.pair_lemma_id,
                            failure_code=result.status,
                            not_before=retry_not_before,
                        )
                    )
                    retry_scheduled = True
            return await self._with_result_diagnostics(
                result,
                retry_reason=retry_reason if retry_scheduled else "",
                retry_not_before=retry_not_before if retry_scheduled else None,
            )
        except SupplyWorkRetryLater:
            with suppress(SupplyWorkRetryLater):
                await run_lease.update_run(status="waiting_children")
            raise
        except Exception as exc:
            with suppress(SupplyWorkRetryLater):
                await run_lease.update_run(
                    stage="terminal",
                    status="failed",
                    error_text=f"{type(exc).__name__}: {exc}"[:500],
                )
            raise
        finally:
            await run_lease.close()

    async def _block_failed_demand(
        self,
        candidate: SupplyWorkCandidate,
        result: SupplyCardResult,
        *,
        not_before: datetime,
    ) -> bool:
        if candidate.learning_item_id is None:
            raise ValueError("failed demand candidate lacks learning item identity")
        not_before_iso = not_before.isoformat()
        reason = (f"{result.status}: {result.error_text}" if result.error_text else result.status)[
            :500
        ]
        for _ in range(3):
            demand = await self._store.get_form_supply_demand(
                candidate.pair_id,
                candidate.learning_item_id,
            )
            if demand is None or not demand.desired or demand.status == "satisfied":
                return False
            if await self._store.block_form_supply_demand(
                demand_id=demand.id,
                expected_version=demand.state_version,
                reason=reason,
                not_before=not_before_iso,
                now=self._now_utc().isoformat(),
            ):
                return True
        raise SupplyWorkRetryLater("failed demand backoff lost repeated state races")

    async def _record_anchor_prepare_failure(
        self,
        candidate: SupplyWorkCandidate,
        exc: Exception,
    ) -> None:
        if candidate.lane != "anchor" or candidate.learning_rank is None:
            return
        reserved = await self._shared.get_pair_lemma_by_rank(
            pair_id=candidate.pair_id,
            learning_rank=candidate.learning_rank,
        )
        if reserved is None or reserved.state != "reserved":
            return
        await self._shared.record_reserved_pair_failure(
            reserved.id,
            failure_code=f"metadata:{type(exc).__name__}",
            not_before=self._failure_not_before(),
        )

    def _failure_not_before(self) -> datetime:
        return self._now_utc() + timedelta(seconds=self._failure_backoff_sec)

    async def _with_result_diagnostics(
        self,
        result: SupplyCardResult,
        *,
        retry_reason: str = "",
        retry_not_before: datetime | None = None,
    ) -> SupplyCardResult:
        fields: dict[str, object] = {
            "retry_reason": compact_log_text(retry_reason),
            "retry_not_before": retry_not_before.isoformat() if retry_not_before else None,
            "retry_delay_seconds": self._failure_backoff_sec if retry_not_before else None,
        }
        try:
            stage_calls = await self._store.find_stage_calls_for_card_work(result.work_id)
        except Exception:
            LOGGER.warning(
                "Could not load supply result diagnostics work_id=%d",
                result.work_id,
                exc_info=True,
            )
        else:
            latest = max(stage_calls, key=lambda call: call.id, default=None)
            generation = max(
                (call for call in stage_calls if call.stage_key.endswith(":generate")),
                key=lambda call: call.id,
                default=None,
            )
            validation = max(
                (call for call in stage_calls if call.stage_key.endswith(":validate")),
                key=lambda call: call.id,
                default=None,
            )
            quality_source = ""
            if validation is not None and validation.checkpoint_json:
                try:
                    validation_checkpoint = json.loads(validation.checkpoint_json)
                except (TypeError, ValueError):
                    pass
                else:
                    if isinstance(validation_checkpoint, dict):
                        source = validation_checkpoint.get("evaluation_source")
                        if source in {"structural", "llm"}:
                            quality_source = source
            fields.update(
                generation_trace_id=generation.trace_id if generation is not None else "",
                validation_trace_id=validation.trace_id if validation is not None else "",
                quality_source=quality_source,
            )
            if latest is not None:
                fields.update(
                    stage_key=latest.stage_key,
                    stage_status=latest.status,
                    stage_attempt=latest.attempt_no,
                    schema_name=latest.schema_name,
                    provider=latest.provider,
                    transport=latest.actual_transport or latest.requested_transport,
                    trace_id=latest.trace_id,
                    stage_error_text=latest.error_text,
                )
        return replace(result, **fields)

    def _now_utc(self) -> datetime:
        value = self._now()
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("runtime supply clock must be offset-aware")
        return value.astimezone(timezone.utc)

    async def _resolve_target(
        self,
        candidate: SupplyWorkCandidate,
        run_id: int,
    ) -> SupplyTarget:
        if candidate.lane == "demand":
            if candidate.learning_item_id is None:
                raise ValueError("demand candidate lacks learning item identity")
            return await self._shared.hydrate_supply_target_for_item(
                learning_item_id=candidate.learning_item_id,
                lane="demand",
                content_policy_version=DEFAULT_CONTENT_POLICY_VERSION,
            )
        if candidate.lane != "anchor" or candidate.learning_rank is None:
            raise ValueError(f"unexpected supply candidate lane: {candidate.candidate_key}")
        if candidate.pair_lemma_id is not None and candidate.action != "replace":
            prepared = await self._shared.hydrate_prepared_anchor_target(
                pair_lemma_id=candidate.pair_lemma_id,
                content_policy_version=DEFAULT_CONTENT_POLICY_VERSION,
            )
            if prepared is not None:
                return prepared
        return await self._prepare_anchor(candidate, run_id)

    async def _prepare_anchor(
        self,
        candidate: SupplyWorkCandidate,
        run_id: int,
    ) -> SupplyTarget:
        pair = await self._shared.get_learning_pair_by_id(candidate.pair_id)
        if pair is None:
            raise ValueError("anchor candidate references an unknown pair")
        topic = self._themes.get_topic(pair.topic_id)
        if topic is None:
            raise ValueError(f"unknown theme topic '{pair.topic_id}'")
        thread_scope = LLMThreadScope.shared_content(
            topic_id=pair.topic_id,
            cefr_level=pair.cefr_level,
            mode=pair.mode.value,
        )
        lexical_candidate: LexicalCandidate | None = None
        lemma_type_output = await self._persisted_lemma_type_resolution(
            pair_lemma_id=(candidate.pair_lemma_id if candidate.action != "replace" else None)
        )
        if lemma_type_output is None:
            lexical_candidate = await self._anchor_lemma(
                pair_id=pair.id,
                topic=topic,
                mode=pair.mode,
                cefr=pair.cefr_level,
                rank=int(candidate.learning_rank),
                run_id=run_id,
                thread_scope=thread_scope,
            )
            lemma_type_output = await self._checkpointed_generate(
                run_id=run_id,
                stage_key=f"anchor:{candidate.learning_rank}:lemma_type",
                system_prompt=LEMMA_TYPE_SYSTEM_PROMPT,
                user_prompt=build_lemma_type_user_prompt(
                    candidate=lexical_candidate,
                    topic_name=topic.name_ru,
                    topic_id=topic.id,
                    mode=pair.mode.value,
                    cefr=pair.cefr_level,
                    seed_vector=topic.seed_vector or topic.seed_lemmas,
                    lemma_type_definitions=self._lemma_type_prompt_definitions(),
                    selection_rules=self._form_catalog.selection_rules,
                ),
                schema=LemmaTypeOutput,
                max_tokens=self._tuning.lemma_type_max_tokens,
                effort=self._tuning.effort,
                thread_scope=thread_scope,
                prompt_spec=get_prompt_spec(LEMMA_TYPE_RESOLUTION),
            )
        lemma = lemma_type_output.lemma
        if lexical_candidate is not None and lemma != lexical_candidate.lemma:
            raise ValueError("provider changed lemma identity during type resolution")
        lexical_register = lemma_type_output.lexical_register.value
        if lemma_type_output.lexical_register in {
            LexicalRegister.UNKNOWN,
            LexicalRegister.REGIONAL,
        }:
            raise ValueError("resolved lexical register is not publishable")
        if pair.mode is Mode.YKI and lemma_type_output.lexical_register in {
            LexicalRegister.GENERAL_SPOKEN,
            LexicalRegister.INFORMAL,
        }:
            raise ValueError("resolved lexical register is incompatible with yki mode")
        if lexical_candidate is None and candidate.pair_lemma_id is not None:
            reserved_pair_lemma = await self._shared.get_pair_lemma(candidate.pair_lemma_id)
            if reserved_pair_lemma is None:
                raise ValueError("persisted lemma resolution lost its pair-lemma identity")
            persisted_lexeme = await self._shared.get_lexeme(reserved_pair_lemma.lexeme_id)
            if persisted_lexeme is None:
                raise ValueError("persisted lemma resolution lost its lexeme identity")
            if lexical_register != persisted_lexeme.lexical_register:
                raise ValueError("persisted lemma resolution changed lexical register")
        elif lexical_candidate is None:
            raise ValueError("resolved lemma lacks authoritative lexical register")
        lemma_type = lemma_type_output.lemma_type
        if lemma_type not in self._form_catalog.lemma_type_definitions:
            raise ValueError(f"provider selected unknown lemma type '{lemma_type}'")
        definition = self._form_catalog.lemma_type_definitions[lemma_type]
        if not definition.publishable or lemma_type_output.is_proper_name:
            raise ValueError("non-publishable lexical candidate cannot enter shared inventory")
        if lemma_type_output.number_behavior.value != definition.number_behavior:
            raise ValueError("provider number behavior disagrees with catalog lemma type")
        projection = self._form_catalog.get_projection(
            lemma_type, pair.cefr_level, pair.mode.value
        )
        forms = await self._checkpointed_generate(
            run_id=run_id,
            stage_key=f"anchor:{candidate.learning_rank}:lemma_forms",
            system_prompt=LEMMA_FORMS_GENERATION_SYSTEM_PROMPT,
            user_prompt=build_lemma_forms_user_prompt(
                lemma=lemma,
                topic_name=topic.name_ru,
                topic_id=topic.id,
                mode=pair.mode.value,
                cefr=pair.cefr_level,
                seed_vector=topic.seed_vector or topic.seed_lemmas,
                resolved_lemma_type=lemma_type,
                sense_key=lemma_type_output.sense_key,
                sense_gloss_ru=lemma_type_output.sense_gloss_ru,
                target_catalog_block=projection.to_prompt_dict(),
            ),
            schema=LemmaFormsOutput,
            max_tokens=self._tuning.lemma_forms_max_tokens,
            effort=self._tuning.effort,
            thread_scope=thread_scope,
            prompt_spec=get_prompt_spec(LEMMA_FORMS_GENERATION),
        )
        validated = await self._checkpointed_generate(
            run_id=run_id,
            stage_key=f"anchor:{candidate.learning_rank}:lemma_forms_validate",
            system_prompt=LEMMA_FORMS_VALIDATION_SYSTEM_PROMPT,
            user_prompt=build_lemma_forms_validate_user_prompt(
                lemma=lemma,
                topic_name=topic.name_ru,
                topic_id=topic.id,
                mode=pair.mode.value,
                cefr=pair.cefr_level,
                seed_vector=topic.seed_vector or topic.seed_lemmas,
                candidate=forms,
                resolved_lemma_type=lemma_type,
                sense_key=lemma_type_output.sense_key,
                sense_gloss_ru=lemma_type_output.sense_gloss_ru,
                target_catalog_block=projection.to_prompt_dict(),
            ),
            schema=LemmaFormsOutput,
            max_tokens=self._tuning.lemma_forms_max_tokens,
            effort=self._tuning.effort,
            thread_scope=thread_scope,
            prompt_spec=get_prompt_spec(LEMMA_FORMS_VALIDATION),
        )
        resolved_slots = self._validated_slot_results(
            output=validated,
            lemma=lemma,
            lemma_type=lemma_type,
            projection=projection,
        )
        paradigm_key = self._paradigm_key(
            lemma=lemma,
            sense_key=lemma_type_output.sense_key,
            lemma_type=lemma_type,
            number_behavior=lemma_type_output.number_behavior.value,
            gradation_status=validated.consonant_gradation.status.value,
        )
        prepared = await self._publisher.prepare_pair_lemma(
            pair_id=pair.id,
            learning_rank=int(candidate.learning_rank),
            lemma=lemma,
            lemma_type=lemma_type,
            cefr=pair.cefr_level,
            mode=pair.mode,
            resolved_slots=resolved_slots,
            corpus_profiles=default_corpus_profiles_for_mode(pair.mode),
            part_of_speech=lemma_type_output.part_of_speech.value,
            is_proper_name=lemma_type_output.is_proper_name,
            number_behavior=lemma_type_output.number_behavior.value,
            number_behavior_evidence=lemma_type_output.number_behavior_evidence,
            gradation_status=validated.consonant_gradation.status.value,
            gradation_evidence=validated.consonant_gradation.model_dump(mode="json"),
            gradation_source=validated.consonant_gradation.evidence_basis,
            sense_key=lemma_type_output.sense_key,
            paradigm_key=paradigm_key,
            lemma_type_resolution_json=self._canonical_model_json(lemma_type_output),
            lexical_register=lexical_register,
        )
        return await self._shared.hydrate_supply_target_for_item(
            learning_item_id=prepared.anchor_learning_item_id,
            lane="anchor",
            content_policy_version=DEFAULT_CONTENT_POLICY_VERSION,
        )

    async def _anchor_lemma(
        self,
        *,
        pair_id: int,
        topic: Topic,
        mode: Mode,
        cefr: str,
        rank: int,
        run_id: int,
        thread_scope: LLMThreadScope,
    ) -> LexicalCandidate:
        used_in_order = await self._shared.list_pair_lemma_names(pair_id)
        used = set(used_in_order)
        candidates = self._catalog_candidates(topic, mode=mode)
        available = [
            candidate for candidate in candidates if self._key(candidate.lemma) not in used
        ]
        if available:
            return available[0]
        generated = await self._checkpointed_generate(
            run_id=run_id,
            stage_key=f"anchor:{rank}:topic_seeds",
            system_prompt=TOPIC_SEEDS_SYSTEM_PROMPT,
            user_prompt=build_topic_seeds_user_prompt(
                topic_name=topic.name_ru,
                topic_id=topic.id,
                mode=mode.value,
                cefr=cefr,
                seed_vector=topic.seed_vector or topic.seed_lemmas,
                existing_lemmas=self._bounded_existing_lemmas(used_in_order),
                corpus_weight_profile=self._profile_prompt(mode),
                target_count=TOPIC_EXPANSION_COUNT,
            ),
            schema=TopicSeedsOutput,
            max_tokens=self._tuning.topic_seeds_max_tokens,
            effort=self._tuning.topic_seeds_effort,
            thread_scope=thread_scope,
            prompt_spec=get_prompt_spec(TOPIC_SEED_GENERATION),
        )
        self._validate_topic_seed_count(generated, target_count=TOPIC_EXPANSION_COUNT)
        for lexical_candidate in self._safe_provider_candidates(generated.candidates, mode=mode):
            if self._key(lexical_candidate.lemma) not in used:
                return lexical_candidate
        raise ValueError("topic expansion produced no unused Finnish lemma")

    async def _persisted_lemma_type_resolution(
        self,
        *,
        pair_lemma_id: int | None,
    ) -> LemmaTypeOutput | None:
        """Recover exact resolved metadata without fabricating lexical evidence."""
        if pair_lemma_id is None:
            return None
        reserved = await self._shared.get_pair_lemma(pair_lemma_id)
        if reserved is None:
            raise ValueError("anchor candidate references an unknown reserved pair lemma")
        lexeme = await self._shared.get_lexeme(reserved.lexeme_id)
        if lexeme is None:
            raise ValueError("reserved pair lemma references an unknown lexeme")
        if reserved.lemma_type_resolution_json == "{}":
            raise RuntimeError("reserved pair lemma lacks its lemma-type resolution checkpoint")
        resolved = validate_json_strict(
            LemmaTypeOutput,
            reserved.lemma_type_resolution_json,
        )
        expected = (
            lexeme.lemma_display,
            lexeme.lemma_type,
            lexeme.pos,
            lexeme.sense_key,
            lexeme.is_proper_name,
            lexeme.number_behavior,
            lexeme.number_behavior_evidence,
            lexeme.lexical_register,
        )
        actual = (
            resolved.lemma,
            resolved.lemma_type,
            resolved.part_of_speech.value,
            resolved.sense_key,
            resolved.is_proper_name,
            resolved.number_behavior.value,
            resolved.number_behavior_evidence,
            resolved.lexical_register.value,
        )
        if actual != expected:
            raise RuntimeError("persisted lemma-type resolution disagrees with reserved lexeme")
        return resolved

    async def _checkpointed_generate(
        self,
        *,
        run_id: int,
        stage_key: str,
        system_prompt: str,
        user_prompt: str,
        schema: type[BaseModel],
        max_tokens: int,
        effort: str,
        thread_scope: LLMThreadScope,
        prompt_spec: PromptSpec,
    ) -> BaseModel:
        existing = await self._store.get_stage_call(
            run_id=run_id,
            stage_key=stage_key,
            attempt_no=1,
        )
        if existing is not None:
            persisted_identity = (
                existing.schema_name,
                existing.prompt_task_id,
                existing.prompt_version,
                existing.prompt_fingerprint,
                existing.schema_hash,
            )
            active_identity = (
                schema.__name__,
                prompt_spec.task_id,
                prompt_spec.semantic_version,
                prompt_spec.fingerprint,
                prompt_spec.schema_hash,
            )
            if persisted_identity != active_identity:
                raise RuntimeError(
                    f"stale prompt checkpoint for {stage_key!r}; "
                    "fresh service data is required for the active PromptSpec"
                )
        if existing is not None and existing.status == "succeeded":
            return validate_json_strict(schema, existing.checkpoint_json)
        if existing is not None:
            assert_stage_execution_identity(
                existing,
                provider=self._tuning.provider,
                requested_transport="online",
            )
        if existing is None:
            call_id = await self._store.create_stage_call(
                run_id=run_id,
                stage_key=stage_key,
                attempt_no=1,
                provider=self._tuning.provider,
                requested_transport="online",
                actual_transport="online",
                schema_name=schema.__name__,
                prompt_task_id=prompt_spec.task_id,
                prompt_version=prompt_spec.semantic_version,
                prompt_fingerprint=prompt_spec.fingerprint,
                schema_hash=prompt_spec.schema_hash,
                status="running",
            )
        else:
            call_id = existing.id
            await self._store.update_stage_call(
                call_id, status="running", error_text="", clear_finished_at=True
            )
        LLMTraceSink.clear_last_trace_id()
        try:
            with bind_trace_context(
                workflow="shared_supply",
                run_kind="supply_round",
                run_id=run_id,
                stage_key=stage_key,
                attempt_no=1,
            ):
                output, _response_id = await self._llm.generate(
                    system_prompt,
                    user_prompt,
                    schema,
                    max_tokens=max_tokens,
                    effort=effort,
                    transport=LLM_TRANSPORT_ONLINE,
                    thread_scope=thread_scope,
                    prompt_spec=prompt_spec,
                )
        except Exception as exc:
            trace_id = LLMTraceSink.last_trace_id()
            error_text = compact_log_text(f"{type(exc).__name__}: {exc}")
            await self._store.update_stage_call(
                call_id,
                status="failed",
                trace_id=trace_id,
                error_text=error_text,
                finished_at=_utcnow(),
            )
            await self._store.create_flow_event(
                run_id=run_id,
                scope_kind="stage_call",
                scope_id=call_id,
                stage_call_id=call_id,
                stage_key=stage_key,
                attempt_no=1,
                generation_attempt=1,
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
                card_work_id=None,
                stage_call_id=call_id,
                stage=stage_key,
                stage_attempt=1,
                schema_name=schema.__name__,
                provider=self._tuning.provider,
                transport="online",
                outcome="failed",
                trace_id=trace_id,
                error_type=type(exc).__name__,
                error_text=error_text,
            )
            raise
        await self._store.update_stage_call(
            call_id,
            status="succeeded",
            actual_transport="online",
            trace_id=LLMTraceSink.last_trace_id(),
            checkpoint_json=output.model_dump_json(),
            error_text="",
            finished_at=_utcnow(),
        )
        return output

    def _lemma_type_prompt_definitions(self) -> dict[str, object]:
        return {
            key: definition.to_signature_dict()
            for key, definition in self._form_catalog.lemma_type_definitions.items()
        }

    @staticmethod
    def _validated_slot_results(
        *,
        output: LemmaFormsOutput,
        lemma: str,
        lemma_type: str,
        projection: CatalogLemmaTypeProjection,
    ) -> tuple[ResolvedSlotInput, ...]:
        if output.lemma != lemma:
            raise ValueError("validated form output changed lemma identity")
        if output.lemma_type != lemma_type:
            raise ValueError("validated form output changed lemma type")
        validate_consonant_gradation_policy(
            policy=projection.gradation_policy,
            status=output.consonant_gradation.status,
        )
        if [result.slot_id for result in output.slot_results] != list(projection.slot_ids):
            raise ValueError("validated form output must cover projection slots in order")
        slots = {slot.id: slot for slot in projection.forms}
        resolved: list[ResolvedSlotInput] = []
        for result in output.slot_results:
            slot = slots[result.slot_id]
            if result.applicability.value == "rare_but_valid" and not slot.allow_rare_but_valid:
                raise ValueError(f"slot does not permit rare_but_valid: {slot.id}")
            expected_variants = {
                (variant.variant_key, variant.language_register)
                for variant in slot.variants_for_mode(projection.mode)
            }
            actual_variants = {
                (variant.variant_key, variant.language_register.value)
                for variant in result.variants
            }
            if result.variants and actual_variants != expected_variants:
                raise ValueError(f"validated form output changed variants for {slot.id}")
            variants: list[RealizedFormInput] = []
            for variant in result.variants:
                roles = tuple(component.role.value for component in variant.components)
                if variant.surface_shape.value != slot.surface_shape:
                    raise ValueError(f"validated form output changed shape for {slot.id}")
                if roles != slot.component_roles:
                    raise ValueError(
                        f"validated form output changed component roles for {slot.id}"
                    )
                variants.append(
                    RealizedFormInput(
                        slot_id=slot.id,
                        variant_key=variant.variant_key,
                        language_register=variant.language_register.value,
                        surface_fi=variant.form_fi,
                        surface_shape=variant.surface_shape.value,
                        components=tuple(
                            FormComponentInput(
                                role=component.role.value,
                                text_fi=component.text_fi,
                            )
                            for component in variant.components
                        ),
                    )
                )
            resolved.append(
                ResolvedSlotInput(
                    slot_id=slot.id,
                    applicability=result.applicability,
                    applicability_evidence=result.applicability_evidence,
                    variants=tuple(variants),
                )
            )
        return tuple(resolved)

    @staticmethod
    def _paradigm_key(
        *,
        lemma: str,
        sense_key: str,
        lemma_type: str,
        number_behavior: str,
        gradation_status: str,
    ) -> str:
        """Sign the projection-independent paradigm classification deterministically."""
        payload = {
            "catalog_version": 3,
            "lemma": unicodedata.normalize("NFC", lemma),
            "sense_key": sense_key,
            "lemma_type": lemma_type,
            "number_behavior": number_behavior,
            "gradation_status": gradation_status,
        }
        canonical = json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:24]
        return f"catalog-v3:{lemma_type}:{digest}"

    @staticmethod
    def _validate_topic_seed_count(output: TopicSeedsOutput, *, target_count: int) -> None:
        if len(output.candidates) != target_count:
            raise ValueError(
                "topic expansion candidate count does not match the requested target_count"
            )

    @staticmethod
    def _canonical_model_json(value: BaseModel) -> str:
        return json.dumps(
            value.model_dump(mode="json"),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )

    @staticmethod
    def _bounded_existing_lemmas(values: Sequence[str]) -> tuple[str, ...]:
        """Keep common early and recent identities inside the bounded prompt field."""
        unique: list[str] = []
        seen: set[str] = set()
        for value in values:
            key = RuntimeSupplyAdapter._key(value)
            if key in seen:
                continue
            seen.add(key)
            unique.append(value)
        if len(unique) <= TOPIC_EXISTING_LEMMA_PROMPT_LIMIT:
            return tuple(sorted(unique, key=RuntimeSupplyAdapter._key))
        early_count = TOPIC_EXISTING_LEMMA_PROMPT_LIMIT // 2
        recent_count = TOPIC_EXISTING_LEMMA_PROMPT_LIMIT - early_count
        return tuple(unique[:early_count] + unique[-recent_count:])

    @staticmethod
    def _catalog_candidates(topic: Topic, *, mode: Mode) -> list[LexicalCandidate]:
        result: list[LexicalCandidate] = []
        seen: set[str] = set()
        register = LexicalRegister.STANDARD if mode is Mode.YKI else LexicalRegister.UNKNOWN
        for raw in topic.seed_lemmas:
            lemma = unicodedata.normalize("NFC", " ".join(str(raw).strip().split()))
            key = RuntimeSupplyAdapter._key(lemma)
            if not lemma or " " in lemma or key in seen:
                continue
            seen.add(key)
            digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]
            result.append(
                LexicalCandidate(
                    lemma=lemma,
                    part_of_speech=LexicalPartOfSpeech.UNKNOWN,
                    sense_gloss_ru="Значение ещё не разрешено; локальное тематическое зерно.",
                    sense_key_proposal=f"catalog:{digest}",
                    is_proper_name=False,
                    lexical_register=register,
                    register_evidence="Curated local theme seed; no corpus observation attached.",
                    topic_fit=f"Curated local seed for topic {topic.id}.",
                    confidence=1.0,
                )
            )
        return result

    @staticmethod
    def _safe_provider_candidates(
        values: Sequence[LexicalCandidate],
        *,
        mode: Mode,
    ) -> list[LexicalCandidate]:
        result: list[LexicalCandidate] = []
        seen: set[str] = set()
        for candidate in values:
            key = RuntimeSupplyAdapter._key(candidate.lemma)
            if (
                candidate.is_proper_name
                or candidate.part_of_speech is LexicalPartOfSpeech.UNKNOWN
                or candidate.lexical_register is LexicalRegister.UNKNOWN
                or candidate.lemma != candidate.lemma.lower()
                or key in seen
            ):
                continue
            if mode is Mode.YKI and candidate.lexical_register in {
                LexicalRegister.GENERAL_SPOKEN,
                LexicalRegister.INFORMAL,
                LexicalRegister.REGIONAL,
            }:
                continue
            if candidate.lexical_register is LexicalRegister.REGIONAL:
                continue
            seen.add(key)
            result.append(candidate)
        return result

    @staticmethod
    def _key(value: str) -> str:
        return unicodedata.normalize("NFC", value).strip().casefold()

    @staticmethod
    def _profile_prompt(mode: Mode) -> list[dict[str, object]]:
        return [
            {
                "corpus": profile.corpus,
                "purpose": profile.purpose,
                "weight": profile.weight,
            }
            for profile in default_corpus_profiles_for_mode(mode)
        ]

    @staticmethod
    def _run_work_key(candidate: SupplyWorkCandidate) -> str:
        if candidate.lane == "demand":
            if candidate.learning_item_id is None:
                raise ValueError("demand candidate lacks learning item identity")
            return f"demand:{candidate.pair_id}:{candidate.learning_item_id}"
        if candidate.lane == "anchor":
            if candidate.learning_rank is None:
                raise ValueError("anchor candidate lacks learning rank")
            return f"anchor:{candidate.pair_id}:{candidate.learning_rank}"
        return candidate.candidate_key
