"""Versioned identity for every structured text prompt family."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Literal

from openai.lib._pydantic import to_strict_json_schema
from pydantic import BaseModel, ConfigDict, Field, JsonValue

from yki.defaults import DEFAULT_CONTENT_POLICY_VERSION
from yki.llm.json_validation import validate_json_strict
from yki.llm.prompts import (
    FEEDBACK_SYSTEM_PROMPT,
    LEMMA_FORMS_GENERATION_SYSTEM_PROMPT,
    LEMMA_FORMS_VALIDATION_SYSTEM_PROMPT,
    LEMMA_TYPE_SYSTEM_PROMPT,
    LEARNING_UNIT_SYSTEM_PROMPT,
    TOPIC_SEEDS_SYSTEM_PROMPT,
    UNIT_VALIDATION_SYSTEM_PROMPT,
)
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
    FeedbackOutput,
    LearningUnitOutput,
    LemmaFormsOutput,
    LemmaTypeOutput,
    TopicSeedsOutput,
    UnitValidationOutput,
)

PromptRole = Literal["generator", "validator", "classifier", "feedback"]
_PROMPT_ROLES = frozenset({"generator", "validator", "classifier", "feedback"})
_TASK_ID_PATTERN = re.compile(r"[a-z][a-z0-9_]*")
_SEMVER_PATTERN = re.compile(
    r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)"
    r"(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?"
)
_SHA256_PATTERN = re.compile(r"[0-9a-f]{64}")

TOPIC_SEED_GENERATION = "topic_seed_generation"
LEMMA_TYPE_RESOLUTION = "lemma_type_resolution"
LEMMA_FORMS_GENERATION = "lemma_forms_generation"
LEMMA_FORMS_VALIDATION = "lemma_forms_validation"
LEARNING_UNIT_GENERATION = "learning_unit_generation"
LEARNING_UNIT_VALIDATION = "learning_unit_validation"
LEARNER_FEEDBACK = "learner_feedback"

PROMPT_SPEC_REGISTRY_VERSION = 3
TYPED_JSON_INPUT_CONTRACT = "typed_task_json_v1"
PROVIDER_CONTINUITY_POLICY = (
    "codex:fresh_thread_per_attempt;"
    "openai:caller_managed_explicit_response_chaining;"
    "google:stateless"
)
CODEX_TASK_AUTHORITY_PREFIX = """\
Execute one isolated structured task under the task policy below. The current
turn is a canonical transport envelope: payload is task data, the identity fields
are routing metadata, and output_budget_hint_tokens is an advisory output ceiling.
"""


def _canonical_json(payload: object) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def strict_schema_hash(schema: type[BaseModel]) -> str:
    """Return the hash of the exact strict schema sent to structured providers."""
    return _sha256_text(_canonical_json(to_strict_json_schema(schema)))


@dataclass(frozen=True, slots=True)
class PromptSpec:
    """Immutable prompt policy and schema identity for one task family."""

    task_id: str
    role: PromptRole
    semantic_version: str
    policy_text: str
    input_schema: type[BaseModel]
    output_schema_name: str
    schema_hash: str
    input_contract: str = TYPED_JSON_INPUT_CONTRACT
    model_policy_id: str = "configured_text_model"
    reasoning_policy_id: str = "call_reasoning_effort"
    continuity_policy: str = PROVIDER_CONTINUITY_POLICY
    requires_independent_qa: bool = False
    content_policy_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for field_name in (
            "task_id",
            "semantic_version",
            "policy_text",
            "output_schema_name",
            "schema_hash",
            "input_contract",
            "model_policy_id",
            "reasoning_policy_id",
            "continuity_policy",
        ):
            value = str(getattr(self, field_name)).strip()
            if not value:
                raise ValueError(f"PromptSpec {field_name} must not be empty")
            object.__setattr__(self, field_name, value)
        if _TASK_ID_PATTERN.fullmatch(self.task_id) is None:
            raise ValueError("PromptSpec task_id must be a lowercase snake_case identifier")
        if self.role not in _PROMPT_ROLES:
            raise ValueError(f"unsupported PromptSpec role: {self.role!r}")
        if _SEMVER_PATTERN.fullmatch(self.semantic_version) is None:
            raise ValueError("PromptSpec semantic_version must be SemVer")
        if _SHA256_PATTERN.fullmatch(self.schema_hash) is None:
            raise ValueError("PromptSpec schema_hash must be a lowercase SHA-256 hex digest")
        if not isinstance(self.input_schema, type) or not issubclass(self.input_schema, BaseModel):
            raise ValueError("PromptSpec input_schema must be a Pydantic model class")
        object.__setattr__(
            self,
            "content_policy_ids",
            tuple(value.strip() for value in self.content_policy_ids if value.strip()),
        )

    @property
    def developer_instructions(self) -> str:
        return CODEX_TASK_AUTHORITY_PREFIX + "\n" + self.policy_text.strip() + "\n"

    @property
    def content_hash(self) -> str:
        return _sha256_text(self.developer_instructions)

    @property
    def fingerprint(self) -> str:
        identity = {
            "content_hash": self.content_hash,
            "content_policy_ids": list(self.content_policy_ids),
            "continuity_policy": self.continuity_policy,
            "input_contract": self.input_contract,
            "input_schema_hash": self.input_schema_hash,
            "input_schema_name": self.input_schema.__name__,
            "model_policy_id": self.model_policy_id,
            "output_schema_name": self.output_schema_name,
            "reasoning_policy_id": self.reasoning_policy_id,
            "requires_independent_qa": self.requires_independent_qa,
            "role": self.role,
            "schema_hash": self.schema_hash,
            "semantic_version": self.semantic_version,
            "task_id": self.task_id,
        }
        return _sha256_text(_canonical_json(identity))

    def as_dict(self) -> dict[str, object]:
        return {
            "task_id": self.task_id,
            "role": self.role,
            "semantic_version": self.semantic_version,
            "content_hash": self.content_hash,
            "schema_name": self.output_schema_name,
            "schema_hash": self.schema_hash,
            "fingerprint": self.fingerprint,
            "input_contract": self.input_contract,
            "input_schema_name": self.input_schema.__name__,
            "input_schema_hash": self.input_schema_hash,
            "model_policy_id": self.model_policy_id,
            "reasoning_policy_id": self.reasoning_policy_id,
            "continuity_policy": self.continuity_policy,
            "requires_independent_qa": self.requires_independent_qa,
            "content_policy_ids": list(self.content_policy_ids),
        }

    @property
    def input_schema_hash(self) -> str:
        canonical = _canonical_json(self.input_schema.model_json_schema())
        return _sha256_text(canonical)

    def assert_call_contract(
        self,
        *,
        system_prompt: str,
        rendered_request: str,
        schema: type[BaseModel],
    ) -> BaseModel:
        if system_prompt.strip() != self.policy_text:
            raise ValueError(
                f"PromptSpec {self.task_id!r} does not match the supplied developer policy"
            )
        if schema.__name__ != self.output_schema_name:
            raise ValueError(
                f"PromptSpec {self.task_id!r} expects schema {self.output_schema_name!r}, "
                f"got {schema.__name__!r}"
            )
        actual_schema_hash = strict_schema_hash(schema)
        if actual_schema_hash != self.schema_hash:
            raise ValueError(
                f"PromptSpec {self.task_id!r} schema fingerprint is stale; "
                "bump the PromptSpec version"
            )
        try:
            parsed = validate_json_strict(self.input_schema, rendered_request)
        except Exception as exc:
            raise ValueError(
                f"PromptSpec {self.task_id!r} received invalid {self.input_schema.__name__}"
            ) from exc
        canonical = _canonical_json(parsed.model_dump(mode="json"))
        if rendered_request != canonical:
            raise ValueError(f"PromptSpec {self.task_id!r} input must use canonical typed JSON")
        return parsed


class PromptTurnEnvelope(BaseModel):
    """Canonical transport envelope for one isolated typed task attempt."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    input_contract: str = Field(min_length=1)
    payload: dict[str, JsonValue]
    prompt_fingerprint: str = Field(min_length=64, max_length=64)
    prompt_version: str = Field(min_length=1)
    task_id: str = Field(min_length=1)
    output_budget_hint_tokens: int = Field(gt=0)

    def canonical_json(self) -> str:
        return _canonical_json(self.model_dump(mode="json"))


def build_turn_envelope(
    spec: PromptSpec,
    *,
    rendered_request: str,
    max_tokens: int,
) -> str:
    """Serialize one versioned data turn without embedding developer policy."""
    parsed = validate_json_strict(spec.input_schema, rendered_request)
    return PromptTurnEnvelope(
        task_id=spec.task_id,
        prompt_version=spec.semantic_version,
        prompt_fingerprint=spec.fingerprint,
        input_contract=spec.input_contract,
        payload=parsed.model_dump(mode="json"),
        output_budget_hint_tokens=max_tokens,
    ).canonical_json()


def _spec(
    *,
    task_id: str,
    role: PromptRole,
    version: str,
    policy_text: str,
    input_schema: type[BaseModel],
    schema: type[BaseModel],
    requires_independent_qa: bool = False,
    content_policy_ids: tuple[str, ...] = (),
) -> PromptSpec:
    return PromptSpec(
        task_id=task_id,
        role=role,
        semantic_version=version,
        policy_text=policy_text,
        input_schema=input_schema,
        output_schema_name=schema.__name__,
        schema_hash=strict_schema_hash(schema),
        requires_independent_qa=requires_independent_qa,
        content_policy_ids=content_policy_ids,
    )


PROMPT_SPECS: dict[str, PromptSpec] = {
    TOPIC_SEED_GENERATION: _spec(
        task_id=TOPIC_SEED_GENERATION,
        role="generator",
        version="2.1.2",
        policy_text=TOPIC_SEEDS_SYSTEM_PROMPT,
        input_schema=TopicSeedGenerationInput,
        schema=TopicSeedsOutput,
    ),
    LEMMA_TYPE_RESOLUTION: _spec(
        task_id=LEMMA_TYPE_RESOLUTION,
        role="classifier",
        version="3.0.0",
        policy_text=LEMMA_TYPE_SYSTEM_PROMPT,
        input_schema=LemmaTypeResolutionInput,
        schema=LemmaTypeOutput,
        content_policy_ids=("lemma-form-catalog-v3",),
    ),
    LEMMA_FORMS_GENERATION: _spec(
        task_id=LEMMA_FORMS_GENERATION,
        role="generator",
        version="2.2.0",
        policy_text=LEMMA_FORMS_GENERATION_SYSTEM_PROMPT,
        input_schema=LemmaFormsGenerationInput,
        schema=LemmaFormsOutput,
        requires_independent_qa=True,
        content_policy_ids=("lemma-form-catalog-v3",),
    ),
    LEMMA_FORMS_VALIDATION: _spec(
        task_id=LEMMA_FORMS_VALIDATION,
        role="validator",
        version="2.2.0",
        policy_text=LEMMA_FORMS_VALIDATION_SYSTEM_PROMPT,
        input_schema=LemmaFormsValidationInput,
        schema=LemmaFormsOutput,
        content_policy_ids=("lemma-form-catalog-v3",),
    ),
    LEARNING_UNIT_GENERATION: _spec(
        task_id=LEARNING_UNIT_GENERATION,
        role="generator",
        version="4.1.0",
        policy_text=LEARNING_UNIT_SYSTEM_PROMPT,
        input_schema=LearningUnitGenerationInput,
        schema=LearningUnitOutput,
        requires_independent_qa=True,
        content_policy_ids=(DEFAULT_CONTENT_POLICY_VERSION,),
    ),
    LEARNING_UNIT_VALIDATION: _spec(
        task_id=LEARNING_UNIT_VALIDATION,
        role="validator",
        version="4.1.0",
        policy_text=UNIT_VALIDATION_SYSTEM_PROMPT,
        input_schema=LearningUnitValidationInput,
        schema=UnitValidationOutput,
        content_policy_ids=(DEFAULT_CONTENT_POLICY_VERSION,),
    ),
    LEARNER_FEEDBACK: _spec(
        task_id=LEARNER_FEEDBACK,
        role="feedback",
        version="3.1.2",
        policy_text=FEEDBACK_SYSTEM_PROMPT,
        input_schema=LearnerFeedbackInput,
        schema=FeedbackOutput,
    ),
}


def get_prompt_spec(task_id: str) -> PromptSpec:
    """Return one registered immutable prompt identity or fail closed."""
    try:
        return PROMPT_SPECS[task_id]
    except KeyError as exc:
        raise ValueError(f"unknown prompt task id: {task_id!r}") from exc
