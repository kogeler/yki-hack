"""Strict structured-output models for every text-generation task family."""

from __future__ import annotations

import re
import unicodedata
from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from yki.core.morphology import (
    ConsonantGradationStatus,
    FormComponentRole,
    FormRegister,
    FormSurfaceShape,
    NumberBehavior,
    SlotApplicability,
)

FINNISH_LEXEME_PATTERN = re.compile(r"^[A-Za-zÅÄÖåäöŠŽšž]+(?:[-'][A-Za-zÅÄÖåäöŠŽšž]+)*$")


class StrictLLMOutput(BaseModel):
    """Closed provider boundary shared by all structured text outputs."""

    model_config = ConfigDict(extra="forbid")

    @field_validator("*", mode="after", check_fields=False)
    @classmethod
    def _reject_padded_direct_text(cls, value: object) -> object:
        if isinstance(value, str) and value != value.strip():
            raise ValueError("text fields must not contain surrounding whitespace")
        return value


class LearningUnitOutput(StrictLLMOutput):
    """One learning unit using the established mini-dialogue lesson flow."""

    dialogue_fi: str = Field(min_length=1, max_length=1200)
    dialogue_ru: str = Field(min_length=1, max_length=1200)
    target_lemma: str = Field(min_length=1, max_length=120)
    target_form_fi: str = Field(min_length=1, max_length=240)
    form_focus: str = Field(
        min_length=1,
        max_length=96,
        pattern=r"^[a-z][a-z0-9_]*$",
    )
    target_phrase_fi: str = Field(min_length=1, max_length=500)
    target_phrase_ru: str = Field(min_length=1, max_length=500)
    grammar_note_standard: str = Field(min_length=1, max_length=500)
    grammar_note_advanced: str = Field(min_length=1, max_length=1800)
    exercise_type: Literal["fill_blank", "rewrite", "answer"]
    exercise_prompt: str = Field(min_length=1, max_length=700)
    correct_answer: str = Field(min_length=1, max_length=500)
    hints: list[str] = Field(default_factory=list, max_length=1)

    @field_validator(
        "dialogue_fi",
        "dialogue_ru",
        "target_lemma",
        "target_form_fi",
        "form_focus",
        "target_phrase_fi",
        "target_phrase_ru",
        "grammar_note_standard",
        "grammar_note_advanced",
        "exercise_prompt",
        "correct_answer",
    )
    @classmethod
    def _reject_blank_or_padded_text(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("learning-unit text must not be blank")
        if value != value.strip():
            raise ValueError("learning-unit text must not contain surrounding whitespace")
        return value

    @field_validator("hints")
    @classmethod
    def _validate_hints(cls, values: list[str]) -> list[str]:
        if any(
            not value.strip() or value != value.strip() or len(value) > 240 for value in values
        ):
            raise ValueError("hints must be trimmed, non-blank, and bounded")
        if len(values) != len(set(values)):
            raise ValueError("hints must be unique")
        return values


class FeedbackOutput(StrictLLMOutput):
    """Answer judgment for the established single-answer feedback flow."""

    is_correct: bool
    correction: str = Field(max_length=600)
    explanation_ru: str = Field(max_length=600)

    @field_validator("correction", "explanation_ru")
    @classmethod
    def _reject_padded_feedback(cls, value: str) -> str:
        if value != value.strip():
            raise ValueError("feedback text must not contain surrounding whitespace")
        return value

    @model_validator(mode="after")
    def _validate_feedback_contract(self) -> FeedbackOutput:
        if self.is_correct:
            if self.correction or self.explanation_ru:
                raise ValueError("correct feedback must not contain correction text")
        elif not self.correction or not self.explanation_ru:
            raise ValueError("incorrect feedback requires correction and explanation")
        return self


class UnitValidationIssue(StrictLLMOutput):
    field: Literal[
        "target_lemma",
        "target_form_fi",
        "form_focus",
        "dialogue_fi",
        "dialogue_ru",
        "target_phrase_fi",
        "target_phrase_ru",
        "grammar_note_standard",
        "grammar_note_advanced",
        "exercise_type",
        "exercise_prompt",
        "correct_answer",
        "hints",
        "cross_field",
    ]
    code: Literal[
        "identity_mismatch",
        "heading_leak",
        "language_mismatch",
        "register_mismatch",
        "pragmatic_mismatch",
        "translation_mismatch",
        "task_shape_mismatch",
        "target_missing",
        "exercise_unanswerable",
        "answer_scope_mismatch",
        "level_mismatch",
        "other",
    ]
    severity: Literal["hard", "advisory"]
    evidence: str = Field(min_length=1, max_length=320)

    @field_validator("evidence")
    @classmethod
    def _reject_blank_evidence(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("validation evidence must not be blank")
        return value


class UnitValidationOutput(StrictLLMOutput):
    """Independent learning-unit QA result with hard/advisory separation."""

    is_valid: bool
    issues: list[UnitValidationIssue] = Field(default_factory=list, max_length=6)

    @model_validator(mode="after")
    def _validate_verdict(self) -> UnitValidationOutput:
        has_hard = any(issue.severity == "hard" for issue in self.issues)
        if self.is_valid == has_hard:
            raise ValueError("is_valid must be true exactly when no hard issue exists")
        return self


class LexicalPartOfSpeech(str, Enum):
    NOUN = "noun"
    VERB = "verb"
    ADJECTIVE = "adjective"
    ADVERB = "adverb"
    PRONOUN = "pronoun"
    NUMERAL = "numeral"
    PARTICLE = "particle"
    INTERJECTION = "interjection"
    ADPOSITION = "adposition"
    UNKNOWN = "unknown"


class LexicalRegister(str, Enum):
    STANDARD = "standard"
    GENERAL_SPOKEN = "general_spoken"
    BOTH = "both"
    INFORMAL = "informal"
    FORMAL = "formal"
    REGIONAL = "regional"
    UNKNOWN = "unknown"


class LexicalCandidate(StrictLLMOutput):
    """Topic candidate retained with enough evidence for later identity resolution."""

    lemma: str = Field(min_length=1, max_length=80)
    part_of_speech: LexicalPartOfSpeech
    sense_gloss_ru: str = Field(min_length=1, max_length=240)
    sense_key_proposal: str = Field(
        min_length=1,
        max_length=96,
        pattern=r"^[a-z0-9][a-z0-9._:-]*$",
    )
    is_proper_name: bool
    lexical_register: LexicalRegister
    register_evidence: str = Field(min_length=1, max_length=240)
    topic_fit: str = Field(min_length=1, max_length=240)
    confidence: float = Field(ge=0.0, le=1.0)

    @field_validator("lemma")
    @classmethod
    def _validate_finnish_lemma_token(cls, value: str) -> str:
        if value != value.strip() or value != unicodedata.normalize("NFC", value):
            raise ValueError("lemma must be trimmed canonical NFC")
        if FINNISH_LEXEME_PATTERN.fullmatch(value) is None:
            raise ValueError("lemma must be one supported Finnish dictionary-form token")
        return value

    @field_validator("sense_gloss_ru", "register_evidence", "topic_fit")
    @classmethod
    def _reject_blank_metadata(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("lexical evidence must not be blank")
        return value


class TopicSeedsOutput(StrictLLMOutput):
    """Strict candidate set for topic expansion."""

    candidates: list[LexicalCandidate] = Field(min_length=1, max_length=64)

    @model_validator(mode="after")
    def _validate_candidates(self) -> TopicSeedsOutput:
        keys = [unicodedata.normalize("NFC", item.lemma).casefold() for item in self.candidates]
        if len(keys) != len(set(keys)):
            raise ValueError("topic candidates must have unique lemmas")
        return self


class LemmaTypeOutput(StrictLLMOutput):
    """Sense-aware resolution of one catalog lemma type."""

    lemma: str = Field(min_length=1, max_length=80)
    lemma_type: str = Field(
        min_length=1,
        max_length=64,
        pattern=r"^[a-z][a-z0-9_]*$",
    )
    part_of_speech: LexicalPartOfSpeech
    sense_key: str = Field(
        min_length=1,
        max_length=96,
        pattern=r"^[a-z0-9][a-z0-9._:-]*$",
    )
    sense_gloss_ru: str = Field(min_length=1, max_length=240)
    is_proper_name: bool
    lexical_register: LexicalRegister
    register_evidence: str = Field(min_length=1, max_length=320)
    number_behavior: NumberBehavior
    number_behavior_evidence: str = Field(min_length=1, max_length=320)
    classification_evidence: str = Field(min_length=1, max_length=320)
    confidence: float = Field(ge=0.0, le=1.0)

    @field_validator(
        "lemma",
        "sense_gloss_ru",
        "register_evidence",
        "number_behavior_evidence",
        "classification_evidence",
    )
    @classmethod
    def _reject_blank_fields(cls, value: str) -> str:
        if not value.strip() or value != value.strip():
            raise ValueError("lemma-type output text must be trimmed and non-blank")
        return value

    @model_validator(mode="after")
    def _validate_type_evidence(self) -> LemmaTypeOutput:
        expected_number_behavior = {
            "noun_countable": NumberBehavior.PRODUCTIVE_SINGULAR_AND_PLURAL,
            "noun_mass": NumberBehavior.SINGULAR_DOMINANT,
            "noun_plural_only": NumberBehavior.PLURAL_ONLY,
            "proper_noun": NumberBehavior.SINGULAR_DOMINANT,
        }.get(self.lemma_type, NumberBehavior.NOT_APPLICABLE)
        if self.number_behavior is not expected_number_behavior:
            raise ValueError("number behavior must agree with the selected lemma type")
        if self.is_proper_name != (self.lemma_type == "proper_noun"):
            raise ValueError("proper-name status must agree with the selected lemma type")
        expected_pos: dict[str, set[LexicalPartOfSpeech]] = {
            "noun_countable": {LexicalPartOfSpeech.NOUN},
            "noun_mass": {LexicalPartOfSpeech.NOUN},
            "noun_plural_only": {LexicalPartOfSpeech.NOUN},
            "proper_noun": {LexicalPartOfSpeech.NOUN},
            "adjective_non_comparable": {LexicalPartOfSpeech.ADJECTIVE},
            "adjective_comparable": {LexicalPartOfSpeech.ADJECTIVE},
            "verb_full": {LexicalPartOfSpeech.VERB},
            "pronoun_nominal": {LexicalPartOfSpeech.PRONOUN},
            "pronoun_personal": {LexicalPartOfSpeech.PRONOUN},
            "numeral_cardinal": {LexicalPartOfSpeech.NUMERAL},
            "numeral_ordinal": {LexicalPartOfSpeech.NUMERAL},
            "adverb_comparable": {LexicalPartOfSpeech.ADVERB},
            "invariant": {
                LexicalPartOfSpeech.ADVERB,
                LexicalPartOfSpeech.PARTICLE,
                LexicalPartOfSpeech.INTERJECTION,
                LexicalPartOfSpeech.ADPOSITION,
            },
        }
        allowed_pos = expected_pos.get(self.lemma_type)
        if allowed_pos is not None and self.part_of_speech not in allowed_pos:
            raise ValueError("part of speech must agree with the selected lemma type")
        return self


class LemmaFormComponent(StrictLLMOutput):
    """One ordered token/component in a synthetic or analytic realization."""

    role: FormComponentRole
    text_fi: str = Field(min_length=1, max_length=120)

    @field_validator("text_fi")
    @classmethod
    def _validate_text(cls, value: str) -> str:
        if not value.strip() or value != value.strip():
            raise ValueError("form component text must be trimmed and non-blank")
        return value


class LemmaFormVariant(StrictLLMOutput):
    """One finite, register-qualified surface variant for a catalog slot."""

    variant_key: str = Field(
        min_length=1,
        max_length=64,
        pattern=r"^[a-z][a-z0-9_]*$",
    )
    language_register: FormRegister
    surface_shape: FormSurfaceShape
    form_fi: str = Field(min_length=1, max_length=240)
    components: list[LemmaFormComponent] = Field(min_length=1, max_length=8)

    @field_validator("form_fi")
    @classmethod
    def _validate_form(cls, value: str) -> str:
        if value != value.strip() or not value.strip():
            raise ValueError("Finnish form must be trimmed and non-blank")
        return value

    @model_validator(mode="after")
    def _validate_components(self) -> LemmaFormVariant:
        joined = " ".join(component.text_fi for component in self.components)
        if joined != self.form_fi:
            raise ValueError("ordered form components must reconstruct form_fi exactly")
        if self.surface_shape is FormSurfaceShape.SYNTHETIC:
            if (
                len(self.components) != 1
                or self.components[0].role is not FormComponentRole.LEXICAL
            ):
                raise ValueError("synthetic form must contain one lexical component")
        elif len(self.components) < 2:
            raise ValueError("analytic form must contain at least two components")
        return self


class LemmaSlotResult(StrictLLMOutput):
    """Complete applicability result for one requested catalog slot."""

    slot_id: str = Field(
        min_length=1,
        max_length=96,
        pattern=r"^[a-z][a-z0-9_]*$",
    )
    applicability: SlotApplicability
    applicability_evidence: str = Field(min_length=1, max_length=400)
    variants: list[LemmaFormVariant] = Field(default_factory=list, max_length=8)

    @field_validator("applicability_evidence")
    @classmethod
    def _validate_evidence(cls, value: str) -> str:
        if not value.strip() or value != value.strip():
            raise ValueError("applicability evidence must be trimmed and non-blank")
        return value

    @model_validator(mode="after")
    def _validate_state(self) -> LemmaSlotResult:
        publishable = self.applicability in {
            SlotApplicability.APPLICABLE,
            SlotApplicability.RARE_BUT_VALID,
        }
        if publishable != bool(self.variants):
            raise ValueError("only publishable applicability states may contain variants")
        identities = [
            (variant.variant_key, variant.language_register.value) for variant in self.variants
        ]
        if len(identities) != len(set(identities)):
            raise ValueError("slot variants must have unique key/register identities")
        return self


class GradationAlternation(StrictLLMOutput):
    """One strong/weak grade pair with full-paradigm surface evidence."""

    strong_grade: str = Field(min_length=1, max_length=40)
    weak_grade: str = Field(min_length=1, max_length=40)
    strong_example_fi: str = Field(min_length=1, max_length=120)
    weak_example_fi: str = Field(min_length=1, max_length=120)


class ConsonantGradationAssessment(StrictLLMOutput):
    """Lexeme-level assessment that is independent of the requested teaching subset."""

    status: ConsonantGradationStatus
    evidence_basis: Literal[
        "full_paradigm_analysis",
        "authoritative_lexicon",
        "not_applicable",
        "analysis_failed",
    ]
    explanation: str = Field(min_length=1, max_length=500)
    alternations: list[GradationAlternation] = Field(default_factory=list, max_length=4)

    @model_validator(mode="after")
    def _validate_assessment(self) -> ConsonantGradationAssessment:
        if self.status is ConsonantGradationStatus.PRESENT:
            if not self.alternations or self.evidence_basis in {
                "not_applicable",
                "analysis_failed",
            }:
                raise ValueError("present gradation requires full-paradigm evidence")
        elif self.alternations:
            raise ValueError("only present gradation may contain alternations")
        if (self.status is ConsonantGradationStatus.NOT_APPLICABLE) != (
            self.evidence_basis == "not_applicable"
        ):
            raise ValueError("not-applicable gradation must use matching evidence basis")
        if (self.status is ConsonantGradationStatus.GENERATION_ERROR) != (
            self.evidence_basis == "analysis_failed"
        ):
            raise ValueError("gradation generation error must use analysis_failed evidence")
        return self


class LemmaFormsOutput(StrictLLMOutput):
    """Complete per-slot projection plus a full-paradigm gradation assessment."""

    lemma: str = Field(min_length=1, max_length=80)
    lemma_type: str = Field(
        min_length=1,
        max_length=64,
        pattern=r"^[a-z][a-z0-9_]*$",
    )
    slot_results: list[LemmaSlotResult] = Field(min_length=1, max_length=128)
    consonant_gradation: ConsonantGradationAssessment

    @field_validator("lemma")
    @classmethod
    def _validate_lemma(cls, value: str) -> str:
        if value != value.strip() or not value.strip():
            raise ValueError("lemma must be trimmed and non-blank")
        return value

    @model_validator(mode="after")
    def _validate_forms(self) -> LemmaFormsOutput:
        slot_ids = [item.slot_id for item in self.slot_results]
        if len(slot_ids) != len(set(slot_ids)):
            raise ValueError("lemma form results must have unique slot ids")
        return self

    def surface_forms(self) -> list[str]:
        return [variant.form_fi for result in self.slot_results for variant in result.variants]

    @property
    def has_consonant_gradation(self) -> bool:
        return self.consonant_gradation.status is ConsonantGradationStatus.PRESENT
