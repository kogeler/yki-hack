"""Acquire and persist raw Korp surface evidence for later pure ranking."""

from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import dataclass
from typing import Sequence

from yki.core.corpus_profiles import CorpusProfile
from yki.core.corpus_profiles import normalize_profiles
from yki.core.form_frequency import (
    ProjectedRealizedForm,
    RankedFormPriority,
    rank_projected_forms,
    select_anchor,
)
from yki.core.lemma_form_catalog import (
    CatalogFormSlot,
    CatalogLemmaTypeProjection,
    LemmaFormCatalog,
)
from yki.core.morphology import (
    ConsonantGradationStatus,
    SlotApplicability,
    validate_consonant_gradation_policy,
)
from yki.core.models import InventoryCardContent, Mode
from yki.db.shared_inventory_repo import SharedInventoryRepo
from yki.db.types import LexemeFormRecord, PairFormPublication, PairLemmaRecord
from yki.korp.client import (
    SURFACE_DISTRIBUTION_METHOD,
    CorpusInfo,
    CorpusSurfaceDistribution,
    HttpKorpClient,
    KorpClient,
)
from yki.llm.json_validation import validate_json_strict
from yki.llm.schemas import LemmaTypeOutput


@dataclass(frozen=True)
class PersistedLemmaEvidence:
    """Complete requested evidence; non-observed blocks mean prior-only ranking."""

    lemma: str
    query_pos: str
    cqp_query: str
    method: str
    corpora: tuple[CorpusSurfaceDistribution, ...]
    evidence_fingerprint: str

    @property
    def has_observed_evidence(self) -> bool:
        return any(block.status == "observed" for block in self.corpora)


@dataclass(frozen=True)
class FormComponentInput:
    role: str
    text_fi: str


@dataclass(frozen=True)
class RealizedFormInput:
    slot_id: str
    variant_key: str
    language_register: str
    surface_fi: str
    surface_shape: str
    components: tuple[FormComponentInput, ...]


@dataclass(frozen=True)
class ResolvedSlotInput:
    slot_id: str
    applicability: SlotApplicability
    applicability_evidence: str
    variants: tuple[RealizedFormInput, ...]


@dataclass(frozen=True)
class PublishedFormCurriculum:
    pair_lemma: PairLemmaRecord
    lexeme_id: int
    anchor_lexeme_form_id: int
    priorities: tuple[RankedFormPriority, ...]


@dataclass(frozen=True)
class PreparedFormCurriculum:
    pair_lemma: PairLemmaRecord
    lexeme_id: int
    anchor_lexeme_form_id: int
    anchor_learning_item_id: int
    priorities: tuple[RankedFormPriority, ...]


class FormFrequencyEvidenceService:
    """Single-flight bridge between typed Korp responses and shared inventory."""

    def __init__(
        self,
        *,
        korp: KorpClient,
        inventory: SharedInventoryRepo,
    ) -> None:
        self._korp = korp
        self._inventory = inventory
        self._tasks: dict[
            tuple[int, str, str, tuple[str, ...]],
            asyncio.Task[PersistedLemmaEvidence],
        ] = {}
        self._tasks_lock = asyncio.Lock()

    async def ensure_evidence(
        self,
        *,
        lexeme_id: int,
        lemma: str,
        corpora: list[str],
        pos: str = "",
    ) -> PersistedLemmaEvidence:
        requested = tuple(dict.fromkeys(corpus.strip() for corpus in corpora if corpus.strip()))
        if not requested:
            raise ValueError("at least one corpus is required")
        key = (lexeme_id, lemma.strip(), pos.strip(), requested)
        async with self._tasks_lock:
            task = self._tasks.get(key)
            if task is None:
                task = asyncio.create_task(
                    self._ensure_evidence_once(
                        lexeme_id=lexeme_id,
                        lemma=lemma,
                        corpora=requested,
                        pos=pos,
                    ),
                    name=f"korp:evidence:{lexeme_id}:{pos}",
                )
                self._tasks[key] = task
                task.add_done_callback(
                    lambda completed, task_key=key: self._forget_task(
                        task_key,
                        completed,
                    )
                )
        try:
            return await asyncio.shield(task)
        finally:
            if task.done():
                async with self._tasks_lock:
                    if self._tasks.get(key) is task:
                        self._tasks.pop(key, None)

    def _forget_task(
        self,
        key: tuple[int, str, str, tuple[str, ...]],
        task: asyncio.Task[PersistedLemmaEvidence],
    ) -> None:
        """Drop completed single-flight state even when every waiter was cancelled."""
        if self._tasks.get(key) is task:
            self._tasks.pop(key, None)
        if not task.cancelled():
            task.exception()

    async def _ensure_evidence_once(
        self,
        *,
        lexeme_id: int,
        lemma: str,
        corpora: tuple[str, ...],
        pos: str,
    ) -> PersistedLemmaEvidence:
        cqp_query = HttpKorpClient.lemma_cqp_query(lemma=lemma, pos=pos)
        try:
            corpus_info = await self._korp.corpus_info(list(corpora))
        except Exception as exc:
            blocks = tuple(
                self._error_block(
                    corpus=corpus,
                    cqp_query=cqp_query,
                    query_pos=pos,
                    corpus_info=None,
                    error_code=type(exc).__name__,
                )
                for corpus in corpora
            )
            return await self._persist_bundle(
                lexeme_id=lexeme_id,
                lemma=lemma,
                pos=pos,
                cqp_query=cqp_query,
                blocks=blocks,
            )

        resolved: dict[str, CorpusSurfaceDistribution] = {}
        missing: list[str] = []
        for corpus in corpora:
            info = corpus_info.get(corpus)
            if info is None:
                missing.append(corpus)
                continue
            cached = await self._inventory.get_observed_korp_distribution(
                lexeme_id=lexeme_id,
                corpus=corpus,
                corpus_info=info,
                method=SURFACE_DISTRIBUTION_METHOD,
                query_pos=pos.strip(),
                cqp_query=cqp_query,
            )
            if cached is None:
                missing.append(corpus)
            else:
                resolved[corpus] = cached

        if missing:
            try:
                fetched = await self._korp.lemma_surface_distribution(
                    lemma=lemma,
                    corpora=missing,
                    pos=pos,
                )
                resolved.update({block.corpus: block for block in fetched.corpora})
            except Exception as exc:
                for corpus in missing:
                    resolved[corpus] = self._error_block(
                        corpus=corpus,
                        cqp_query=cqp_query,
                        query_pos=pos,
                        corpus_info=corpus_info.get(corpus),
                        error_code=type(exc).__name__,
                    )

        blocks = tuple(
            resolved.get(corpus)
            or CorpusSurfaceDistribution(
                corpus=corpus,
                status="unavailable",
                method=SURFACE_DISTRIBUTION_METHOD,
                cqp_query=cqp_query,
                query_pos=pos.strip(),
                corpus_info=corpus_info.get(corpus),
                sum_absolute=None,
                sum_per_million=None,
                observations=(),
                error_code="missing_corpus_block",
            )
            for corpus in corpora
        )
        return await self._persist_bundle(
            lexeme_id=lexeme_id,
            lemma=lemma,
            pos=pos,
            cqp_query=cqp_query,
            blocks=blocks,
        )

    async def _persist_bundle(
        self,
        *,
        lexeme_id: int,
        lemma: str,
        pos: str,
        cqp_query: str,
        blocks: tuple[CorpusSurfaceDistribution, ...],
    ) -> PersistedLemmaEvidence:
        fingerprints = []
        for block in blocks:
            snapshot = await self._inventory.persist_korp_distribution(
                lexeme_id=lexeme_id,
                distribution=block,
            )
            fingerprints.append(snapshot.evidence_fingerprint)
        combined = hashlib.sha256("\n".join(sorted(fingerprints)).encode("ascii")).hexdigest()
        return PersistedLemmaEvidence(
            lemma=lemma.strip(),
            query_pos=pos.strip(),
            cqp_query=cqp_query,
            method=SURFACE_DISTRIBUTION_METHOD,
            corpora=blocks,
            evidence_fingerprint=combined,
        )

    @staticmethod
    def _error_block(
        *,
        corpus: str,
        cqp_query: str,
        query_pos: str,
        corpus_info: CorpusInfo | None,
        error_code: str,
    ) -> CorpusSurfaceDistribution:
        return CorpusSurfaceDistribution(
            corpus=corpus,
            status="error",
            method=SURFACE_DISTRIBUTION_METHOD,
            cqp_query=cqp_query,
            query_pos=query_pos.strip(),
            corpus_info=corpus_info,
            sum_absolute=None,
            sum_per_million=None,
            observations=(),
            error_code=error_code[:80],
        )


class FormCurriculumPublisher:
    """Slot-safe realization → evidence → ranking → ready publication."""

    def __init__(
        self,
        *,
        inventory: SharedInventoryRepo,
        catalog: LemmaFormCatalog,
        evidence: FormFrequencyEvidenceService,
    ) -> None:
        self._inventory = inventory
        self._catalog = catalog
        self._evidence = evidence

    async def publish_ready_pair_lemma(
        self,
        *,
        pair_id: int,
        learning_rank: int,
        lemma: str,
        lemma_type: str,
        cefr: str,
        mode: Mode,
        resolved_slots: Sequence[ResolvedSlotInput],
        corpus_profiles: Sequence[CorpusProfile],
        anchor_content: InventoryCardContent,
        part_of_speech: str,
        is_proper_name: bool,
        number_behavior: str,
        number_behavior_evidence: str,
        gradation_status: str,
        gradation_evidence: dict[str, object],
        gradation_source: str,
        sense_key: str,
        paradigm_key: str,
        lemma_type_resolution_json: str,
        lexical_register: str = "standard",
        source: str = "llm",
        anchor_quality: dict[str, object] | None = None,
        anchor_provenance: dict[str, object] | None = None,
    ) -> PublishedFormCurriculum:
        self._validate_anchor_content(anchor_content)
        prepared = await self.prepare_pair_lemma(
            pair_id=pair_id,
            learning_rank=learning_rank,
            lemma=lemma,
            lemma_type=lemma_type,
            cefr=cefr,
            mode=mode,
            resolved_slots=resolved_slots,
            corpus_profiles=corpus_profiles,
            part_of_speech=part_of_speech,
            is_proper_name=is_proper_name,
            number_behavior=number_behavior,
            number_behavior_evidence=number_behavior_evidence,
            gradation_status=gradation_status,
            gradation_evidence=gradation_evidence,
            gradation_source=gradation_source,
            source=source,
            sense_key=sense_key,
            paradigm_key=paradigm_key,
            lemma_type_resolution_json=lemma_type_resolution_json,
            lexical_register=lexical_register,
        )
        await self._inventory.activate_card_version(
            learning_item_id=prepared.anchor_learning_item_id,
            content=anchor_content,
            quality=anchor_quality,
            provenance=anchor_provenance,
        )
        published = await self._inventory.publish_prepared_pair_lemma(
            pair_lemma_id=prepared.pair_lemma.id,
            anchor_lexeme_form_id=prepared.anchor_lexeme_form_id,
            catalog_content_signature=self._catalog.catalog_content_signature,
            projection_signature=prepared.priorities[0].projection_signature,
            ranking_policy_version=prepared.priorities[0].ranking_policy_version,
        )
        return PublishedFormCurriculum(
            pair_lemma=published,
            lexeme_id=prepared.lexeme_id,
            anchor_lexeme_form_id=prepared.anchor_lexeme_form_id,
            priorities=prepared.priorities,
        )

    async def prepare_pair_lemma(
        self,
        *,
        pair_id: int,
        learning_rank: int,
        lemma: str,
        lemma_type: str,
        cefr: str,
        mode: Mode,
        resolved_slots: Sequence[ResolvedSlotInput],
        corpus_profiles: Sequence[CorpusProfile],
        part_of_speech: str,
        is_proper_name: bool,
        number_behavior: str,
        number_behavior_evidence: str,
        gradation_status: str,
        gradation_evidence: dict[str, object],
        gradation_source: str,
        sense_key: str,
        paradigm_key: str,
        lemma_type_resolution_json: str,
        lexical_register: str = "standard",
        source: str = "llm",
    ) -> PreparedFormCurriculum:
        """Freeze stable form/item identities without publishing the anchor."""
        resolution_json = self._validate_lemma_type_resolution(
            lemma_type_resolution_json,
            lemma=lemma,
            lemma_type=lemma_type,
            part_of_speech=part_of_speech,
            sense_key=sense_key,
            is_proper_name=is_proper_name,
            number_behavior=number_behavior,
            number_behavior_evidence=number_behavior_evidence,
            lexical_register=lexical_register,
        )
        profiles = tuple(corpus_profiles)
        if not profiles:
            raise ValueError("at least one corpus profile is required")
        projection = self._catalog.get_projection(lemma_type, cefr, mode.value)
        by_slot = self._canonicalize_slot_results(
            resolved_slots=resolved_slots,
            projection=projection,
        )
        failed_slots = [
            result.slot_id
            for result in by_slot.values()
            if result.applicability is SlotApplicability.GENERATION_ERROR
        ]
        definition = self._catalog.lemma_type_definitions[lemma_type]
        validate_consonant_gradation_policy(
            policy=definition.gradation_policy,
            status=gradation_status,
        )
        if gradation_status == ConsonantGradationStatus.GENERATION_ERROR.value:
            raise ValueError("consonant-gradation analysis reported an operational error")
        if failed_slots:
            raise ValueError(f"form generation reported operational errors: {failed_slots}")
        lexeme = await self._inventory.upsert_lexeme(
            lemma=lemma,
            lemma_type=lemma_type,
            pos=part_of_speech,
            lexical_register=lexical_register,
            korp_pos=definition.korp_pos or "",
            sense_key=sense_key,
            paradigm_key=paradigm_key,
            is_proper_name=is_proper_name,
            number_behavior=number_behavior,
            number_behavior_evidence=number_behavior_evidence,
            gradation_status=gradation_status,
            gradation_evidence=gradation_evidence,
            gradation_source=gradation_source,
            source=source,
        )
        expected_stable_metadata = (
            lemma,
            lemma_type,
            part_of_speech,
            lexical_register,
            definition.korp_pos or "",
            sense_key,
            paradigm_key,
            is_proper_name,
            number_behavior,
            gradation_status,
        )
        actual_stable_metadata = (
            lexeme.lemma_display,
            lexeme.lemma_type,
            lexeme.pos,
            lexeme.lexical_register,
            lexeme.korp_pos,
            lexeme.sense_key,
            lexeme.paradigm_key,
            lexeme.is_proper_name,
            lexeme.number_behavior,
            lexeme.gradation_status,
        )
        if actual_stable_metadata != expected_stable_metadata:
            raise ValueError(
                "resolved lexical metadata disagrees with the canonical published lexeme"
            )
        canonical_resolution = await self._inventory.get_canonical_lemma_type_resolution_json(
            lexeme.id
        )
        if canonical_resolution is not None:
            resolution_json = self._validate_lemma_type_resolution(
                canonical_resolution,
                lemma=lexeme.lemma_display,
                lemma_type=lexeme.lemma_type,
                part_of_speech=lexeme.pos,
                sense_key=lexeme.sense_key,
                is_proper_name=lexeme.is_proper_name,
                number_behavior=lexeme.number_behavior,
                number_behavior_evidence=lexeme.number_behavior_evidence,
                lexical_register=lexeme.lexical_register,
            )
        elif lexeme.number_behavior_evidence != number_behavior_evidence:
            raise RuntimeError(
                "canonical lexeme metadata drifted without a published type checkpoint"
            )
        reserved = await self._inventory.reserve_pair_rank(
            pair_id=pair_id,
            learning_rank=learning_rank,
            lexeme_id=lexeme.id,
            lemma_type_resolution_json=resolution_json,
            expected_lexical_register=lexical_register,
        )

        canonical_slots: dict[str, ResolvedSlotInput] = {}
        stable_forms: list[tuple[CatalogFormSlot, LexemeFormRecord]] = []
        for slot in projection.forms:
            proposed = by_slot[slot.id]
            assessment = await self._inventory.upsert_lexeme_slot_assessment(
                lexeme_id=lexeme.id,
                slot_id=slot.id,
                applicability=proposed.applicability.value,
                applicability_evidence=proposed.applicability_evidence,
                catalog_content_signature=self._catalog.catalog_content_signature,
            )
            canonical_applicability = SlotApplicability(assessment.applicability)
            canonical_variants: list[RealizedFormInput] = []
            if canonical_applicability in {
                SlotApplicability.APPLICABLE,
                SlotApplicability.RARE_BUT_VALID,
            }:
                proposed_by_identity = {
                    (item.variant_key, item.language_register): item for item in proposed.variants
                }
                for variant in slot.variants_for_mode(mode.value):
                    identity = (variant.variant_key, variant.language_register)
                    realized = proposed_by_identity.get(identity)
                    if realized is None:
                        stable = await self._inventory.get_lexeme_form_by_identity(
                            lexeme_id=lexeme.id,
                            slot_id=slot.id,
                            variant_key=variant.variant_key,
                            language_register=variant.language_register,
                        )
                        if stable is None:
                            raise ValueError(
                                "canonical published slot applicability lacks its realization: "
                                f"{slot.id}:{variant.variant_key}:{variant.language_register}"
                            )
                    else:
                        stable = await self._inventory.upsert_lexeme_form(
                            lexeme_id=lexeme.id,
                            slot_id=slot.id,
                            variant_key=realized.variant_key,
                            language_register=realized.language_register,
                            surface_fi=realized.surface_fi,
                            morph=slot.morph,
                            surface_shape=slot.surface_shape,
                            components=[
                                {"role": component.role, "text_fi": component.text_fi}
                                for component in realized.components
                            ],
                            variant_evidence={
                                "review_policy": slot.review_policy,
                                "source_ids": list(
                                    self._catalog.slot_source_ids(lemma_type, slot)
                                ),
                            },
                            min_cefr=slot.min_cefr,
                            catalog_content_signature=self._catalog.catalog_content_signature,
                        )
                    stable_forms.append((slot, stable))
                    canonical_variants.append(self._realized_form_input(stable))
            canonical_slots[slot.id] = ResolvedSlotInput(
                slot_id=slot.id,
                applicability=canonical_applicability,
                applicability_evidence=assessment.applicability_evidence,
                variants=tuple(canonical_variants),
            )
        if not stable_forms:
            raise ValueError("resolved lexeme projection has no publishable forms")

        persisted_evidence = await self._evidence.ensure_evidence(
            lexeme_id=lexeme.id,
            lemma=lemma,
            pos=definition.korp_pos or "",
            corpora=[profile.corpus for profile in profiles],
        )
        profile_version = self.corpus_profile_version(profiles)
        resolved_projection_signature = self._resolved_projection_signature(
            projection_signature=projection.projection_signature,
            resolved_slots=tuple(canonical_slots[slot_id] for slot_id in projection.slot_ids),
        )
        priorities = rank_projected_forms(
            forms=[
                ProjectedRealizedForm(
                    lexeme_form_id=stable.id,
                    slot_id=slot.id,
                    surface_fi=stable.surface_fi,
                    surface_shape=stable.surface_shape,
                    stage=slot.stage,
                    catalog_order=slot.catalog_order,
                    anchor_candidate=(
                        slot.anchor_candidate
                        and stable.variant_key == "canonical"
                        and stable.language_register == "standard"
                    ),
                )
                for slot, stable in stable_forms
            ],
            distributions=persisted_evidence.corpora,
            corpus_profiles=profiles,
            projection_signature=resolved_projection_signature,
            corpus_profile_version=profile_version,
            evidence_fingerprint=persisted_evidence.evidence_fingerprint,
        )
        await self._inventory.persist_form_priorities(priorities)
        anchor = select_anchor(priorities)
        items = await self._inventory.prepare_pair_projection(
            pair_lemma_id=reserved.id,
            forms=[
                PairFormPublication(
                    lexeme_form_id=item.lexeme_form_id,
                    stage=item.stage,
                    stage_rank=item.stage_rank,
                    priority_score=item.priority_score,
                    evidence_status=item.evidence_status,
                    evidence_confidence=item.confidence,
                    is_anchor=item.lexeme_form_id == anchor.lexeme_form_id,
                    projection_signature=item.projection_signature,
                    ranking_policy_version=item.ranking_policy_version,
                    evidence_fingerprint=item.evidence_fingerprint,
                )
                for item in priorities
            ],
        )
        anchor_item = next(item for item in items if item.is_anchor)
        return PreparedFormCurriculum(
            pair_lemma=reserved,
            lexeme_id=lexeme.id,
            anchor_lexeme_form_id=anchor.lexeme_form_id,
            anchor_learning_item_id=anchor_item.learning_item_id,
            priorities=priorities,
        )

    @staticmethod
    def _validate_lemma_type_resolution(
        value: str,
        *,
        lemma: str,
        lemma_type: str,
        part_of_speech: str,
        sense_key: str,
        is_proper_name: bool,
        number_behavior: str,
        number_behavior_evidence: str,
        lexical_register: str,
    ) -> str:
        """Validate and canonically checkpoint the exact resolved lexical metadata."""
        resolved = validate_json_strict(LemmaTypeOutput, value)
        expected = (
            lemma,
            lemma_type,
            part_of_speech,
            sense_key,
            is_proper_name,
            number_behavior,
            number_behavior_evidence,
            lexical_register,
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
            raise ValueError(
                "lemma_type_resolution_json disagrees with publisher lexical metadata"
            )
        return json.dumps(
            resolved.model_dump(mode="json"),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )

    @staticmethod
    def _realized_form_input(form: LexemeFormRecord) -> RealizedFormInput:
        return RealizedFormInput(
            slot_id=form.slot_id,
            variant_key=form.variant_key,
            language_register=form.language_register,
            surface_fi=form.surface_fi,
            surface_shape=form.surface_shape,
            components=tuple(
                FormComponentInput(
                    role=component["role"],
                    text_fi=component["text_fi"],
                )
                for component in form.components
            ),
        )

    @staticmethod
    def corpus_profile_version(profiles: Sequence[CorpusProfile]) -> str:
        normalized = sorted(
            normalize_profiles(list(profiles)),
            key=lambda profile: profile.corpus,
        )
        payload = [{"corpus": profile.corpus, "weight": profile.weight} for profile in normalized]
        canonical = json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        return f"corpus-profile-v1:{hashlib.sha256(canonical.encode('utf-8')).hexdigest()}"

    @staticmethod
    def _canonicalize_slot_results(
        *,
        resolved_slots: Sequence[ResolvedSlotInput],
        projection: CatalogLemmaTypeProjection,
    ) -> dict[str, ResolvedSlotInput]:
        allowed = set(projection.slot_ids)
        catalog_slots = {slot.id: slot for slot in projection.forms}
        by_slot: dict[str, ResolvedSlotInput] = {}
        for item in resolved_slots:
            slot_id = item.slot_id.strip()
            if slot_id not in allowed:
                raise ValueError(f"slot result contains unknown slot_id '{slot_id}'")
            if slot_id in by_slot:
                raise ValueError(f"slot result contains duplicate slot_id '{slot_id}'")
            catalog_slot = catalog_slots[slot_id]
            if (
                item.applicability is SlotApplicability.RARE_BUT_VALID
                and not catalog_slot.allow_rare_but_valid
            ):
                raise ValueError(f"slot does not permit rare_but_valid: {slot_id}")
            publishable = item.applicability in {
                SlotApplicability.APPLICABLE,
                SlotApplicability.RARE_BUT_VALID,
            }
            if publishable != bool(item.variants):
                raise ValueError("slot applicability and variants disagree")
            allowed_variants = {
                (variant.variant_key, variant.language_register)
                for variant in catalog_slot.variants_for_mode(projection.mode)
            }
            seen_variants: set[tuple[str, str]] = set()
            for form in item.variants:
                identity = (form.variant_key, form.language_register)
                if identity not in allowed_variants or identity in seen_variants:
                    raise ValueError(f"invalid or duplicate slot variant: {slot_id}:{identity}")
                seen_variants.add(identity)
                if form.slot_id != slot_id or form.surface_shape != catalog_slot.surface_shape:
                    raise ValueError(f"slot variant shape/identity mismatch: {slot_id}")
                if tuple(component.role for component in form.components) != tuple(
                    catalog_slot.component_roles
                ):
                    raise ValueError(f"slot variant component roles mismatch: {slot_id}")
                if " ".join(component.text_fi for component in form.components) != form.surface_fi:
                    raise ValueError(
                        f"slot variant components do not reconstruct surface: {slot_id}"
                    )
            by_slot[slot_id] = item
        missing = [slot_id for slot_id in projection.slot_ids if slot_id not in by_slot]
        if missing:
            raise ValueError(f"slot results do not cover projection slots: {missing}")
        return by_slot

    @staticmethod
    def _resolved_projection_signature(
        *,
        projection_signature: str,
        resolved_slots: Sequence[ResolvedSlotInput],
    ) -> str:
        payload = {
            "catalog_projection_signature": projection_signature,
            "slots": [
                {
                    "slot_id": result.slot_id,
                    "applicability": result.applicability.value,
                    "applicability_evidence": result.applicability_evidence,
                    "variants": [
                        {
                            "variant_key": form.variant_key,
                            "language_register": form.language_register,
                        }
                        for form in result.variants
                    ],
                }
                for result in resolved_slots
            ],
        }
        canonical = json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    @staticmethod
    def _validate_anchor_content(content: InventoryCardContent) -> None:
        required = (
            content.phrase_fi,
            content.phrase_ru,
            content.dialogue_fi,
            content.dialogue_ru,
            content.exercise_type,
            content.exercise_prompt,
            content.correct_answer,
        )
        if any(not value.strip() or value != value.strip() for value in required):
            raise ValueError("ready anchor content must be quality-validated and complete")
        if content.exercise_type not in {"fill_blank", "rewrite", "answer"}:
            raise ValueError("ready anchor content has an invalid exercise type")
