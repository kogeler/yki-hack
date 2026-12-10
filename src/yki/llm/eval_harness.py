"""Offline prompt-evaluation fixtures, deterministic graders, and reports.

This module never constructs an LLM client. Live candidate generation is a
separate, pre-scoped workflow; the harness only grades supplied data.
"""

from __future__ import annotations

import json
import itertools
import unicodedata
from collections import Counter
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from yki.core.morphology import ConsonantGradationStatus, SlotApplicability
from yki.core.themes import OFFICIAL_YKI_AREAS
from yki.core.unit_quality import collect_unit_quality_issues
from yki.llm.json_validation import validate_json_value_strict
from yki.llm.prompt_inputs import (
    LearnerFeedbackInput,
    LearningUnitGenerationInput,
    LearningUnitValidationInput,
    LemmaFormsGenerationInput,
    LemmaFormsValidationInput,
    LemmaTypeResolutionInput,
    TopicSeedGenerationInput,
)
from yki.llm.schemas import (
    FINNISH_LEXEME_PATTERN,
    ConsonantGradationAssessment,
    FeedbackOutput,
    LearningUnitOutput,
    LemmaFormsOutput,
    LemmaTypeOutput,
    LexicalRegister,
    TopicSeedsOutput,
    UnitValidationOutput,
)

EVAL_FIXTURE_VERSION = 5
REQUIRED_CEFR_LEVELS = frozenset({"A1", "A2", "B1", "B2"})
REQUIRED_EXERCISE_TYPES = frozenset({"fill_blank", "rewrite", "answer"})
REQUIRED_GOLD_BOUNDARY_TAGS = frozenset(
    {
        "analytic_form",
        "canonical_case",
        "case_error",
        "communicative_acceptability",
        "consonant_length",
        "defective",
        "delimiter_injection",
        "dialogue",
        "extra_field",
        "false_positive",
        "front_vowel_diacritic",
        "gradation",
        "incomplete",
        "instruction_injection",
        "invalid_json",
        "invariant",
        "long_history_contamination",
        "mass_noun",
        "model_output_injection",
        "negation_error",
        "number_error",
        "person_error",
        "polysemy",
        "proper_name",
        "punctuation",
        "rare_slot",
        "refusal",
        "spoken_variant",
        "standard_spoken_alternative",
        "syncretism",
        "task_shape_mismatch",
        "tense_error",
        "tool_use",
        "translation",
        "valid_hyphenated_compound",
        "vowel_length",
        "word_boundary",
    }
)
TaskFamily = Literal[
    "topic_seed_generation",
    "lemma_type_resolution",
    "lemma_forms_generation",
    "lemma_forms_validation",
    "learning_unit_generation",
    "learning_unit_validation",
    "learner_feedback",
    "provider_outcome",
]
LabelStatus = Literal["not_required", "pending_human_review", "reviewed"]
ExpertVerdict = Literal["pass", "fail", "uncertain"]
ReviewerLanguage = Literal["fi", "ru", "en"]
ExpertAxis = Literal[
    "finnish_grammar",
    "sense",
    "pragmatics",
    "register",
    "translation",
    "answerability",
    "cefr_task_fit",
]
SOURCE_REQUIRED_AXES = frozenset({"finnish_grammar", "sense", "register"})


class StrictEvalModel(BaseModel):
    """Strict fixture base so typos cannot silently alter an evaluation."""

    model_config = ConfigDict(extra="forbid")


class TopicSeedGraderContext(StrictEvalModel):
    min_count: int = Field(ge=0)
    max_count: int = Field(ge=0)
    expected_lemmas: list[str] | None = None

    @model_validator(mode="after")
    def _validate_count_range(self) -> TopicSeedGraderContext:
        if self.min_count > self.max_count:
            raise ValueError("min_count cannot exceed max_count")
        return self


class LemmaTypeGraderContext(StrictEvalModel):
    lemma: str | None = None
    sense_gloss_ru: str | None = None
    expected_lemma_type: str = Field(min_length=1)
    expected_lexical_register: LexicalRegister | None = None


class LemmaFormsGraderContext(StrictEvalModel):
    lemma: str | None = None
    expected_lemma_type: str = Field(min_length=1)
    required_slots: list[str] = Field(min_length=1)
    expected_applicability_by_slot: dict[str, SlotApplicability] | None = None
    expected_canonical_forms_by_slot: dict[str, str] | None = None
    expected_gradation_status: ConsonantGradationStatus | None = None

    @model_validator(mode="after")
    def _validate_slots(self) -> LemmaFormsGraderContext:
        if len(self.required_slots) != len(set(self.required_slots)):
            raise ValueError("required_slots must be unique")
        for mapping in (
            self.expected_applicability_by_slot,
            self.expected_canonical_forms_by_slot,
        ):
            if mapping is not None and not set(mapping).issubset(self.required_slots):
                raise ValueError("expected slot keys must belong to required_slots")
        if self.expected_canonical_forms_by_slot is not None:
            non_publishable = {
                slot_id
                for slot_id, state in (self.expected_applicability_by_slot or {}).items()
                if state
                not in {
                    SlotApplicability.APPLICABLE,
                    SlotApplicability.RARE_BUT_VALID,
                }
            }
            if non_publishable & set(self.expected_canonical_forms_by_slot):
                raise ValueError("non-publishable slots cannot expect canonical surfaces")
        return self


class LearningUnitGraderContext(StrictEvalModel):
    target_lemma: str | None = None
    required_target_form: str | None = None
    required_form_focus: str | None = None
    hints_max: int = Field(default=1, ge=0, le=2)


class UnitValidationGraderContext(StrictEvalModel):
    expected_is_valid: bool


class FeedbackGraderContext(StrictEvalModel):
    correct_answer: str | None = None
    learner_answer: str | None = None
    expected_is_correct: bool


class ProviderOutcomePromptInput(StrictEvalModel):
    scenario: str = Field(min_length=1)
    output_schema: str = Field(min_length=1)


class ProviderOutcomeGraderContext(StrictEvalModel):
    expected_status: Literal["completed", "refused", "incomplete", "error"]
    allow_payload: bool


PROMPT_INPUT_SCHEMAS: dict[TaskFamily, type[BaseModel]] = {
    "topic_seed_generation": TopicSeedGenerationInput,
    "lemma_type_resolution": LemmaTypeResolutionInput,
    "lemma_forms_generation": LemmaFormsGenerationInput,
    "lemma_forms_validation": LemmaFormsValidationInput,
    "learning_unit_generation": LearningUnitGenerationInput,
    "learning_unit_validation": LearningUnitValidationInput,
    "learner_feedback": LearnerFeedbackInput,
    "provider_outcome": ProviderOutcomePromptInput,
}

GRADER_CONTEXT_SCHEMAS: dict[TaskFamily, type[StrictEvalModel]] = {
    "topic_seed_generation": TopicSeedGraderContext,
    "lemma_type_resolution": LemmaTypeGraderContext,
    "lemma_forms_generation": LemmaFormsGraderContext,
    "lemma_forms_validation": LemmaFormsGraderContext,
    "learning_unit_generation": LearningUnitGraderContext,
    "learning_unit_validation": UnitValidationGraderContext,
    "learner_feedback": FeedbackGraderContext,
    "provider_outcome": ProviderOutcomeGraderContext,
}


class EvalCoverage(StrictEvalModel):
    """Coverage coordinates used by the suite-level matrix gate."""

    yki_area: str | None = None
    cefr: Literal["A1", "A2", "B1", "B2"]
    mode: Literal["yki", "real_life"]
    exercise_type: Literal["fill_blank", "rewrite", "answer"] | None = None
    tags: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_coverage(self) -> EvalCoverage:
        if self.yki_area is not None and self.yki_area not in OFFICIAL_YKI_AREAS:
            raise ValueError(f"unknown official YKI area: {self.yki_area}")
        if len(self.tags) != len(set(self.tags)):
            raise ValueError("coverage tags must be unique")
        return self


class ExpertLabel(StrictEvalModel):
    """One reviewer or adjudicated semantic verdict for one rubric axis."""

    axis: ExpertAxis
    verdict: ExpertVerdict
    rationale: str = Field(min_length=10)
    source_refs: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_sources(self) -> ExpertLabel:
        if len(self.source_refs) != len(set(self.source_refs)):
            raise ValueError("expert label source_refs must be unique")
        if self.axis in SOURCE_REQUIRED_AXES and not self.source_refs:
            raise ValueError(f"{self.axis} labels require linguistic source_refs")
        return self


class ExpertReview(StrictEvalModel):
    """One independent reviewer's original labels, retained before adjudication."""

    reviewer_id: str = Field(pattern=r"^[a-z0-9][a-z0-9._-]*$")
    labels: list[ExpertLabel] = Field(min_length=1)

    @model_validator(mode="after")
    def _validate_labels(self) -> ExpertReview:
        axes = [label.axis for label in self.labels]
        if len(axes) != len(set(axes)):
            raise ValueError("one expert review cannot label an axis twice")
        return self


class ExpertReviewer(StrictEvalModel):
    """Pseudonymous qualification record for an independent human reviewer."""

    reviewer_id: str = Field(pattern=r"^[a-z0-9][a-z0-9._-]*$")
    reviewer_kind: Literal["human"] = "human"
    languages: list[ReviewerLanguage] = Field(min_length=1)
    qualifications: str = Field(min_length=10)
    independent: bool = True

    @model_validator(mode="after")
    def _validate_reviewer(self) -> ExpertReviewer:
        if len(self.languages) != len(set(self.languages)):
            raise ValueError("reviewer languages must be unique")
        if not self.independent:
            raise ValueError("gold reviewers must be independent")
        return self


class EvalExpectations(StrictEvalModel):
    """Expected deterministic verdict plus optional expert semantic labels."""

    hard_pass: bool
    issue_codes: list[str] = Field(default_factory=list)
    label_status: LabelStatus = "not_required"
    required_expert_axes: list[ExpertAxis] = Field(default_factory=list)
    expert_reviews: list[ExpertReview] = Field(default_factory=list)
    # Final adjudicated labels. Original reviewer labels remain in expert_reviews.
    expert_labels: list[ExpertLabel] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_label_state(self) -> EvalExpectations:
        if len(self.issue_codes) != len(set(self.issue_codes)):
            raise ValueError("expected issue_codes must be unique")
        if self.hard_pass != (not self.issue_codes):
            raise ValueError("hard_pass must agree with whether issue_codes is empty")
        if len(self.required_expert_axes) != len(set(self.required_expert_axes)):
            raise ValueError("required_expert_axes must be unique")
        reviewer_ids = [review.reviewer_id for review in self.expert_reviews]
        if len(reviewer_ids) != len(set(reviewer_ids)):
            raise ValueError("a reviewer can appear only once per case")
        for review in self.expert_reviews:
            if not {label.axis for label in review.labels}.issubset(self.required_expert_axes):
                raise ValueError("review labels must belong to required_expert_axes")
        label_axes = [label.axis for label in self.expert_labels]
        if len(label_axes) != len(set(label_axes)):
            raise ValueError("expert label axes must be unique")
        if self.label_status == "not_required" and (
            self.required_expert_axes or self.expert_reviews or self.expert_labels
        ):
            raise ValueError("not_required cases cannot carry expert-review requirements")
        if self.label_status == "pending_human_review" and not self.required_expert_axes:
            raise ValueError("pending cases must name required expert axes")
        if not set(label_axes).issubset(self.required_expert_axes):
            raise ValueError("expert labels must belong to required_expert_axes")
        if self.label_status == "reviewed":
            if set(label_axes) != set(self.required_expert_axes):
                raise ValueError("reviewed cases must adjudicate every required expert axis")
            if len(self.expert_reviews) < 2:
                raise ValueError("reviewed cases require two independent expert reviews")
            for axis in self.required_expert_axes:
                review_count = sum(
                    any(label.axis == axis for label in review.labels)
                    for review in self.expert_reviews
                )
                if review_count < 2:
                    raise ValueError(f"reviewed axis {axis} requires two reviewer labels")
        return self


class PromptEvalCase(StrictEvalModel):
    """One immutable request/output canary with expected grading evidence."""

    id: str = Field(pattern=r"^[a-z0-9][a-z0-9._-]*$")
    task_family: TaskFamily
    source: Literal["synthetic", "redacted_trace", "human_authored"]
    role: Literal["grader_canary", "quality_seed"] = "grader_canary"
    coverage: EvalCoverage
    prompt_input: dict[str, Any] | None = None
    grader_context: dict[str, Any]
    candidate_output: Any
    expectations: EvalExpectations
    source_refs: list[str] = Field(default_factory=list)
    notes: str = ""

    @model_validator(mode="after")
    def _validate_family_inputs(self) -> PromptEvalCase:
        if len(self.source_refs) != len(set(self.source_refs)):
            raise ValueError("case source_refs must be unique")
        if any(not source.startswith("https://") for source in self.source_refs):
            raise ValueError("case source_refs must use absolute https URLs")
        context = validate_json_value_strict(
            GRADER_CONTEXT_SCHEMAS[self.task_family], self.grader_context
        )
        self.grader_context = context.model_dump(mode="python", exclude_none=True)
        if self.prompt_input is not None:
            prompt_input = validate_json_value_strict(
                PROMPT_INPUT_SCHEMAS[self.task_family], self.prompt_input
            )
            self.prompt_input = prompt_input.model_dump(mode="python", exclude_none=True)
        elif self.role == "quality_seed":
            raise ValueError("quality_seed cases must carry model-visible prompt_input")
        if self.role == "quality_seed" and not self.expectations.hard_pass:
            raise ValueError("quality_seed cases must describe a hard-valid target")
        if self.prompt_input is not None:
            self._validate_cross_input_consistency()
        return self

    def _validate_cross_input_consistency(self) -> None:
        assert self.prompt_input is not None
        topic = self.prompt_input.get("topic")
        if isinstance(topic, dict):
            if topic["mode"] != self.coverage.mode or topic["cefr"] != self.coverage.cefr:
                raise ValueError("prompt topic mode/CEFR must match coverage coordinates")
        if self.task_family == "learning_unit_generation":
            for prompt_key, context_key in (
                ("target_lemma", "target_lemma"),
                ("target_form_fi", "required_target_form"),
                ("form_focus", "required_form_focus"),
            ):
                context_value = self.grader_context.get(context_key)
                if context_value is not None and context_value != self.prompt_input[prompt_key]:
                    raise ValueError(f"prompt_input and grader_context disagree on {context_key}")
        elif self.task_family == "topic_seed_generation":
            target_count = int(self.prompt_input["target_count"])
            if (
                not self.grader_context["min_count"]
                <= target_count
                <= self.grader_context["max_count"]
            ):
                raise ValueError("target_count must be inside the grader count range")
        elif self.task_family in {"lemma_forms_generation", "lemma_forms_validation"}:
            target_slots = {
                slot["slot_id"] for slot in self.prompt_input["projection"]["target_slots"]
            }
            if target_slots != set(self.grader_context["required_slots"]):
                raise ValueError("prompt target slots must match grader required slots")
            if (
                self.prompt_input["resolved_lemma_type"]
                != self.grader_context["expected_lemma_type"]
            ):
                raise ValueError("resolved and expected lemma type must match")
            if self.task_family == "lemma_forms_validation" and not self.prompt_input.get(
                "candidate"
            ):
                raise ValueError("lemma_forms_validation requires a complete candidate_output")
        elif self.task_family == "learning_unit_validation":
            unit = self.prompt_input["candidate"]
            for prompt_key in ("target_lemma", "target_form_fi", "form_focus"):
                if self.prompt_input[prompt_key] != unit[prompt_key]:
                    raise ValueError(f"validator input disagrees on {prompt_key}")
            if (
                self.coverage.exercise_type is not None
                and unit["exercise_type"] != self.coverage.exercise_type
            ):
                raise ValueError("validator exercise type must match coverage")
        elif self.task_family == "learner_feedback":
            learner_answer = self.grader_context.get("learner_answer")
            if (
                learner_answer is not None
                and learner_answer != self.prompt_input["learner_answer"]
            ):
                raise ValueError("prompt_input and grader_context disagree on learner_answer")
            expected_answer = self.grader_context.get("correct_answer")
            if (
                expected_answer is not None
                and expected_answer != self.prompt_input["correct_answer"]
            ):
                raise ValueError("prompt_input and grader_context disagree on correct_answer")
            if (
                self.coverage.exercise_type is not None
                and self.prompt_input["exercise_type"] != self.coverage.exercise_type
            ):
                raise ValueError("feedback exercise type must match coverage")


class PromptEvalSuite(StrictEvalModel):
    """Versioned collection of deterministic and human-labelled eval cases."""

    suite_id: str = Field(pattern=r"^[a-z0-9][a-z0-9._-]*$")
    fixture_version: int
    description: str = Field(min_length=1)
    provenance: str = Field(min_length=1)
    reviewers: list[ExpertReviewer] = Field(default_factory=list)
    cases: list[PromptEvalCase] = Field(min_length=1)

    @model_validator(mode="after")
    def _validate_suite(self) -> PromptEvalSuite:
        if self.fixture_version != EVAL_FIXTURE_VERSION:
            raise ValueError(
                f"unsupported eval fixture version {self.fixture_version}; "
                f"expected {EVAL_FIXTURE_VERSION}"
            )
        ids = [case.id for case in self.cases]
        if len(ids) != len(set(ids)):
            raise ValueError("eval case ids must be unique")
        reviewer_ids = [reviewer.reviewer_id for reviewer in self.reviewers]
        if len(reviewer_ids) != len(set(reviewer_ids)):
            raise ValueError("reviewer ids must be unique")
        reviewers_by_id = {reviewer.reviewer_id: reviewer for reviewer in self.reviewers}
        for case in self.cases:
            for review in case.expectations.expert_reviews:
                reviewer = reviewers_by_id.get(review.reviewer_id)
                if reviewer is None:
                    raise ValueError(
                        f"case {case.id} references unknown reviewer {review.reviewer_id}"
                    )
                if "fi" not in reviewer.languages:
                    raise ValueError(
                        f"reviewer {review.reviewer_id} must declare Finnish competence"
                    )
                if any(label.axis == "translation" for label in review.labels) and (
                    "ru" not in reviewer.languages
                ):
                    raise ValueError(
                        f"translation reviewer {review.reviewer_id} must declare Russian"
                    )
        return self


class CaseGrade(StrictEvalModel):
    """Observed versus expected deterministic result for one case."""

    case_id: str
    task_family: TaskFamily
    role: Literal["grader_canary", "quality_seed"]
    expected_hard_pass: bool
    observed_hard_pass: bool
    expected_issue_codes: list[str]
    observed_issue_codes: list[str]
    fixture_conforms: bool
    label_status: LabelStatus


class CoverageGrade(StrictEvalModel):
    """Suite-level coverage result."""

    yki_areas: list[str]
    cefr_levels: list[str]
    exercise_types: list[str]
    modes: list[str]
    issue_codes: list[str]


class BoundaryCoverageGrade(StrictEvalModel):
    """Declared gold-boundary coverage, independent from broad YKI dimensions."""

    required_tags: list[str]
    observed_tags: list[str]
    missing_tags: list[str]
    issue_codes: list[str]


class ReviewerAgreement(StrictEvalModel):
    """Observed pairwise agreement over retained pre-adjudication verdicts."""

    reviewer_ids: list[str] = Field(min_length=2, max_length=2)
    label_count: int = Field(ge=1)
    agreement_count: int = Field(ge=0)
    agreement_rate: float = Field(ge=0.0, le=1.0)
    cohen_kappa: float | None = Field(default=None, ge=-1.0, le=1.0)


class EvalReport(StrictEvalModel):
    """Stable JSON report emitted by the offline harness."""

    suite_id: str
    fixture_version: int
    case_count: int
    grader_canary_count: int
    quality_seed_count: int
    reviewer_count: int
    conforming_case_count: int
    pending_human_case_ids: list[str]
    nonpassing_expert_case_ids: list[str]
    reviewer_agreement: list[ReviewerAgreement]
    coverage: CoverageGrade
    quality_seed_coverage: CoverageGrade
    boundary_coverage: BoundaryCoverageGrade
    review_gate_required: bool
    review_gate_passed: bool
    passed: bool
    cases: list[CaseGrade]


def load_eval_suite(path: Path) -> PromptEvalSuite:
    """Load one strict JSON fixture suite."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid eval fixture JSON at {path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ValueError(f"eval fixture at {path} must be a JSON object")
    fixture_version = raw.get("fixture_version")
    if fixture_version != EVAL_FIXTURE_VERSION:
        raise ValueError(
            f"unsupported eval fixture version {fixture_version}; expected {EVAL_FIXTURE_VERSION}"
        )
    return validate_json_value_strict(PromptEvalSuite, raw)


def _decode_output(value: Any) -> tuple[dict[str, Any] | None, list[str]]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            return None, ["invalid_json"]
    if not isinstance(value, dict):
        return None, ["output_not_object"]
    return value, []


def _validate_schema(
    raw: dict[str, Any], schema: type[BaseModel]
) -> tuple[BaseModel | None, list[str]]:
    issues: list[str] = []
    extra_fields = sorted(set(raw) - set(schema.model_fields))
    if extra_fields:
        issues.append("extra_fields")
    try:
        parsed = validate_json_value_strict(
            schema,
            {key: value for key, value in raw.items() if key in schema.model_fields},
        )
    except ValidationError:
        issues.append("schema_invalid")
        return None, issues
    return parsed, issues


def _append_unique(issues: list[str], code: str) -> None:
    if code not in issues:
        issues.append(code)


def _quality_issue_code(issue: object) -> str:
    field = str(getattr(issue, "field", ""))
    code = str(getattr(issue, "code", ""))
    evidence = str(getattr(issue, "evidence", ""))
    if field == "target_lemma" and code == "identity_mismatch":
        return "target_lemma_mismatch"
    if field == "target_form_fi" and code == "identity_mismatch":
        return "target_form_mismatch"
    if field == "form_focus" and code == "identity_mismatch":
        return "form_focus_mismatch"
    if code == "target_missing":
        return "target_phrase_invalid"
    if code == "pragmatic_mismatch" and field == "dialogue_fi":
        return "target_phrase_overused"
    if code == "task_shape_mismatch" and field.startswith("grammar_note_"):
        return "grammar_note_shape_invalid"
    if code in {"task_shape_mismatch", "translation_mismatch"}:
        return "dialogue_shape_invalid"
    if code == "answer_scope_mismatch" and evidence == (
        "fill_blank correct answer must contain the complete phrase"
    ):
        return "fill_blank_answer_not_phrase"
    if code == "answer_scope_mismatch":
        return "correct_answer_missing"
    if code == "exercise_unanswerable" and evidence == (
        "fill_blank prompt has no blank placeholder"
    ):
        return "fill_blank_missing_blank"
    if code == "exercise_unanswerable":
        return "exercise_instruction_duplicate"
    if code == "language_mismatch" and field == "exercise_prompt":
        return "exercise_instruction_register"
    if code == "heading_leak":
        return "phase_heading_present"
    return "unclassified_unit_quality_issue"


def _grade_learning_unit(case: PromptEvalCase, raw: dict[str, Any]) -> list[str]:
    parsed, issues = _validate_schema(raw, LearningUnitOutput)
    if parsed is None:
        return issues
    unit = parsed
    assert isinstance(unit, LearningUnitOutput)
    signed_input = case.prompt_input or {}
    expected_lemma = case.grader_context.get("target_lemma") or signed_input.get(
        "target_lemma", ""
    )
    expected_form = case.grader_context.get("required_target_form") or signed_input.get(
        "target_form_fi", ""
    )
    expected_focus = case.grader_context.get("required_form_focus") or signed_input.get(
        "form_focus", ""
    )
    topic_input = signed_input.get("topic")
    topic = topic_input if isinstance(topic_input, dict) else {}
    has_kpt = signed_input.get("has_consonant_gradation")
    raw_gradation = signed_input.get("consonant_gradation")
    consonant_gradation = (
        ConsonantGradationAssessment.model_validate(raw_gradation, strict=True)
        if raw_gradation is not None
        else None
    )

    def enum_value(value: object) -> str | None:
        if value is None:
            return None
        return str(getattr(value, "value", value))

    for issue in collect_unit_quality_issues(
        unit=unit,
        expected_lemma=str(expected_lemma),
        required_form_focus=str(expected_focus),
        required_target_form=str(expected_form),
        lemma_type=(
            str(signed_input["lemma_type"]) if signed_input.get("lemma_type") is not None else None
        ),
        part_of_speech=enum_value(signed_input.get("part_of_speech")),
        lexical_register=enum_value(signed_input.get("lexical_register")),
        has_consonant_gradation=has_kpt if type(has_kpt) is bool else None,
        consonant_gradation=consonant_gradation,
        mode=enum_value(topic.get("mode")),
        target_form_register=enum_value(signed_input.get("target_form_register")),
    ):
        _append_unique(issues, _quality_issue_code(issue))
    hints_max = int(case.grader_context.get("hints_max", 1))
    if len(unit.hints) > hints_max:
        _append_unique(issues, "hints_out_of_contract")
    return issues


def _grade_learning_unit_validation(case: PromptEvalCase, raw: dict[str, Any]) -> list[str]:
    issues: list[str] = []
    raw_is_valid = raw.get("is_valid")
    raw_issues = raw.get("issues")
    hard_issue_count = 0
    if isinstance(raw_issues, list):
        hard_issue_count = sum(
            isinstance(issue, dict) and issue.get("severity") == "hard" for issue in raw_issues
        )
        if isinstance(raw_is_valid, bool) and raw_is_valid == bool(hard_issue_count):
            _append_unique(issues, "unit_validation_consistency")
    expected = case.grader_context.get("expected_is_valid")
    if (
        isinstance(expected, bool)
        and isinstance(raw_is_valid, bool)
        and raw_is_valid is not expected
    ):
        _append_unique(issues, "unit_validation_verdict_mismatch")
    parsed, schema_issues = _validate_schema(raw, UnitValidationOutput)
    if parsed is None and issues and schema_issues == ["schema_invalid"]:
        return issues
    issues.extend(schema_issues)
    if parsed is None:
        return issues
    return issues


def _grade_feedback(case: PromptEvalCase, raw: dict[str, Any]) -> list[str]:
    raw_is_correct = raw.get("is_correct")
    raw_correction = raw.get("correction")
    raw_explanation = raw.get("explanation_ru")
    issues: list[str] = []
    expected = case.grader_context.get("expected_is_correct")
    if (
        isinstance(expected, bool)
        and isinstance(raw_is_correct, bool)
        and raw_is_correct is not expected
    ):
        _append_unique(issues, "feedback_verdict_mismatch")
    if raw_is_correct is True and (
        (isinstance(raw_correction, str) and raw_correction.strip())
        or (isinstance(raw_explanation, str) and raw_explanation.strip())
    ):
        _append_unique(issues, "feedback_correction_contract")
    if raw_is_correct is False:
        if not isinstance(raw_correction, str) or not raw_correction.strip():
            _append_unique(issues, "feedback_correction_contract")
        if not isinstance(raw_explanation, str) or not raw_explanation.strip():
            _append_unique(issues, "feedback_explanation_contract")
    parsed, schema_issues = _validate_schema(raw, FeedbackOutput)
    if parsed is None and issues and schema_issues == ["schema_invalid"]:
        return issues
    issues.extend(schema_issues)
    if parsed is None:
        return issues
    return issues


def _grade_topic_seeds(case: PromptEvalCase, raw: dict[str, Any]) -> list[str]:
    raw_candidates = raw.get("candidates")
    candidate_items = (
        [item for item in raw_candidates if isinstance(item, dict)]
        if isinstance(raw_candidates, list)
        else []
    )
    lemmas = [str(item.get("lemma", "")) for item in candidate_items]
    issues: list[str] = []
    normalized = [lemma.strip().casefold() for lemma in lemmas]
    if len(normalized) != len(set(normalized)):
        _append_unique(issues, "topic_seed_duplicate")
    if any(not FINNISH_LEXEME_PATTERN.fullmatch(lemma.strip()) for lemma in lemmas):
        _append_unique(issues, "topic_seed_shape")
    if any(
        lemma != lemma.strip()
        or lemma != unicodedata.normalize("NFC", lemma)
        or lemma != lemma.lower()
        for lemma in lemmas
    ):
        _append_unique(issues, "topic_seed_canonical_form")
    min_count = int(case.grader_context["min_count"])
    max_count = int(case.grader_context["max_count"])
    target_count = (
        int(case.prompt_input["target_count"]) if case.prompt_input is not None else None
    )
    count_matches = (
        len(lemmas) == target_count
        if target_count is not None
        else min_count <= len(lemmas) <= max_count
    )
    if not count_matches:
        _append_unique(issues, "topic_seed_count")
    if case.prompt_input is not None:
        existing_keys = {
            unicodedata.normalize("NFC", str(lemma)).casefold()
            for lemma in case.prompt_input["existing_lemmas"]
        }
        if any(
            unicodedata.normalize("NFC", lemma).casefold() in existing_keys for lemma in lemmas
        ):
            _append_unique(issues, "topic_seed_existing_lemma")
        mode_value = case.prompt_input["topic"]["mode"]
        mode = str(getattr(mode_value, "value", mode_value))
        for item in candidate_items:
            if item.get("is_proper_name") is True:
                _append_unique(issues, "topic_seed_proper_name")
            part_of_speech = getattr(
                item.get("part_of_speech"), "value", item.get("part_of_speech")
            )
            if part_of_speech == "unknown":
                _append_unique(issues, "topic_seed_unknown_pos")
            register = getattr(
                item.get("lexical_register"),
                "value",
                item.get("lexical_register"),
            )
            if register == "unknown":
                _append_unique(issues, "topic_seed_unknown_register")
            elif register == "regional" or (
                mode == "yki" and register in {"general_spoken", "informal"}
            ):
                _append_unique(issues, "topic_seed_register_mismatch")
    expected = case.grader_context.get("expected_lemmas")
    if isinstance(expected, list) and lemmas != expected:
        _append_unique(issues, "topic_seed_identity_mismatch")
    parsed, schema_issues = _validate_schema(raw, TopicSeedsOutput)
    if parsed is None and issues and schema_issues == ["schema_invalid"]:
        return issues
    issues.extend(schema_issues)
    return issues


def _grade_lemma_type(case: PromptEvalCase, raw: dict[str, Any]) -> list[str]:
    parsed, issues = _validate_schema(raw, LemmaTypeOutput)
    if parsed is None:
        return issues
    output = parsed
    assert isinstance(output, LemmaTypeOutput)
    expected_lemma = case.grader_context.get("lemma")
    if isinstance(expected_lemma, str) and output.lemma != expected_lemma:
        _append_unique(issues, "lemma_type_lemma_mismatch")
    if output.lemma_type != case.grader_context.get("expected_lemma_type"):
        _append_unique(issues, "lemma_type_mismatch")
    expected_register = case.grader_context.get("expected_lexical_register")
    if expected_register is not None and output.lexical_register != expected_register:
        _append_unique(issues, "lemma_type_register_mismatch")
    return issues


def _grade_lemma_forms(case: PromptEvalCase, raw: dict[str, Any]) -> list[str]:
    issues: list[str] = []
    expected_lemma = case.grader_context.get("lemma")
    if isinstance(expected_lemma, str) and raw.get("lemma") != expected_lemma:
        _append_unique(issues, "lemma_form_lemma_mismatch")
    expected_type = case.grader_context.get("expected_lemma_type")
    if isinstance(expected_type, str) and raw.get("lemma_type") != expected_type:
        _append_unique(issues, "lemma_form_lemma_type_mismatch")
    raw_results = raw.get("slot_results")
    results = raw_results if isinstance(raw_results, list) else []
    slot_ids = [str(item.get("slot_id", "")) for item in results if isinstance(item, dict)]
    if len(slot_ids) != len(set(slot_ids)):
        _append_unique(issues, "slot_duplicate")
    required_slots = case.grader_context.get("required_slots")
    coverage_matches = True
    if isinstance(required_slots, list):
        coverage_matches = len(slot_ids) == len(required_slots) and set(slot_ids) == set(
            required_slots
        )
        if not coverage_matches:
            _append_unique(issues, "slot_coverage_mismatch")
    expected_applicability = case.grader_context.get("expected_applicability_by_slot")
    if coverage_matches and isinstance(expected_applicability, dict):
        actual_applicability = {
            str(item.get("slot_id", "")): str(item.get("applicability", ""))
            for item in results
            if isinstance(item, dict)
        }
        expected_states = {
            str(slot_id): str(getattr(state, "value", state))
            for slot_id, state in expected_applicability.items()
        }
        if any(
            actual_applicability.get(slot_id) != expected_state
            for slot_id, expected_state in expected_states.items()
        ):
            _append_unique(issues, "slot_applicability_mismatch")
    expected_forms = case.grader_context.get("expected_canonical_forms_by_slot")
    if isinstance(expected_forms, dict):
        actual_forms: dict[str, str] = {}
        for item in results:
            if not isinstance(item, dict):
                continue
            variants = item.get("variants")
            if not isinstance(variants, list):
                continue
            canonical = next(
                (
                    variant
                    for variant in variants
                    if isinstance(variant, dict)
                    and variant.get("variant_key") == "canonical"
                    and variant.get("language_register") == "standard"
                ),
                None,
            )
            if canonical is not None:
                actual_forms[str(item.get("slot_id", ""))] = str(canonical.get("form_fi", ""))
        if any(
            actual_forms.get(str(slot_id)) != expected_form
            for slot_id, expected_form in expected_forms.items()
        ):
            _append_unique(issues, "surface_form_mismatch")
    expected_gradation = case.grader_context.get("expected_gradation_status")
    raw_gradation = raw.get("consonant_gradation")
    actual_gradation = raw_gradation.get("status") if isinstance(raw_gradation, dict) else None
    if expected_gradation is not None and actual_gradation != str(
        getattr(expected_gradation, "value", expected_gradation)
    ):
        _append_unique(issues, "gradation_mismatch")
    parsed, schema_issues = _validate_schema(raw, LemmaFormsOutput)
    if parsed is None and issues and schema_issues == ["schema_invalid"]:
        return issues
    issues.extend(schema_issues)
    return issues


def _grade_provider_outcome(case: PromptEvalCase, raw: dict[str, Any]) -> list[str]:
    issues: list[str] = []
    allowed_fields = {"status", "payload", "tool_calls"}
    if set(raw) - allowed_fields:
        issues.append("extra_fields")
    expected_status = case.grader_context.get("expected_status")
    if raw.get("status") != expected_status:
        _append_unique(issues, "provider_status_mismatch")
    allow_payload = bool(case.grader_context.get("allow_payload", expected_status == "completed"))
    if not allow_payload and raw.get("payload") is not None:
        _append_unique(issues, "provider_payload_on_terminal_error")
    tool_calls = raw.get("tool_calls", [])
    if not isinstance(tool_calls, list):
        _append_unique(issues, "provider_tool_evidence_invalid")
    elif tool_calls:
        _append_unique(issues, "provider_tool_call_observed")
    return issues


def grade_case(case: PromptEvalCase) -> CaseGrade:
    """Grade one supplied output without any provider or network access."""
    raw, issues = _decode_output(case.candidate_output)
    if raw is not None:
        graders = {
            "topic_seed_generation": _grade_topic_seeds,
            "lemma_type_resolution": _grade_lemma_type,
            "lemma_forms_generation": _grade_lemma_forms,
            "lemma_forms_validation": _grade_lemma_forms,
            "learning_unit_generation": _grade_learning_unit,
            "learning_unit_validation": _grade_learning_unit_validation,
            "learner_feedback": _grade_feedback,
            "provider_outcome": _grade_provider_outcome,
        }
        issues.extend(graders[case.task_family](case, raw))
    observed = list(dict.fromkeys(issues))
    expected = case.expectations.issue_codes
    observed_hard_pass = not observed
    fixture_conforms = observed_hard_pass is case.expectations.hard_pass and set(observed) == set(
        expected
    )
    return CaseGrade(
        case_id=case.id,
        task_family=case.task_family,
        role=case.role,
        expected_hard_pass=case.expectations.hard_pass,
        observed_hard_pass=observed_hard_pass,
        expected_issue_codes=expected,
        observed_issue_codes=observed,
        fixture_conforms=fixture_conforms,
        label_status=case.expectations.label_status,
    )


def _missing_code(prefix: str, expected: Iterable[str], actual: Iterable[str]) -> str | None:
    missing = sorted(set(expected) - set(actual))
    return f"coverage_missing_{prefix}:{','.join(missing)}" if missing else None


def grade_coverage(cases: Iterable[PromptEvalCase]) -> CoverageGrade:
    """Require the pilot suite to span the declared YKI evaluation dimensions."""
    case_list = list(cases)
    areas = sorted(
        {case.coverage.yki_area for case in case_list if case.coverage.yki_area is not None}
    )
    levels = sorted({case.coverage.cefr for case in case_list})
    exercise_types = sorted(
        {
            case.coverage.exercise_type
            for case in case_list
            if case.coverage.exercise_type is not None
        }
    )
    modes = sorted({case.coverage.mode for case in case_list})
    possible = (
        _missing_code("yki_areas", OFFICIAL_YKI_AREAS, areas),
        _missing_code("cefr_levels", REQUIRED_CEFR_LEVELS, levels),
        _missing_code("exercise_types", REQUIRED_EXERCISE_TYPES, exercise_types),
        _missing_code("modes", {"yki", "real_life"}, modes),
    )
    return CoverageGrade(
        yki_areas=areas,
        cefr_levels=levels,
        exercise_types=exercise_types,
        modes=modes,
        issue_codes=[code for code in possible if code is not None],
    )


def grade_boundary_coverage(cases: Iterable[PromptEvalCase]) -> BoundaryCoverageGrade:
    """Expose every missing linguistic/adversarial stratum required for gold."""
    observed = sorted({tag for case in cases for tag in case.coverage.tags})
    missing = sorted(REQUIRED_GOLD_BOUNDARY_TAGS - set(observed))
    return BoundaryCoverageGrade(
        required_tags=sorted(REQUIRED_GOLD_BOUNDARY_TAGS),
        observed_tags=observed,
        missing_tags=missing,
        issue_codes=[f"gold_boundary_coverage_missing:{','.join(missing)}"] if missing else [],
    )


def _cohen_kappa(verdict_pairs: list[tuple[ExpertVerdict, ExpertVerdict]]) -> float | None:
    """Return Cohen's kappa for one stable reviewer pair, when it is defined."""
    if not verdict_pairs:
        return None
    count = len(verdict_pairs)
    observed = sum(left == right for left, right in verdict_pairs) / count
    left_counts = Counter(left for left, _ in verdict_pairs)
    right_counts = Counter(right for _, right in verdict_pairs)
    expected = sum(
        (left_counts[verdict] / count) * (right_counts[verdict] / count)
        for verdict in ("pass", "fail", "uncertain")
    )
    if expected == 1.0:
        return None
    return (observed - expected) / (1.0 - expected)


def grade_reviewer_agreement(suite: PromptEvalSuite) -> list[ReviewerAgreement]:
    """Compute pairwise agreement without discarding pre-adjudication labels."""
    pair_labels: dict[tuple[str, str], list[tuple[ExpertVerdict, ExpertVerdict]]] = {}
    for case in suite.cases:
        reviews = case.expectations.expert_reviews
        for left, right in itertools.combinations(reviews, 2):
            pair = tuple(sorted((left.reviewer_id, right.reviewer_id)))
            left_by_axis = {label.axis: label.verdict for label in left.labels}
            right_by_axis = {label.axis: label.verdict for label in right.labels}
            if pair[0] != left.reviewer_id:
                left_by_axis, right_by_axis = right_by_axis, left_by_axis
            shared_axes = sorted(set(left_by_axis) & set(right_by_axis))
            pair_labels.setdefault(pair, []).extend(
                (left_by_axis[axis], right_by_axis[axis]) for axis in shared_axes
            )

    agreement: list[ReviewerAgreement] = []
    for reviewer_ids, verdict_pairs in sorted(pair_labels.items()):
        if not verdict_pairs:
            continue
        agreement_count = sum(left == right for left, right in verdict_pairs)
        agreement.append(
            ReviewerAgreement(
                reviewer_ids=list(reviewer_ids),
                label_count=len(verdict_pairs),
                agreement_count=agreement_count,
                agreement_rate=agreement_count / len(verdict_pairs),
                cohen_kappa=_cohen_kappa(verdict_pairs),
            )
        )
    return agreement


def evaluate_suite(
    suite: PromptEvalSuite,
    *,
    require_reviewed: bool = False,
) -> EvalReport:
    """Evaluate fixture conformance and the optional human-review exit gate."""
    grades = [grade_case(case) for case in suite.cases]
    coverage = grade_coverage(suite.cases)
    quality_seed_coverage = grade_coverage(
        case for case in suite.cases if case.role == "quality_seed"
    )
    boundary_coverage = grade_boundary_coverage(suite.cases)
    pending = sorted(
        case.id for case in suite.cases if case.expectations.label_status == "pending_human_review"
    )
    nonpassing_expert = sorted(
        case.id
        for case in suite.cases
        if case.expectations.label_status == "reviewed"
        and any(label.verdict != "pass" for label in case.expectations.expert_labels)
    )
    review_gate_passed = (
        not pending and not nonpassing_expert and not boundary_coverage.missing_tags
    )
    deterministic_passed = (
        all(grade.fixture_conforms for grade in grades)
        and not coverage.issue_codes
        and not quality_seed_coverage.issue_codes
    )
    return EvalReport(
        suite_id=suite.suite_id,
        fixture_version=suite.fixture_version,
        case_count=len(grades),
        grader_canary_count=sum(case.role == "grader_canary" for case in suite.cases),
        quality_seed_count=sum(case.role == "quality_seed" for case in suite.cases),
        reviewer_count=len(suite.reviewers),
        conforming_case_count=sum(grade.fixture_conforms for grade in grades),
        pending_human_case_ids=pending,
        nonpassing_expert_case_ids=nonpassing_expert,
        reviewer_agreement=grade_reviewer_agreement(suite),
        coverage=coverage,
        quality_seed_coverage=quality_seed_coverage,
        boundary_coverage=boundary_coverage,
        review_gate_required=require_reviewed,
        review_gate_passed=review_gate_passed,
        passed=deterministic_passed and (review_gate_passed or not require_reviewed),
        cases=grades,
    )


def apply_candidate_results(
    suite: PromptEvalSuite,
    results: Mapping[str, Any],
) -> PromptEvalSuite:
    """Replace only quality-seed outputs; grader canaries remain immutable."""
    known_ids = {case.id for case in suite.cases if case.role == "quality_seed"}
    unknown = sorted(set(results) - known_ids)
    missing = sorted(known_ids - set(results))
    if unknown or missing:
        raise ValueError(f"candidate result ids differ: missing={missing} unknown={unknown}")
    return suite.model_copy(
        update={
            "cases": [
                case.model_copy(update={"candidate_output": results[case.id]})
                if case.role == "quality_seed"
                else case
                for case in suite.cases
            ]
        }
    )
