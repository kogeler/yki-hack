"""Strict typed inputs serialized as the data-only turn for each prompt family."""

from __future__ import annotations

import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator, model_validator

from yki.core.morphology import (
    ConsonantGradationPolicy,
    ConsonantGradationStatus,
    FormComponentRole,
    FormRegister,
    FormSurfaceShape,
    NumberBehavior,
)
from yki.core.models import Mode
from yki.llm.schemas import (
    ConsonantGradationAssessment,
    LearningUnitOutput,
    LemmaFormsOutput,
    LexicalCandidate,
    LexicalPartOfSpeech,
    LexicalRegister,
)

CefrLevel = Literal["A1", "A2", "B1", "B2"]
LEARNER_FEEDBACK_ANSWER_MAX_CHARS = 2000


def canonical_prompt_json(payload: object) -> str:
    """Serialize prompt data deterministically without policy prose."""
    if isinstance(payload, BaseModel):
        payload = payload.model_dump(mode="json")
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


class StrictPromptInput(BaseModel):
    """Closed task input that can be parsed and fingerprinted before provider I/O."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    @field_validator("*", mode="after", check_fields=False)
    @classmethod
    def _reject_padded_direct_text(cls, value: object) -> object:
        if isinstance(value, str) and value != value.strip():
            raise ValueError("prompt input text must not contain surrounding whitespace")
        return value

    def canonical_json(self) -> str:
        return canonical_prompt_json(self)


class TopicContextInput(StrictPromptInput):
    topic_id: str = Field(min_length=1, max_length=120, pattern=r"^[a-z0-9][a-z0-9._-]*$")
    topic_name_ru: str = Field(min_length=1, max_length=240)
    mode: Mode
    cefr: CefrLevel
    seed_vector: list[str] = Field(min_length=1, max_length=32)

    @field_validator("topic_name_ru")
    @classmethod
    def _validate_topic_name(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("topic name must not be blank")
        return value

    @field_validator("seed_vector")
    @classmethod
    def _validate_seed_vector(cls, values: list[str]) -> list[str]:
        if any(
            not value.strip() or value != value.strip() or len(value) > 120 for value in values
        ):
            raise ValueError("seed-vector entries must be trimmed, non-blank, and bounded")
        if len({value.casefold() for value in values}) != len(values):
            raise ValueError("seed-vector entries must be unique")
        return values


class CorpusProfileInput(StrictPromptInput):
    corpus: str = Field(min_length=1, max_length=120)
    purpose: str = Field(min_length=1, max_length=240)
    weight: float = Field(gt=0.0)


class TopicSeedGenerationInput(StrictPromptInput):
    topic: TopicContextInput
    existing_lemmas: list[str] = Field(default_factory=list, max_length=512)
    corpus_profiles: list[CorpusProfileInput] = Field(min_length=1, max_length=16)
    target_count: int = Field(ge=1, le=64)

    @field_validator("existing_lemmas")
    @classmethod
    def _validate_existing(cls, values: list[str]) -> list[str]:
        if any(not value.strip() or value != value.strip() or len(value) > 80 for value in values):
            raise ValueError("existing lemmas must be trimmed, non-blank, and bounded")
        if len({value.casefold() for value in values}) != len(values):
            raise ValueError("existing lemmas must be unique")
        return values


class LemmaTypeDefinitionInput(StrictPromptInput):
    lemma_type: str = Field(min_length=1, max_length=64, pattern=r"^[a-z][a-z0-9_]*$")
    family: str = Field(min_length=1, max_length=64)
    description: str = Field(min_length=1, max_length=600)
    form_key_fields: list[str] = Field(max_length=24)
    korp_pos: str | None = Field(default=None, max_length=32)
    publishable: bool
    number_behavior: NumberBehavior
    gradation_policy: ConsonantGradationPolicy

    @field_validator("form_key_fields")
    @classmethod
    def _validate_form_key_fields(cls, values: list[str]) -> list[str]:
        if any(not value.strip() or value != value.strip() or len(value) > 64 for value in values):
            raise ValueError("form-key fields must be trimmed, non-blank, and bounded")
        if len(values) != len(set(values)):
            raise ValueError("form-key fields must be unique")
        return values


class LemmaTypeResolutionInput(StrictPromptInput):
    candidate: LexicalCandidate
    topic: TopicContextInput
    definitions: list[LemmaTypeDefinitionInput] = Field(min_length=1, max_length=64)
    selection_rules: list[str] = Field(min_length=1, max_length=32)

    @model_validator(mode="after")
    def _validate_definitions(self) -> LemmaTypeResolutionInput:
        ids = [definition.lemma_type for definition in self.definitions]
        if len(ids) != len(set(ids)):
            raise ValueError("lemma-type definitions must have unique ids")
        if any(
            not rule.strip() or rule != rule.strip() or len(rule) > 800
            for rule in self.selection_rules
        ):
            raise ValueError("selection rules must be trimmed, non-blank, and bounded")
        return self


class CatalogVariantInput(StrictPromptInput):
    variant_key: str = Field(
        min_length=1,
        max_length=64,
        pattern=r"^[a-z][a-z0-9_]*$",
    )
    language_register: FormRegister


class CatalogSlotInput(StrictPromptInput):
    slot_id: str = Field(min_length=1, max_length=96, pattern=r"^[a-z][a-z0-9_]*$")
    morph: dict[str, str] = Field(min_length=1, max_length=24)
    surface_shape: FormSurfaceShape
    component_roles: list[FormComponentRole] = Field(min_length=1, max_length=8)
    variants: list[CatalogVariantInput] = Field(min_length=1, max_length=8)
    allow_rare_but_valid: bool

    @field_validator("morph")
    @classmethod
    def _validate_morph(cls, values: dict[str, str]) -> dict[str, str]:
        if any(
            not key.strip()
            or key != key.strip()
            or not value.strip()
            or value != value.strip()
            or len(key) > 64
            or len(value) > 120
            for key, value in values.items()
        ):
            raise ValueError("morphology keys and values must be trimmed, non-blank, and bounded")
        return values

    @model_validator(mode="after")
    def _validate_shape(self) -> CatalogSlotInput:
        if self.surface_shape is FormSurfaceShape.SYNTHETIC:
            if self.component_roles != [FormComponentRole.LEXICAL]:
                raise ValueError("synthetic catalog slot must use one lexical component")
        elif len(self.component_roles) < 2:
            raise ValueError("analytic catalog slot must define ordered components")
        identities = [
            (variant.variant_key, variant.language_register.value) for variant in self.variants
        ]
        if len(identities) != len(set(identities)):
            raise ValueError("catalog slot variants must have unique identities")
        return self


class CatalogProjectionInput(StrictPromptInput):
    lemma_type: str = Field(min_length=1, max_length=64, pattern=r"^[a-z][a-z0-9_]*$")
    gradation_policy: ConsonantGradationPolicy
    target_slots: list[CatalogSlotInput] = Field(min_length=1, max_length=128)

    @model_validator(mode="after")
    def _validate_slots(self) -> CatalogProjectionInput:
        ids = [slot.slot_id for slot in self.target_slots]
        if len(ids) != len(set(ids)):
            raise ValueError("catalog projection slot ids must be unique")
        return self

    @property
    def desired_count(self) -> int:
        return len(self.target_slots)


class LemmaFormsGenerationInput(StrictPromptInput):
    lemma: str = Field(min_length=1, max_length=80)
    resolved_lemma_type: str = Field(
        min_length=1,
        max_length=64,
        pattern=r"^[a-z][a-z0-9_]*$",
    )
    sense_key: str = Field(min_length=1, max_length=96)
    sense_gloss_ru: str = Field(min_length=1, max_length=240)
    topic: TopicContextInput
    projection: CatalogProjectionInput

    @model_validator(mode="after")
    def _validate_projection_type(self) -> LemmaFormsGenerationInput:
        if self.resolved_lemma_type != self.projection.lemma_type:
            raise ValueError("resolved lemma type must match projection")
        return self


class LemmaFormsValidationInput(LemmaFormsGenerationInput):
    candidate: LemmaFormsOutput

    @model_validator(mode="after")
    def _validate_candidate_identity(self) -> LemmaFormsValidationInput:
        if self.candidate.lemma != self.lemma:
            raise ValueError("form candidate changed lemma identity")
        if self.candidate.lemma_type != self.resolved_lemma_type:
            raise ValueError("form candidate changed lemma type")
        return self


class LearningUnitGenerationInput(StrictPromptInput):
    topic: TopicContextInput
    target_lemma: str = Field(min_length=1, max_length=80)
    target_form_fi: str = Field(min_length=1, max_length=240)
    form_focus: str = Field(min_length=1, max_length=96, pattern=r"^[a-z][a-z0-9_]*$")
    lemma_type: str = Field(min_length=1, max_length=64, pattern=r"^[a-z][a-z0-9_]*$")
    part_of_speech: LexicalPartOfSpeech
    lexical_register: LexicalRegister
    sense_gloss_ru: str = Field(min_length=1, max_length=240)
    has_consonant_gradation: bool
    consonant_gradation: ConsonantGradationAssessment
    target_form_register: FormRegister

    @model_validator(mode="after")
    def _validate_gradation_identity(self) -> LearningUnitGenerationInput:
        present = self.consonant_gradation.status is ConsonantGradationStatus.PRESENT
        if self.has_consonant_gradation is not present:
            raise ValueError("gradation flag must match authoritative assessment")
        return self


class LearningUnitValidationInput(StrictPromptInput):
    topic: TopicContextInput
    target_lemma: str = Field(min_length=1, max_length=80)
    target_form_fi: str = Field(min_length=1, max_length=240)
    form_focus: str = Field(min_length=1, max_length=96, pattern=r"^[a-z][a-z0-9_]*$")
    lemma_type: str = Field(min_length=1, max_length=64, pattern=r"^[a-z][a-z0-9_]*$")
    part_of_speech: LexicalPartOfSpeech
    lexical_register: LexicalRegister
    sense_gloss_ru: str = Field(min_length=1, max_length=240)
    has_consonant_gradation: bool
    consonant_gradation: ConsonantGradationAssessment
    target_form_register: FormRegister
    candidate: LearningUnitOutput

    @model_validator(mode="after")
    def _validate_gradation_identity(self) -> LearningUnitValidationInput:
        present = self.consonant_gradation.status is ConsonantGradationStatus.PRESENT
        if self.has_consonant_gradation is not present:
            raise ValueError("gradation flag must match authoritative assessment")
        return self


class LearnerFeedbackInput(StrictPromptInput):
    mode: Mode
    target_lemma: str = Field(min_length=1, max_length=80)
    target_form_fi: str = Field(min_length=1, max_length=240)
    form_focus: str = Field(min_length=1, max_length=96, pattern=r"^[a-z][a-z0-9_]*$")
    exercise_type: Literal["fill_blank", "rewrite", "answer"]
    exercise_prompt: str = Field(min_length=1, max_length=700)
    correct_answer: str = Field(min_length=1, max_length=500)
    learner_answer: str = Field(
        min_length=1,
        max_length=LEARNER_FEEDBACK_ANSWER_MAX_CHARS,
    )


class DiagnosticInput(StrictPromptInput):
    """Reserved closed shape for provider-free tooling; never a production PromptSpec."""

    diagnostic_id: str = Field(min_length=1, max_length=96)
    payload: dict[str, JsonValue]
